"""Worker opt-in del outbox de campañas CU38.

Nunca se inicia en pruebas aisladas: requiere `CRM_CAMPAIGN_WORKER_ENABLED`.
El intento se registra antes de llamar al proveedor (Tx1); el resultado se
confirma en Tx2. Cualquier caída en la fase de entrega deja la entrega
``EN_PROCESO`` con intento abierto y el barrendero la lleva a
``CONFIRMACION_PENDIENTE`` — nunca se reintenta automáticamente tras una
posible aceptación externa (design.md decisión 6).
"""
import logging
from datetime import timedelta

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal

from .models import Campania, Envio, EnvioIntento, Plantilla
from .service import (
    _destino,
    _finalizar_campania_si_corresponde,
    modo_entrega_canal,
    proveedor_canal,
)
from .render import renderizar_mensaje

logger = logging.getLogger(__name__)
scheduler = None

LIMITE_POR_CICLO = 20
JANITOR_MINUTOS = 10


def _adaptadores_por_defecto() -> dict:
    from app.modules.communications.notificaciones.adapters import (
        EmailAdapter,
        FCMPushAdapter,
        SmsAdapter,
        WebPushAdapter,
    )

    return {
        "PWA": WebPushAdapter(),
        "FLUTTER": FCMPushAdapter(),
        "EMAIL": EmailAdapter(),
        "SMS": SmsAdapter(),
    }


def seleccionar_pendientes(db, limite: int = LIMITE_POR_CICLO) -> list[int]:
    consulta = (
        select(Envio.id_envio)
        .where(Envio.estado == "PENDIENTE")
        .order_by(Envio.id_envio.asc())
        .limit(limite)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        consulta = consulta.with_for_update(skip_locked=True)
    ids = [int(v) for v in db.execute(consulta).scalars().all()]
    db.commit()
    return ids


def recuperar_en_proceso(db, *, minutos: int = JANITOR_MINUTOS) -> int:
    """Barrendero: entrega EN_PROCESO con intento abierto → CONFIRMACION_PENDIENTE."""
    limite = None
    try:
        from app.modules.analytics.crm_common.schemas import ahora_utc

        limite = ahora_utc() - timedelta(minutes=minutos)
    except Exception:  # pragma: no cover
        return 0
    filas = (
        db.execute(
            select(Envio)
            .join(EnvioIntento, EnvioIntento.id_envio == Envio.id_envio)
            .where(
                Envio.estado == "EN_PROCESO",
                EnvioIntento.finalizado_en.is_(None),
                EnvioIntento.iniciado_en < limite,
            )
        )
        .scalars()
        .all()
    )
    for envio in filas:
        envio.estado = "CONFIRMACION_PENDIENTE"
    if filas:
        db.commit()
        logger.warning(
            "CU38: %d entregas quedaron CONFIRMACION_PENDIENTE; requieren "
            "reconciliación manual con evidencia del proveedor",
            len(filas),
        )
    return len(filas)


def _enviar_con_adaptador(envio: Envio, destino: dict, adaptadores: dict, mensaje: dict):
    canal = envio.canal
    if canal == "PUSH":
        adaptador = adaptadores.get(destino["canal_dispositivo"])
        if adaptador is None:
            from app.modules.communications.notificaciones.adapters import DeliveryResult

            return DeliveryResult(
                exito=False,
                codigo="NO_CONFIGURADO",
                detalle=f"Sin adaptador para {destino['canal_dispositivo']}",
            )
        return adaptador.enviar(
            destino["token"], mensaje["asunto"], mensaje["cuerpo"], {"tipo": "CU38_CAMPANIA"}
        )
    if canal == "EMAIL":
        return adaptadores["EMAIL"].enviar(
            destino["correo"], mensaje["asunto"], mensaje["cuerpo"], mensaje["enlace"]
        )
    return adaptadores["SMS"].enviar(destino["telefono"], mensaje["asunto"], mensaje["cuerpo"])


def _procesar_envio(db, id_envio: int, adaptadores: dict, resumen: dict) -> None:
    from app.modules.analytics.crm_common.schemas import ahora_utc

    consulta = select(Envio).where(Envio.id_envio == id_envio)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        # Bloquea la fila hasta el commit del reclamo: otro worker la salta.
        consulta = consulta.with_for_update(skip_locked=True)
    envio = db.execute(consulta).scalar_one_or_none()
    if envio is None or envio.estado != "PENDIENTE":
        db.rollback()
        return
    campania = db.execute(
        select(Campania).where(Campania.id_campania == envio.id_campania)
    ).scalar_one_or_none()
    if campania is None or campania.estado == "CANCELADA":
        envio.estado = "OMITIDO"
        envio.motivo_omision = "CAMPANIA_CANCELADA"
        db.commit()
        resumen["omitidos"] += 1
        return

    # Tx1: reclamar la entrega y registrar el intento antes del proveedor.
    envio.estado = "EN_PROCESO"
    envio.intentos = int(envio.intentos) + 1
    intento = EnvioIntento(
        id_envio=id_envio,
        numero=int(envio.intentos),
        iniciado_en=ahora_utc(),
    )
    db.add(intento)
    db.commit()

    # Fuera de transacción: resolver destino, renderizar y llamar al proveedor.
    canal_dispositivo = None
    try:
        from app.modules.medical_records.models import Paciente
        from app.modules.auth.models import Usuario

        paciente = db.execute(
            select(Paciente).where(Paciente.id_paciente == envio.id_paciente)
        ).scalar_one_or_none()
        usuario = (
            db.execute(
                select(Usuario).where(Usuario.id_usuario == paciente.id_usuario)
            ).scalar_one_or_none()
            if paciente is not None and paciente.id_usuario
            else None
        )
        destino = (
            _destino(db, paciente, usuario, envio.canal)
            if paciente is not None
            else None
        )
        if destino is None:
            from app.modules.communications.notificaciones.adapters import DeliveryResult

            resultado = DeliveryResult(
                exito=False,
                codigo="DESTINO_INVALIDO",
                detalle="Sin destino activo para el canal",
            )
        else:
            canal_dispositivo = destino.get("canal_dispositivo")
            mensaje = renderizar_mensaje(db, int(envio.id_campania), paciente, usuario)
            resultado = _enviar_con_adaptador(envio, destino, adaptadores, mensaje)
    except Exception:  # caída durante la entrega: no se confirma nada
        db.rollback()
        logger.exception("CU38: fallo inesperado en la entrega %s", id_envio)
        return

    # Tx2: confirmar el resultado del intento.
    envio = db.execute(select(Envio).where(Envio.id_envio == id_envio)).scalar_one()
    intento = db.execute(
        select(EnvioIntento).where(
            EnvioIntento.id_envio == id_envio,
            EnvioIntento.numero == int(envio.intentos),
        )
    ).scalar_one()
    modo = modo_entrega_canal(envio.canal)
    proveedor = proveedor_canal(envio.canal, canal_dispositivo)
    envio.proveedor = proveedor
    envio.modo_entrega = modo
    intento.modo_entrega = modo
    if resultado.exito:
        envio.estado = "ENVIADO"
        envio.resultado = resultado.codigo or "ACEPTADO"
        envio.mensaje_id = resultado.mensaje_id
        envio.fecha_envio = ahora_utc()
        envio.ultimo_error = None
        envio.ultimo_reintentable = False
    else:
        envio.estado = "FALLIDO"
        envio.resultado = resultado.codigo
        envio.ultimo_error = (resultado.detalle or "")[:500] or None
        envio.ultimo_reintentable = bool(resultado.reintentable) and int(envio.intentos) < 3
    intento.finalizado_en = ahora_utc()
    intento.codigo_resultado = resultado.codigo
    intento.mensaje_id = resultado.mensaje_id
    intento.detalle = (resultado.detalle or "")[:500] or None
    db.commit()
    if resultado.exito:
        resumen["enviados"] += 1
        if modo == "SIMULADA":
            resumen["simulados"] += 1
    else:
        resumen["fallidos"] += 1
        if envio.estado == "FALLIDO" and envio.ultimo_reintentable:
            resumen["reintentables"] += 1


def procesar_ciclo(
    session_factory=SessionLocal, *, limite: int = LIMITE_POR_CICLO, adaptadores: dict | None = None
) -> dict:
    adaptadores = adaptadores or _adaptadores_por_defecto()
    resumen = {
        "procesados": 0,
        "enviados": 0,
        "simulados": 0,
        "fallidos": 0,
        "reintentables": 0,
        "omitidos": 0,
        "confirmacion_pendiente": 0,
    }
    with session_factory() as db:
        resumen["confirmacion_pendiente"] = recuperar_en_proceso(db)
        ids = seleccionar_pendientes(db, limite)
    campanias_afectadas: set[int] = set()
    for id_envio in ids:
        with session_factory() as db:
            envio = db.execute(
                select(Envio.id_campania).where(Envio.id_envio == id_envio)
            ).scalar_one_or_none()
            if envio is not None:
                campanias_afectadas.add(int(envio))
        with session_factory() as db:
            _procesar_envio(db, id_envio, adaptadores, resumen)
            resumen["procesados"] += 1
    if campanias_afectadas:
        with session_factory() as db:
            for id_campania in sorted(campanias_afectadas):
                _finalizar_campania_si_corresponde(db, id_campania)
            db.commit()
    return resumen


def run_once(session_factory=SessionLocal):
    """Punto de entrada del planificador; devuelve el resumen del ciclo."""
    return procesar_ciclo(session_factory)


def start():
    global scheduler
    if not settings.CRM_CAMPAIGN_WORKER_ENABLED or scheduler is not None:
        return
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_once,
        "interval",
        seconds=60,
        id="crm-campaign-outbox",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()


def stop():
    global scheduler
    if scheduler is not None:
        scheduler.shutdown(wait=False)
        scheduler = None
