"""Dominio CU37 — reglas, acumulación idempotente, ledger y niveles."""
from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import registrar_auditoria
from app.modules.appointments.models import Cita
from app.modules.auth.models import Usuario
from app.modules.medical_records.models import Paciente

from ..crm_common.auth import CrmContext
from ..crm_common.errors import conflicto, fallar, invalido, no_encontrado
from ..crm_common.schemas import ahora_utc, iso, iso_fecha, pagina
from .models import CuentaPuntos, MovimientoPuntos, ReglaPuntos
from .schemas import ReglaPuntosCreate, ReglaPuntosUpdate

MOTIVOS = {
    "PERFIL_COMPLETO": "Perfil completo",
    "TRIAJE_COMPLETADO": "Triaje completado",
    "CITA_COMPLETADA": "Cita completada",
    "PAGO_CONFIRMADO": "Pago confirmado",
    "ADHERENCIA_MENSUAL": "Adherencia mensual",
    "REFERIDO": "Referido",
}

_CONDICIONES_PERMITIDAS = {
    "PAGO_CONFIRMADO": {"monto_bloque"},
    "ADHERENCIA_MENSUAL": {"umbral"},
    "PERFIL_COMPLETO": set(),
    "TRIAJE_COMPLETADO": set(),
    "CITA_COMPLETADA": set(),
    "REFERIDO": set(),
}


def nivel_para(total: int) -> str:
    if total >= 1500:
        return "ORO"
    if total >= 500:
        return "PLATA"
    return "BRONCE"


def serializar_regla(regla: ReglaPuntos) -> dict:
    return {
        "id_regla": regla.id_regla,
        "evento": regla.evento,
        "puntos": regla.puntos,
        "condicion": regla.condicion or {},
        "vigencia_inicio": iso_fecha(regla.vigencia_inicio),
        "vigencia_fin": iso_fecha(regla.vigencia_fin),
        "estado": regla.estado,
        "version": regla.version,
    }


def serializar_cuenta(
    cuenta: Optional[CuentaPuntos],
    ahora: Optional[datetime] = None,
    id_paciente: Optional[int] = None,
) -> dict:
    if cuenta is None:
        return {
            "id_cuenta": None,
            "id_paciente": id_paciente,
            "saldo": 0,
            "total_acumulado": 0,
            "nivel": "BRONCE",
            "estado": "ACTIVA",
            "fecha_actualizacion": iso(ahora or ahora_utc()),
        }
    return {
        "id_cuenta": cuenta.id_cuenta,
        "id_paciente": cuenta.id_paciente,
        "saldo": cuenta.saldo,
        "total_acumulado": cuenta.total_acumulado,
        "nivel": cuenta.nivel,
        "estado": cuenta.estado,
        "fecha_actualizacion": iso(cuenta.fecha_actualizacion),
    }


def serializar_movimiento(mov: MovimientoPuntos) -> dict:
    return {
        "id_movimiento": mov.id_movimiento,
        "tipo": mov.tipo,
        "puntos": mov.puntos,
        "motivo": mov.motivo,
        "evento_origen": mov.evento_origen,
        "id_evento": mov.id_evento,
        "version_regla": mov.version_regla,
        "id_movimiento_original": mov.id_movimiento_original,
        "datos_origen": mov.datos_origen,
        "fecha": iso(mov.fecha),
    }


# --------------------------------------------------------------------------- #
# Reglas
# --------------------------------------------------------------------------- #
def _validar_condicion(evento: str, condicion: dict) -> dict:
    if condicion is None:
        condicion = {}
    if not isinstance(condicion, dict):
        invalido("La condición debe ser un objeto JSON", "CONDICION_INVALIDA")
    permitidas = _CONDICIONES_PERMITIDAS.get(evento, set())
    extras = set(condicion) - permitidas
    if extras:
        invalido(
            f"La condición contiene campos no admitidos: {', '.join(sorted(extras))}",
            "CONDICION_INVALIDA",
        )
    if evento == "PAGO_CONFIRMADO":
        if "monto_bloque" not in condicion:
            invalido("PAGO_CONFIRMADO exige monto_bloque", "CONDICION_INVALIDA")
        try:
            bloque = Decimal(str(condicion["monto_bloque"]))
        except (InvalidOperation, ValueError):
            invalido("monto_bloque debe ser numérico", "CONDICION_INVALIDA")
        if bloque <= 0:
            invalido("monto_bloque debe ser mayor que cero", "CONDICION_INVALIDA")
        return {"monto_bloque": f"{bloque.quantize(Decimal('0.01'))}"}
    if evento == "ADHERENCIA_MENSUAL":
        umbral = condicion.get("umbral")
        if isinstance(umbral, bool) or not isinstance(umbral, int):
            invalido("ADHERENCIA_MENSUAL exige umbral entero", "CONDICION_INVALIDA")
        if not 0 <= umbral <= 100:
            invalido("umbral debe estar entre 0 y 100", "CONDICION_INVALIDA")
        return {"umbral": umbral}
    return {}


def _solapa(db: Session, id_clinica: int, evento: str, inicio: date,
            fin: Optional[date], excluir: Optional[int] = None) -> bool:
    fin_efectivo = fin or date.max
    consulta = select(ReglaPuntos.id_regla).where(
        ReglaPuntos.id_clinica == id_clinica,
        ReglaPuntos.evento == evento,
        ReglaPuntos.estado == "ACTIVA",
        ReglaPuntos.vigencia_inicio <= fin_efectivo,
        or_(ReglaPuntos.vigencia_fin.is_(None), ReglaPuntos.vigencia_fin >= inicio),
    )
    if excluir is not None:
        consulta = consulta.where(ReglaPuntos.id_regla != excluir)
    return db.execute(consulta.limit(1)).first() is not None


def listar_reglas(
    db: Session,
    ctx: CrmContext,
    *,
    evento: Optional[str] = None,
    estado: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [ReglaPuntos.id_clinica == ctx.id_clinica]
    if evento:
        filtros.append(ReglaPuntos.evento == evento)
    if estado:
        filtros.append(ReglaPuntos.estado == estado)
    total = db.execute(
        select(func.count()).select_from(ReglaPuntos).where(*filtros)
    ).scalar_one()
    filas = db.execute(
        select(ReglaPuntos)
        .where(*filtros)
        .order_by(ReglaPuntos.evento.asc(), ReglaPuntos.vigencia_inicio.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()
    return pagina([serializar_regla(r) for r in filas], total, page, page_size)


def obtener_regla(db: Session, ctx: CrmContext, id_regla: int) -> dict:
    regla = db.execute(
        select(ReglaPuntos).where(
            ReglaPuntos.id_clinica == ctx.id_clinica,
            ReglaPuntos.id_regla == id_regla,
        )
    ).scalar_one_or_none()
    if regla is None:
        no_encontrado("REGLA_NO_ENCONTRADA", "Regla de puntos no encontrada")
    return serializar_regla(regla)


def crear_regla(db: Session, ctx: CrmContext, datos: ReglaPuntosCreate) -> dict:
    condicion = _validar_condicion(datos.evento, datos.condicion)
    if datos.vigencia_fin is not None and datos.vigencia_fin < datos.vigencia_inicio:
        invalido("La vigencia final no puede preceder a la inicial")
    if datos.estado == "ACTIVA" and _solapa(
        db, ctx.id_clinica, datos.evento, datos.vigencia_inicio, datos.vigencia_fin
    ):
        conflicto("REGLA_SOLAPADA", "Ya existe una regla activa solapada para el evento")
    regla = ReglaPuntos(
        id_clinica=ctx.id_clinica,
        evento=datos.evento,
        puntos=datos.puntos,
        condicion=condicion,
        vigencia_inicio=datos.vigencia_inicio,
        vigencia_fin=datos.vigencia_fin,
        estado=datos.estado,
        version=1,
    )
    db.add(regla)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        conflicto("REGLA_SOLAPADA", "Ya existe una regla con la misma vigencia inicial")
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_regla_puntos",
        registro_id=regla.id_regla,
        accion="CREAR_REGLA_PUNTOS",
        datos_nuevos=serializar_regla(regla),
    )
    db.commit()
    return serializar_regla(regla)


def actualizar_regla(
    db: Session, ctx: CrmContext, id_regla: int, datos: ReglaPuntosUpdate
) -> dict:
    regla = db.execute(
        select(ReglaPuntos)
        .where(
            ReglaPuntos.id_clinica == ctx.id_clinica,
            ReglaPuntos.id_regla == id_regla,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if regla is None:
        no_encontrado("REGLA_NO_ENCONTRADA", "Regla de puntos no encontrada")
    if regla.version != datos.version:
        conflicto("REGLA_DESACTUALIZADA", "La regla fue modificada por otra operación")

    anterior = serializar_regla(regla)
    evento = regla.evento
    campos = datos.model_fields_set
    if "condicion" in campos and datos.condicion is not None:
        regla.condicion = _validar_condicion(evento, datos.condicion)
    if "puntos" in campos and datos.puntos is not None:
        regla.puntos = datos.puntos
    if "vigencia_inicio" in campos and datos.vigencia_inicio is not None:
        regla.vigencia_inicio = datos.vigencia_inicio
    if "vigencia_fin" in campos:
        regla.vigencia_fin = datos.vigencia_fin
    if "estado" in campos and datos.estado is not None:
        regla.estado = datos.estado

    if regla.vigencia_fin is not None and regla.vigencia_fin < regla.vigencia_inicio:
        invalido("La vigencia final no puede preceder a la inicial")
    if regla.estado == "ACTIVA" and _solapa(
        db,
        ctx.id_clinica,
        evento,
        regla.vigencia_inicio,
        regla.vigencia_fin,
        excluir=regla.id_regla,
    ):
        conflicto("REGLA_SOLAPADA", "Ya existe una regla activa solapada para el evento")

    regla.version += 1
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        conflicto("REGLA_SOLAPADA", "Ya existe una regla con la misma vigencia inicial")
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_regla_puntos",
        registro_id=regla.id_regla,
        accion="ACTUALIZAR_REGLA_PUNTOS",
        datos_anteriores=anterior,
        datos_nuevos=serializar_regla(regla),
    )
    db.commit()
    return serializar_regla(regla)


# --------------------------------------------------------------------------- #
# Ledger y cuenta materializada
# --------------------------------------------------------------------------- #
def _clave_idempotencia(id_clinica: int, evento: str, id_evento: str) -> str:
    crudo = f"{id_clinica}|{evento}|{id_evento}"
    return hashlib.sha256(crudo.encode("utf-8")).hexdigest()


def _paciente_de_clinica(db: Session, id_paciente: int, id_clinica: int) -> Optional[Paciente]:
    return db.execute(
        select(Paciente).where(
            Paciente.id_paciente == id_paciente,
            Paciente.id_clinica == id_clinica,
            Paciente.estado == "ACTIVO",
        )
    ).scalar_one_or_none()


def _obtener_cuenta(db: Session, id_clinica: int, id_paciente: int,
                    bloquear: bool = False) -> Optional[CuentaPuntos]:
    consulta = select(CuentaPuntos).where(
        CuentaPuntos.id_clinica == id_clinica,
        CuentaPuntos.id_paciente == id_paciente,
    )
    if bloquear:
        consulta = consulta.with_for_update()
    return db.execute(consulta).scalar_one_or_none()


def _crear_cuenta_si_falta(db: Session, id_clinica: int, id_paciente: int) -> CuentaPuntos:
    cuenta = _obtener_cuenta(db, id_clinica, id_paciente, bloquear=True)
    if cuenta is not None:
        return cuenta
    cuenta = CuentaPuntos(
        id_clinica=id_clinica,
        id_paciente=id_paciente,
        saldo=0,
        total_acumulado=0,
        nivel="BRONCE",
        estado="ACTIVA",
        version=1,
        fecha_actualizacion=ahora_utc(),
    )
    try:
        with db.begin_nested():
            db.add(cuenta)
            db.flush()
        return cuenta
    except IntegrityError:
        # Otra transacción creó la cuenta: se continúa sobre la existente.
        existente = _obtener_cuenta(db, id_clinica, id_paciente, bloquear=True)
        if existente is None:
            raise
        return existente


def _tipo_original(db: Session, mov: MovimientoPuntos) -> Optional[str]:
    if mov.id_movimiento_original is None:
        return None
    return db.execute(
        select(MovimientoPuntos.tipo).where(
            MovimientoPuntos.id_movimiento == mov.id_movimiento_original
        )
    ).scalar_one_or_none()


def _recalcular_materializado(db: Session, cuenta: CuentaPuntos) -> None:
    movimientos = db.execute(
        select(MovimientoPuntos)
        .where(MovimientoPuntos.id_cuenta == cuenta.id_cuenta)
        .order_by(MovimientoPuntos.id_movimiento.asc())
    ).scalars().all()
    tipos = {m.id_movimiento: m.tipo for m in movimientos}
    saldo = 0
    total = 0
    for mov in movimientos:
        saldo += mov.puntos
        if mov.tipo == "ACUMULACION":
            total += mov.puntos
        elif mov.tipo == "AJUSTE" and mov.id_movimiento_original in tipos:
            if tipos[mov.id_movimiento_original] == "ACUMULACION":
                total += mov.puntos
    cuenta.saldo = saldo
    cuenta.total_acumulado = total
    cuenta.nivel = nivel_para(total)
    cuenta.version += 1
    cuenta.fecha_actualizacion = ahora_utc()


def _insertar_movimiento(
    db: Session,
    *,
    cuenta: CuentaPuntos,
    tipo: str,
    puntos: int,
    motivo: str,
    idempotency_key: str,
    evento_origen: Optional[str] = None,
    id_evento: Optional[str] = None,
    id_regla: Optional[int] = None,
    version_regla: Optional[int] = None,
    id_movimiento_original: Optional[int] = None,
    datos_origen: Optional[dict] = None,
) -> MovimientoPuntos:
    movimiento = MovimientoPuntos(
        id_clinica=cuenta.id_clinica,
        id_cuenta=cuenta.id_cuenta,
        tipo=tipo,
        puntos=puntos,
        motivo=motivo,
        evento_origen=evento_origen,
        id_evento=id_evento,
        id_regla=id_regla,
        version_regla=version_regla,
        id_movimiento_original=id_movimiento_original,
        datos_origen=datos_origen,
        idempotency_key=idempotency_key,
        fecha=ahora_utc(),
    )
    db.add(movimiento)
    db.flush()
    _recalcular_materializado(db, cuenta)
    db.flush()
    return movimiento


def _regla_vigente(db: Session, id_clinica: int, evento: str,
                   fecha_evento: date) -> Optional[ReglaPuntos]:
    return db.execute(
        select(ReglaPuntos)
        .where(
            ReglaPuntos.id_clinica == id_clinica,
            ReglaPuntos.evento == evento,
            ReglaPuntos.estado == "ACTIVA",
            ReglaPuntos.vigencia_inicio <= fecha_evento,
            or_(ReglaPuntos.vigencia_fin.is_(None), ReglaPuntos.vigencia_fin >= fecha_evento),
        )
        .order_by(ReglaPuntos.vigencia_inicio.desc(), ReglaPuntos.version.desc())
        .limit(1)
    ).scalar_one_or_none()


def _periodo_mensual(fecha: date, datos: dict) -> tuple[str, datetime, datetime]:
    periodo = str(datos.get("periodo") or fecha.strftime("%Y-%m"))
    try:
        inicio = datetime.strptime(periodo, "%Y-%m").replace(tzinfo=timezone.utc)
    except ValueError:
        invalido("El período de adherencia debe tener formato YYYY-MM", "PERIODO_INVALIDO")
    if inicio.month == 12:
        fin = inicio.replace(year=inicio.year + 1, month=1)
    else:
        fin = inicio.replace(month=inicio.month + 1)
    return periodo, inicio, fin


def adherencia_mensual(
    db: Session, id_clinica: int, id_paciente: int, periodo: str
) -> Optional[float]:
    """Agregado mensual reutilizando la puntualidad de CU17 (sin fórmula paralela)."""
    from app.modules.medical_records.tratamientos.models import (
        Tratamiento,
        TratamientoDosis,
        TratamientoMedicamento,
    )
    from app.modules.medical_records.tratamientos.service import puntual

    inicio = datetime.strptime(periodo, "%Y-%m").replace(tzinfo=timezone.utc)
    fin = (
        inicio.replace(year=inicio.year + 1, month=1)
        if inicio.month == 12
        else inicio.replace(month=inicio.month + 1)
    )
    filas = db.execute(
        select(TratamientoDosis)
        .join(
            TratamientoMedicamento,
            TratamientoMedicamento.id_medicamento_plan
            == TratamientoDosis.id_medicamento_plan,
        )
        .join(
            Tratamiento,
            Tratamiento.id_tratamiento == TratamientoMedicamento.id_tratamiento,
        )
        .where(
            TratamientoDosis.id_clinica == id_clinica,
            Tratamiento.id_clinica == id_clinica,
            Tratamiento.id_paciente == id_paciente,
            TratamientoDosis.programada_en_utc >= inicio,
            TratamientoDosis.programada_en_utc < fin,
            TratamientoDosis.programada_en_utc <= ahora_utc(),
            TratamientoDosis.cancelada_en_utc.is_(None),
        )
    ).scalars().all()
    if not filas:
        return None
    return round(100.0 * sum(1 for d in filas if puntual(d)) / len(filas), 1)


def _puntos_para_evento(
    db: Session,
    regla: ReglaPuntos,
    *,
    fecha: date,
    datos_origen: dict,
    puntos_override: Optional[int],
) -> Optional[int]:
    if puntos_override is not None:
        return puntos_override if puntos_override > 0 else None
    if regla.evento == "PAGO_CONFIRMADO":
        try:
            monto = Decimal(str(datos_origen.get("monto")))
            bloque = Decimal(str((regla.condicion or {}).get("monto_bloque", "100.00")))
        except (InvalidOperation, ValueError, TypeError):
            return None
        if monto <= 0 or bloque <= 0 or monto < bloque:
            return None
        bloques = int(monto // bloque)
        return regla.puntos * bloques if bloques > 0 else None
    if regla.evento == "ADHERENCIA_MENSUAL":
        periodo, _, _ = _periodo_mensual(fecha, datos_origen)
        valor = datos_origen.get("valor_adherencia")
        if valor is None:
            valor = adherencia_mensual(db, regla.id_clinica, datos_origen["id_paciente"], periodo)
        umbral = int((regla.condicion or {}).get("umbral", 80))
        if valor is None or float(valor) < umbral:
            return None
        return regla.puntos if regla.puntos > 0 else None
    return regla.puntos if regla.puntos > 0 else None


def acumular_evento(
    db: Session,
    *,
    evento_origen: str,
    id_evento: str,
    id_paciente: int,
    id_clinica: int,
    fecha: Optional[datetime] = None,
    datos_origen: Optional[dict] = None,
    id_usuario_actor: Optional[int] = None,
    puntos_override: Optional[int] = None,
) -> Optional[dict]:
    """Puerto interno idempotente. Devuelve el movimiento o ``None`` si no aplica."""
    datos = dict(datos_origen or {})
    datos["id_paciente"] = id_paciente
    fecha_evento = (fecha or ahora_utc()).date()

    paciente = _paciente_de_clinica(db, id_paciente, id_clinica)
    if paciente is None:
        # Fail-closed: un paciente sin clínica o de otra entidad nunca acumula.
        return None

    actor = id_usuario_actor or paciente.id_usuario
    if actor is None:
        fallar(500, "ACTOR_REQUERIDO", "El evento no tiene actor auditable")

    regla = _regla_vigente(db, id_clinica, evento_origen, fecha_evento)
    if regla is None:
        return None

    puntos = _puntos_para_evento(
        db, regla, fecha=fecha_evento, datos_origen=datos, puntos_override=puntos_override
    )
    if puntos is None:
        return None

    if evento_origen == "ADHERENCIA_MENSUAL":
        periodo, _, _ = _periodo_mensual(fecha_evento, datos)
        datos["periodo"] = periodo
        id_evento = f"{id_paciente}:{periodo}"
    if evento_origen == "PAGO_CONFIRMADO":
        datos.setdefault("moneda", "BOB")

    clave = _clave_idempotencia(id_clinica, evento_origen, id_evento)
    existente = db.execute(
        select(MovimientoPuntos).where(
            MovimientoPuntos.id_clinica == id_clinica,
            MovimientoPuntos.idempotency_key == clave,
        )
    ).scalar_one_or_none()
    if existente is not None:
        return serializar_movimiento(existente)

    cuenta = _crear_cuenta_si_falta(db, id_clinica, id_paciente)
    try:
        with db.begin_nested():
            movimiento = _insertar_movimiento(
                db,
                cuenta=cuenta,
                tipo="ACUMULACION",
                puntos=puntos,
                motivo=MOTIVOS.get(evento_origen, evento_origen),
                idempotency_key=clave,
                evento_origen=evento_origen,
                id_evento=id_evento,
                id_regla=regla.id_regla,
                version_regla=regla.version,
                datos_origen=datos,
            )
    except IntegrityError:
        existente = db.execute(
            select(MovimientoPuntos).where(
                MovimientoPuntos.id_clinica == id_clinica,
                MovimientoPuntos.idempotency_key == clave,
            )
        ).scalar_one_or_none()
        if existente is None:
            db.rollback()
            conflicto("MOVIMIENTO_DUPLICADO", "No fue posible resolver la idempotencia")
        return serializar_movimiento(existente)

    registrar_auditoria(
        db,
        id_usuario=int(actor),
        id_clinica=id_clinica,
        tabla_afectada="crm_movimiento_puntos",
        registro_id=movimiento.id_movimiento,
        accion="ACUMULAR_PUNTOS",
        datos_nuevos=serializar_movimiento(movimiento),
    )
    db.commit()
    return serializar_movimiento(movimiento)


def acumular_referido(
    db: Session,
    *,
    id_referido: str,
    id_paciente: int,
    id_paciente_referente: int,
    id_clinica: int,
    fecha: Optional[datetime] = None,
    id_usuario_actor: Optional[int] = None,
) -> Optional[dict]:
    """Un referido sólo acumula con primera cita completada y sin autorreferencia."""
    if int(id_paciente) == int(id_paciente_referente):
        invalido("Un paciente no puede referirse a sí mismo", "REFERIDO_INVALIDO")
    if _paciente_de_clinica(db, id_paciente, id_clinica) is None:
        return None
    cita = db.execute(
        select(Cita.id_cita).where(
            Cita.id_clinica == id_clinica,
            Cita.id_paciente == id_paciente,
            Cita.estado == "COMPLETADA",
        ).limit(1)
    ).first()
    if cita is None:
        return None
    return acumular_evento(
        db,
        evento_origen="REFERIDO",
        id_evento=f"referido:{id_referido}",
        id_paciente=id_paciente,
        id_clinica=id_clinica,
        fecha=fecha,
        datos_origen={
            "id_referido": str(id_referido),
            "id_paciente_referente": int(id_paciente_referente),
        },
        id_usuario_actor=id_usuario_actor,
    )


def ajustar_movimiento(
    db: Session,
    *,
    id_movimiento: int,
    id_clinica: int,
    motivo: str,
    id_usuario_actor: int,
) -> dict:
    original = db.execute(
        select(MovimientoPuntos).where(
            MovimientoPuntos.id_clinica == id_clinica,
            MovimientoPuntos.id_movimiento == id_movimiento,
        )
    ).scalar_one_or_none()
    if original is None:
        no_encontrado("MOVIMIENTO_NO_ENCONTRADO", "Movimiento no encontrado")
    if original.tipo == "AJUSTE":
        conflicto("AJUSTE_NO_COMPENSABLE", "Un ajuste no puede compensarse a sí mismo")

    existente = db.execute(
        select(MovimientoPuntos).where(
            MovimientoPuntos.id_clinica == id_clinica,
            MovimientoPuntos.id_movimiento_original == original.id_movimiento,
            MovimientoPuntos.tipo == "AJUSTE",
        )
    ).scalar_one_or_none()
    if existente is not None:
        return serializar_movimiento(existente)

    cuenta = db.execute(
        select(CuentaPuntos).where(CuentaPuntos.id_cuenta == original.id_cuenta)
        .with_for_update()
    ).scalar_one()
    clave = f"ajuste:{original.id_movimiento}"
    try:
        with db.begin_nested():
            ajuste = _insertar_movimiento(
                db,
                cuenta=cuenta,
                tipo="AJUSTE",
                puntos=-int(original.puntos),
                motivo=motivo,
                idempotency_key=clave,
                evento_origen=original.evento_origen,
                id_evento=original.id_evento,
                id_movimiento_original=original.id_movimiento,
                datos_origen={"movimiento_original": original.id_movimiento},
            )
    except IntegrityError:
        existente = db.execute(
            select(MovimientoPuntos).where(
                MovimientoPuntos.id_clinica == id_clinica,
                MovimientoPuntos.id_movimiento_original == original.id_movimiento,
                MovimientoPuntos.tipo == "AJUSTE",
            )
        ).scalar_one_or_none()
        if existente is None:
            db.rollback()
            conflicto("AJUSTE_DUPLICADO", "No fue posible resolver el ajuste único")
        return serializar_movimiento(existente)

    registrar_auditoria(
        db,
        id_usuario=id_usuario_actor,
        id_clinica=id_clinica,
        tabla_afectada="crm_movimiento_puntos",
        registro_id=ajuste.id_movimiento,
        accion="AJUSTAR_PUNTOS",
        datos_nuevos=serializar_movimiento(ajuste),
    )
    db.commit()
    return serializar_movimiento(ajuste)


def reconstruir_cuenta(
    db: Session, *, id_clinica: int, id_paciente: int, id_usuario_actor: int
) -> dict:
    cuenta = _obtener_cuenta(db, id_clinica, id_paciente, bloquear=True)
    if cuenta is None:
        no_encontrado("CUENTA_NO_ENCONTRADA", "Cuenta de puntos no encontrada")
    anterior = serializar_cuenta(cuenta)
    _recalcular_materializado(db, cuenta)
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=id_usuario_actor,
        id_clinica=id_clinica,
        tabla_afectada="crm_cuenta_puntos",
        registro_id=cuenta.id_cuenta,
        accion="RECONSTRUIR_CUENTA",
        datos_anteriores=anterior,
        datos_nuevos=serializar_cuenta(cuenta),
    )
    db.commit()
    return serializar_cuenta(cuenta)


# --------------------------------------------------------------------------- #
# Consultas
# --------------------------------------------------------------------------- #
def listar_cuentas(
    db: Session,
    ctx: CrmContext,
    *,
    id_paciente: Optional[int] = None,
    nivel: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [CuentaPuntos.id_clinica == ctx.id_clinica]
    if id_paciente is not None:
        filtros.append(CuentaPuntos.id_paciente == id_paciente)
    if nivel:
        filtros.append(CuentaPuntos.nivel == nivel)
    total = db.execute(
        select(func.count()).select_from(CuentaPuntos).where(*filtros)
    ).scalar_one()
    filas = db.execute(
        select(CuentaPuntos)
        .where(*filtros)
        .order_by(CuentaPuntos.id_cuenta.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()
    return pagina([serializar_cuenta(c) for c in filas], total, page, page_size)


def obtener_cuenta_admin(db: Session, ctx: CrmContext, id_paciente: int) -> dict:
    _paciente_de_clinica(db, id_paciente, ctx.id_clinica) or no_encontrado(
        "PACIENTE_NO_ENCONTRADO", "Paciente no encontrado en la clínica"
    )
    cuenta = _obtener_cuenta(db, ctx.id_clinica, id_paciente)
    if cuenta is None:
        no_encontrado("CUENTA_NO_ENCONTRADA", "Cuenta de puntos no encontrada")
    return serializar_cuenta(cuenta)


def _consulta_movimientos(db: Session, filtros, page: int, page_size: int) -> dict:
    total = db.execute(
        select(func.count()).select_from(MovimientoPuntos).where(*filtros)
    ).scalar_one()
    filas = db.execute(
        select(MovimientoPuntos)
        .where(*filtros)
        .order_by(MovimientoPuntos.fecha.desc(), MovimientoPuntos.id_movimiento.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()
    return pagina([serializar_movimiento(m) for m in filas], total, page, page_size)


def listar_movimientos(
    db: Session,
    ctx: CrmContext,
    *,
    id_paciente: Optional[int] = None,
    tipo: Optional[str] = None,
    evento_origen: Optional[str] = None,
    fecha_desde: Optional[date] = None,
    fecha_hasta: Optional[date] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [MovimientoPuntos.id_clinica == ctx.id_clinica]
    if id_paciente is not None:
        filtros.append(
            MovimientoPuntos.id_cuenta.in_(
                select(CuentaPuntos.id_cuenta).where(
                    CuentaPuntos.id_clinica == ctx.id_clinica,
                    CuentaPuntos.id_paciente == id_paciente,
                )
            )
        )
    if tipo:
        filtros.append(MovimientoPuntos.tipo == tipo)
    if evento_origen:
        filtros.append(MovimientoPuntos.evento_origen == evento_origen)
    if fecha_desde is not None:
        filtros.append(MovimientoPuntos.fecha >= datetime.combine(
            fecha_desde, time.min, tzinfo=timezone.utc))
    if fecha_hasta is not None:
        filtros.append(MovimientoPuntos.fecha < datetime.combine(
            fecha_hasta + timedelta(days=1), time.min, tzinfo=timezone.utc))
    return _consulta_movimientos(db, filtros, page, page_size)


def mi_cuenta(db: Session, ctx: CrmContext) -> dict:
    cuenta = _obtener_cuenta(db, ctx.id_clinica, ctx.paciente_id)
    return serializar_cuenta(cuenta, id_paciente=ctx.paciente_id)


def mis_movimientos(
    db: Session,
    ctx: CrmContext,
    *,
    tipo: Optional[str] = None,
    evento_origen: Optional[str] = None,
    fecha_desde: Optional[date] = None,
    fecha_hasta: Optional[date] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [
        MovimientoPuntos.id_clinica == ctx.id_clinica,
        MovimientoPuntos.id_cuenta.in_(
            select(CuentaPuntos.id_cuenta).where(
                CuentaPuntos.id_clinica == ctx.id_clinica,
                CuentaPuntos.id_paciente == ctx.paciente_id,
            )
        ),
    ]
    if tipo:
        filtros.append(MovimientoPuntos.tipo == tipo)
    if evento_origen:
        filtros.append(MovimientoPuntos.evento_origen == evento_origen)
    if fecha_desde is not None:
        filtros.append(MovimientoPuntos.fecha >= datetime.combine(
            fecha_desde, time.min, tzinfo=timezone.utc))
    if fecha_hasta is not None:
        filtros.append(MovimientoPuntos.fecha < datetime.combine(
            fecha_hasta + timedelta(days=1), time.min, tzinfo=timezone.utc))
    return _consulta_movimientos(db, filtros, page, page_size)
