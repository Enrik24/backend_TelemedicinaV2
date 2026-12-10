"""CU38 — Paciente 360, segmentos estáticos/dinámicos y dashboard de fidelización.

La clínica proviene del ``CrmContext``; nunca del cuerpo ni de encabezados.
Los agregados usan la atribución coherente de citas del diseño: por
``Cita.id_clinica`` y, si es nula, por el médico (``Cita.id_medico ->
Medico.id_usuario -> Usuario.id_clinica``); cuando ``Cita.id_clinica`` existe
se exige coherencia con el médico para descartar relaciones cruzadas. Un
paciente con ``id_clinica`` nulo queda excluido.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import registrar_auditoria
from app.modules.analytics.crm_common.errors import (
    conflicto,
    invalido,
    no_encontrado,
)
from app.modules.analytics.crm_common.schemas import (
    ahora_utc,
    como_utc,
    decimal_bob,
    iso,
    iso_fecha,
    pagina,
)
from app.modules.analytics.loyalty_points.models import CuentaPuntos, MovimientoPuntos
from app.modules.analytics.patient_segmentation.models import (
    Segmento,
    SegmentoPaciente,
    SegmentoRecalculo,
)
from app.modules.appointments.models import Cita, Medico
from app.modules.auth.models import Usuario
from app.modules.medical_records.models import Paciente
from app.modules.payments.models import Pago

from .schemas import SegmentoCreate, SegmentoUpdate

CAMPOS_REGLA = (
    "recencia_dias",
    "frecuencia_6m",
    "frecuencia_12m",
    "monto_pagado",
    "modalidad",
    "id_especialidad",
    "adherencia",
)
OPERADORES_REGLA = ("eq", "in", "gte", "lte", "between")
VENTANA_RETENCION_DIAS = 90
VENTANA_CONVERSION_DIAS = 30


# --------------------------------------------------------------------------- #
# Atribución y métricas de comportamiento
# --------------------------------------------------------------------------- #
def _fecha_cita_efectiva():
    """Fecha administrativa de la cita: ``fecha_cita`` o la fecha de inicio."""
    return func.coalesce(Cita.fecha_cita, func.date(Cita.fecha_hora_inicio))


def _coherencia_cita(id_clinica: int):
    """Condición de atribución de citas a la clínica con coherencia por médico."""
    return (
        (
            Cita.id_clinica.isnot(None)
            & (Cita.id_clinica == id_clinica)
            & (Usuario.id_clinica.is_(None) | (Usuario.id_clinica == id_clinica))
        )
        | (Cita.id_clinica.is_(None) & (Usuario.id_clinica == id_clinica))
    )


def _citas_atribuidas(id_clinica: int):
    return (
        select(
            Cita.id_paciente.label("id_paciente"),
            Cita.id_cita.label("id_cita"),
            Cita.estado.label("estado"),
            Cita.modalidad.label("modalidad"),
            Cita.id_especialidad.label("id_especialidad"),
            Cita.fecha_hora_inicio.label("fecha_hora_inicio"),
            Cita.fecha_cita.label("fecha_cita"),
            Cita.fecha_creacion.label("fecha_creacion"),
            _fecha_cita_efectiva().label("fecha_efectiva"),
        )
        .select_from(Cita)
        .join(Medico, Medico.id_medico == Cita.id_medico)
        .join(Usuario, Usuario.id_usuario == Medico.id_usuario)
        .where(Cita.id_paciente.isnot(None), _coherencia_cita(id_clinica))
    )


def _a_fecha(valor: Any) -> Optional[date]:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, str):
        return date.fromisoformat(valor[:10])
    return None


def _montos_pagados(db: Session, id_clinica: int) -> dict[int, Decimal]:
    """Suma de pagos PAGADO en BOB atribuidos al paciente.

    Ruta principal: ``Pago.id_cita`` hacia una cita atribuida. Ruta secundaria
    para pagos sin cita: ``Pago.id_usuario`` resuelto a un paciente de la misma
    clínica (evita atribuir pagos de personal). ``Pago.id_clinica`` propio se
    exige salvo legacy nulo en la ruta por cita.
    """
    totales: dict[int, Decimal] = {}
    filas = db.execute(
        select(Cita.id_paciente, func.sum(Pago.monto))
        .select_from(Pago)
        .join(Cita, Cita.id_cita == Pago.id_cita)
        .join(Medico, Medico.id_medico == Cita.id_medico)
        .join(Usuario, Usuario.id_usuario == Medico.id_usuario)
        .where(
            Pago.estado == "PAGADO",
            Pago.moneda == "BOB",
            Cita.id_paciente.isnot(None),
            Pago.id_clinica.is_(None) | (Pago.id_clinica == id_clinica),
            _coherencia_cita(id_clinica),
        )
        .group_by(Cita.id_paciente)
    ).all()
    for id_paciente, monto in filas:
        if id_paciente is not None and monto is not None:
            totales[int(id_paciente)] = totales.get(int(id_paciente), Decimal("0")) + Decimal(
                str(monto)
            )
    filas_sin_cita = db.execute(
        select(Paciente.id_paciente, func.sum(Pago.monto))
        .select_from(Pago)
        .join(Paciente, Paciente.id_usuario == Pago.id_usuario)
        .where(
            Pago.id_cita.is_(None),
            Pago.estado == "PAGADO",
            Pago.moneda == "BOB",
            Pago.id_clinica == id_clinica,
            Paciente.id_clinica == id_clinica,
        )
        .group_by(Paciente.id_paciente)
    ).all()
    for id_paciente, monto in filas_sin_cita:
        if id_paciente is not None and monto is not None:
            totales[int(id_paciente)] = totales.get(int(id_paciente), Decimal("0")) + Decimal(
                str(monto)
            )
    return totales


def _adherencia_por_paciente(db: Session, id_clinica: int) -> dict[int, dict[str, Any]]:
    """Última evaluación ADHERENCIA_MENSUAL de CU37 por paciente, sin inferir."""
    filas = db.execute(
        select(
            CuentaPuntos.id_paciente,
            MovimientoPuntos.datos_origen,
        )
        .select_from(MovimientoPuntos)
        .join(CuentaPuntos, CuentaPuntos.id_cuenta == MovimientoPuntos.id_cuenta)
        .where(
            MovimientoPuntos.id_clinica == id_clinica,
            CuentaPuntos.id_clinica == id_clinica,
            MovimientoPuntos.tipo == "ACUMULACION",
            MovimientoPuntos.evento_origen == "ADHERENCIA_MENSUAL",
        )
        .order_by(MovimientoPuntos.fecha.asc(), MovimientoPuntos.id_movimiento.asc())
    ).all()
    salida: dict[int, dict[str, Any]] = {}
    for id_paciente, datos in filas:
        datos = datos or {}
        salida[int(id_paciente)] = {
            "valor": datos.get("valor_adherencia"),
            "periodo": datos.get("periodo"),
        }
    return salida


def metricas_por_paciente(
    db: Session, id_clinica: int, fecha_referencia: date
) -> dict[int, dict[str, Any]]:
    """Agregados administrativos por paciente de la clínica (sin datos clínicos).

    Recencia desde la última cita; frecuencia por citas dentro de 6/12 meses;
    monto solo con pagos PAGADO en BOB; modalidad preferida por mayoría con
    desempate por la más reciente; adherencia desde datos CU37 sin inferirla.
    """
    citas = db.execute(_citas_atribuidas(id_clinica)).all()
    limite_6m = fecha_referencia - timedelta(days=183)
    limite_12m = fecha_referencia - timedelta(days=365)

    agregados: dict[int, dict[str, Any]] = {}
    for (
        id_paciente,
        id_cita,
        estado,
        modalidad,
        id_especialidad,
        fecha_hora_inicio,
        _fecha_cita_col,
        _fecha_creacion,
        fecha_efectiva,
    ) in citas:
        pid = int(id_paciente)
        datos = agregados.setdefault(
            pid,
            {
                "modalidades": {},
                "ids_especialidades": [],
                "ultima_cita": None,
                "fecha_ultima": None,
            },
        )
        fecha_ref = _a_fecha(fecha_efectiva)
        if fecha_ref is not None:
            if fecha_ref >= limite_6m:
                datos["citas_6m"] = datos.get("citas_6m", 0) + 1
            if fecha_ref >= limite_12m:
                datos["citas_12m"] = datos.get("citas_12m", 0) + 1
            actual = datos["fecha_ultima"]
            if (
                actual is None
                or fecha_ref > actual
                or (
                    fecha_ref == actual
                    and datos["ultima_cita"] is not None
                    and int(id_cita) > int(datos["ultima_cita"]["id_cita"])
                )
            ):
                datos["fecha_ultima"] = fecha_ref
                datos["ultima_cita"] = {
                    "id_cita": int(id_cita),
                    "fecha": iso(fecha_hora_inicio) if fecha_hora_inicio is not None else fecha_ref.isoformat(),
                    "estado": estado,
                }
        if modalidad:
            info = datos["modalidades"].setdefault(str(modalidad), {"n": 0, "ultima": None})
            info["n"] += 1
            if fecha_ref is not None and (info["ultima"] is None or fecha_ref > info["ultima"]):
                info["ultima"] = fecha_ref
        if id_especialidad is not None and int(id_especialidad) not in datos["ids_especialidades"]:
            datos["ids_especialidades"].append(int(id_especialidad))

    montos = _montos_pagados(db, id_clinica)
    adherencia = _adherencia_por_paciente(db, id_clinica)

    metricas: dict[int, dict[str, Any]] = {}
    for pid, datos in agregados.items():
        modalidades = datos["modalidades"]
        modalidad_preferida = None
        if modalidades:
            modalidad_preferida = sorted(
                modalidades.items(),
                key=lambda kv: (-kv[1]["n"], -(kv[1]["ultima"].toordinal())),
            )[0][0]
        metricas[pid] = {
            "recencia_dias": (
                (fecha_referencia - datos["fecha_ultima"]).days
                if datos["fecha_ultima"] is not None
                else None
            ),
            "citas_6m": datos.get("citas_6m", 0),
            "citas_12m": datos.get("citas_12m", 0),
            "monto_pagado": montos.get(pid, Decimal("0")),
            "modalidad": modalidad_preferida,
            "ids_especialidades": sorted(datos["ids_especialidades"]),
            "ultima_cita": datos["ultima_cita"],
            "adherencia": adherencia.get(pid),
        }
    return metricas


def _serializar_360(
    paciente: Paciente, usuario: Optional[Usuario], metrica: dict[str, Any]
) -> dict[str, Any]:
    info = metrica.get("adherencia")
    if info and info.get("valor") is not None:
        adherencia = {
            "disponible": True,
            "valor": float(info["valor"]),
            "periodo": info.get("periodo"),
        }
    else:
        adherencia = {"disponible": False, "valor": None, "causa": "SIN_DATOS"}
    return {
        "id_paciente": int(paciente.id_paciente),
        "nombres": paciente.nombres,
        "apellidos": paciente.apellidos,
        "telefono": paciente.telefono,
        "correo": paciente.correo or (usuario.correo if usuario else None),
        "ultima_cita": metrica.get("ultima_cita"),
        "citas_6m": metrica.get("citas_6m", 0),
        "citas_12m": metrica.get("citas_12m", 0),
        "monto_pagado": decimal_bob(metrica.get("monto_pagado", Decimal("0"))),
        "moneda": "BOB",
        "modalidad_preferida": metrica.get("modalidad"),
        "ids_especialidades": metrica.get("ids_especialidades", []),
        "adherencia": adherencia,
        "preferencias": {
            "notificaciones_push": bool(usuario.notificaciones_push) if usuario else False,
            "notificaciones_email": bool(usuario.notificaciones_email) if usuario else False,
            "notificaciones_sms": bool(usuario.notificaciones_sms) if usuario else False,
        },
    }


# --------------------------------------------------------------------------- #
# Paciente 360
# --------------------------------------------------------------------------- #
def listar_pacientes_360(
    db: Session,
    ctx,
    *,
    q: Optional[str],
    modalidad: Optional[str],
    id_especialidad: Optional[int],
    recencia_min: Optional[int],
    recencia_max: Optional[int],
    page: int,
    page_size: int,
) -> dict:
    hoy = ahora_utc().date()
    pacientes = db.execute(
        select(Paciente, Usuario)
        .outerjoin(Usuario, Usuario.id_usuario == Paciente.id_usuario)
        .where(Paciente.id_clinica == ctx.id_clinica)
        .order_by(Paciente.id_paciente.asc())
    ).all()
    metricas = metricas_por_paciente(db, ctx.id_clinica, hoy)
    termino = (q or "").strip().lower()
    salida: list[dict[str, Any]] = []
    for paciente, usuario in pacientes:
        metrica = metricas.get(int(paciente.id_paciente), {})
        if termino:
            texto = " ".join(
                filter(
                    None,
                    [paciente.nombres, paciente.apellidos, paciente.correo, paciente.telefono],
                )
            ).lower()
            if termino not in texto:
                continue
        if modalidad and metrica.get("modalidad") != modalidad:
            continue
        if id_especialidad is not None and id_especialidad not in metrica.get(
            "ids_especialidades", []
        ):
            continue
        recencia = metrica.get("recencia_dias")
        if recencia_min is not None and (recencia is None or recencia < recencia_min):
            continue
        if recencia_max is not None and (recencia is None or recencia > recencia_max):
            continue
        salida.append(_serializar_360(paciente, usuario, metrica))
    inicio = (page - 1) * page_size
    return pagina(salida[inicio : inicio + page_size], len(salida), page, page_size)


def obtener_paciente_360(db: Session, ctx, id_paciente: int) -> dict:
    fila = db.execute(
        select(Paciente, Usuario)
        .outerjoin(Usuario, Usuario.id_usuario == Paciente.id_usuario)
        .where(Paciente.id_paciente == id_paciente, Paciente.id_clinica == ctx.id_clinica)
    ).first()
    if fila is None:
        # Ajeno, inexistente o ``id_clinica`` nulo: fail-closed.
        no_encontrado(
            "PACIENTE_NO_ENCONTRADO", "No existe el paciente en la clínica de la sesión"
        )
    paciente, usuario = fila
    metrica = metricas_por_paciente(db, ctx.id_clinica, ahora_utc().date()).get(
        id_paciente, {}
    )
    return _serializar_360(paciente, usuario, metrica)


# --------------------------------------------------------------------------- #
# Validador cerrado de reglas dinámicas
# --------------------------------------------------------------------------- #
def validar_reglas(reglas: Any) -> list[dict[str, Any]]:
    if not isinstance(reglas, dict) or set(reglas.keys()) != {"condiciones"}:
        invalido(
            'Las reglas deben ser {"condiciones": [...]} sin campos adicionales',
            "SEGMENTO_REGLA_INVALIDA",
        )
    condiciones = reglas["condiciones"]
    if not isinstance(condiciones, list) or not condiciones:
        invalido(
            "Un segmento dinámico requiere al menos una condición",
            "SEGMENTO_REGLA_INVALIDA",
        )
    validadas: list[dict[str, Any]] = []
    for cond in condiciones:
        if not isinstance(cond, dict) or set(cond.keys()) != {"campo", "operador", "valor"}:
            invalido(
                "Cada condición admite solo campo, operador y valor",
                "SEGMENTO_REGLA_INVALIDA",
            )
        campo, operador, valor = cond["campo"], cond["operador"], cond["valor"]
        if campo not in CAMPOS_REGLA:
            invalido(f"Campo de regla no admitido: {campo!r}", "SEGMENTO_REGLA_INVALIDA")
        if operador not in OPERADORES_REGLA:
            invalido(f"Operador no admitido: {operador!r}", "SEGMENTO_REGLA_INVALIDA")
        if isinstance(valor, bool):
            invalido("Valor booleano no admitido en reglas", "SEGMENTO_REGLA_INVALIDA")
        if campo in ("recencia_dias", "frecuencia_6m", "frecuencia_12m"):
            valor = _valor_numerico(campo, valor, entero=True, minimo=0)
        elif campo == "id_especialidad":
            valor = _valor_numerico(campo, valor, entero=True, minimo=1)
        elif campo in ("monto_pagado", "adherencia"):
            valor = _valor_numerico(campo, valor, entero=False, minimo=0)
        else:  # modalidad
            if operador not in ("eq", "in"):
                invalido(
                    "modalidad admite solo los operadores eq e in",
                    "SEGMENTO_REGLA_INVALIDA",
                )
            if operador == "eq":
                if not isinstance(valor, str) or not valor.strip():
                    invalido("modalidad exige un texto", "SEGMENTO_REGLA_INVALIDA")
                valor = valor.strip()
            else:
                if (
                    not isinstance(valor, list)
                    or not valor
                    or any(not isinstance(v, str) or not v.strip() for v in valor)
                ):
                    invalido(
                        "modalidad 'in' exige una lista no vacía de textos",
                        "SEGMENTO_REGLA_INVALIDA",
                    )
                valor = [str(v).strip() for v in valor]
        validadas.append({"campo": campo, "operador": operador, "valor": valor})
    return validadas


def _valor_numerico(campo: str, valor: Any, *, entero: bool, minimo: int) -> Any:
    def validar_uno(v: Any) -> Any:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < minimo:
            invalido(f"Valor inválido para {campo}", "SEGMENTO_REGLA_INVALIDA")
        if entero and int(v) != v:
            invalido(f"{campo} exige un entero", "SEGMENTO_REGLA_INVALIDA")
        return int(v) if entero else float(v)

    if isinstance(valor, list):
        if not valor:
            invalido(f"{campo} exige una lista no vacía", "SEGMENTO_REGLA_INVALIDA")
        if len(valor) == 2:
            a, b = validar_uno(valor[0]), validar_uno(valor[1])
            if a > b:
                invalido(f"Rango invertido para {campo}", "SEGMENTO_REGLA_INVALIDA")
            return [a, b]
        return [validar_uno(v) for v in valor]
    return validar_uno(valor)


def evaluar_metrica(metrica: dict[str, Any], condiciones: Iterable[dict[str, Any]]) -> bool:
    """AND entre condiciones; OR dentro de ``in``. Sin dato: la condición falla."""
    for cond in condiciones:
        campo, operador, esperado = cond["campo"], cond["operador"], cond["valor"]
        if campo == "adherencia":
            info = metrica.get("adherencia")
            actual = float(info["valor"]) if info and info.get("valor") is not None else None
        elif campo == "id_especialidad":
            ids = metrica.get("ids_especialidades") or []
            actual = None
            if ids:
                # OR dentro de las especialidades consultadas del paciente.
                if operador == "eq":
                    ok = esperado in ids
                elif operador == "in":
                    ok = any(v in ids for v in esperado)
                elif operador == "gte":
                    ok = any(v >= esperado for v in ids)
                elif operador == "lte":
                    ok = any(v <= esperado for v in ids)
                else:  # between
                    ok = any(esperado[0] <= v <= esperado[1] for v in ids)
                if not ok:
                    return False
                continue
        else:
            actual = metrica.get(campo)
            if isinstance(actual, Decimal):
                actual = float(actual)
        if actual is None:
            return False
        if operador == "eq":
            ok = actual == esperado
        elif operador == "in":
            ok = any(actual == v for v in esperado)
        elif operador == "gte":
            ok = actual >= esperado
        elif operador == "lte":
            ok = actual <= esperado
        else:  # between
            ok = esperado[0] <= actual <= esperado[1]
        if not ok:
            return False
    return True


# --------------------------------------------------------------------------- #
# Segmentos
# --------------------------------------------------------------------------- #
def _segmento_clinica(db: Session, ctx, id_segmento: int) -> Segmento:
    segmento = db.execute(
        select(Segmento).where(
            Segmento.id_segmento == id_segmento, Segmento.id_clinica == ctx.id_clinica
        )
    ).scalar_one_or_none()
    if segmento is None:
        no_encontrado(
            "SEGMENTO_NO_ENCONTRADO", "No existe el segmento en la clínica de la sesión"
        )
    return segmento


def _total_miembros(db: Session, id_segmento: int) -> int:
    return int(
        db.execute(
            select(func.count()).where(SegmentoPaciente.id_segmento == id_segmento)
        ).scalar()
        or 0
    )


def _ultimo_recalculo(db: Session, id_segmento: int) -> Optional[dict[str, Any]]:
    ejecucion = db.execute(
        select(SegmentoRecalculo)
        .where(SegmentoRecalculo.id_segmento == id_segmento)
        .order_by(SegmentoRecalculo.generacion.desc())
        .limit(1)
    ).scalar_one_or_none()
    if ejecucion is None:
        return None
    return {
        "id_recalculo": int(ejecucion.id_recalculo),
        "generacion": int(ejecucion.generacion),
        "fecha_referencia": iso_fecha(ejecucion.fecha_referencia),
        "estado": ejecucion.estado,
        "total": int(ejecucion.total),
    }


def serializar_segmento(db: Session, segmento: Segmento) -> dict[str, Any]:
    return {
        "id_segmento": int(segmento.id_segmento),
        "nombre": segmento.nombre,
        "tipo": segmento.tipo,
        "reglas": segmento.reglas or {},
        "version": int(segmento.version),
        "estado": segmento.estado,
        "total_miembros": _total_miembros(db, segmento.id_segmento),
        "ultimo_recalculo": _ultimo_recalculo(db, segmento.id_segmento),
    }


def obtener_segmento(db: Session, ctx, id_segmento: int) -> dict:
    segmento = _segmento_clinica(db, ctx, id_segmento)
    return serializar_segmento(db, segmento)


def listar_segmentos(
    db: Session,
    ctx,
    *,
    tipo: Optional[str],
    estado: Optional[str],
    q: Optional[str],
    page: int,
    page_size: int,
) -> dict:
    consulta = select(Segmento).where(Segmento.id_clinica == ctx.id_clinica)
    if tipo:
        consulta = consulta.where(Segmento.tipo == tipo)
    if estado:
        consulta = consulta.where(Segmento.estado == estado)
    if q and q.strip():
        consulta = consulta.where(Segmento.nombre.ilike(f"%{q.strip()}%"))
    consulta = consulta.order_by(Segmento.id_segmento.asc())
    total = int(
        db.execute(select(func.count()).select_from(consulta.subquery())).scalar() or 0
    )
    filas = (
        db.execute(consulta.limit(page_size).offset((page - 1) * page_size))
        .scalars()
        .all()
    )
    return pagina([serializar_segmento(db, s) for s in filas], total, page, page_size)


def crear_segmento(db: Session, ctx, datos: SegmentoCreate) -> dict:
    nombre = datos.nombre.strip()
    if not nombre:
        invalido("El nombre del segmento es obligatorio", "SEGMENTO_REGLA_INVALIDA")
    tipo = datos.tipo
    if tipo == "ESTATICO":
        if datos.reglas not in (None, {}, {"condiciones": []}):
            invalido("Un segmento estático no admite reglas", "SEGMENTO_REGLA_INVALIDA")
        reglas: dict[str, Any] = {}
    else:
        reglas = {"condiciones": validar_reglas(datos.reglas or {})}
    duplicado = db.execute(
        select(Segmento.id_segmento).where(
            Segmento.id_clinica == ctx.id_clinica, Segmento.nombre == nombre
        )
    ).scalar_one_or_none()
    if duplicado is not None:
        conflicto(
            "SEGMENTO_NOMBRE_DUPLICADO",
            "Ya existe un segmento con ese nombre en la clínica",
        )
    segmento = Segmento(
        id_clinica=ctx.id_clinica,
        nombre=nombre,
        tipo=tipo,
        reglas=reglas,
        estado="ACTIVO",
        version=1,
    )
    db.add(segmento)
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_segmento",
        registro_id=int(segmento.id_segmento),
        accion="CREAR_SEGMENTO",
        descripcion=f"Segmento {tipo} {nombre!r}",
        datos_nuevos={"reglas": reglas, "tipo": tipo},
    )
    db.commit()
    db.refresh(segmento)
    return serializar_segmento(db, segmento)


def actualizar_segmento(db: Session, ctx, id_segmento: int, datos: SegmentoUpdate) -> dict:
    segmento = _segmento_clinica(db, ctx, id_segmento)
    if int(datos.version) != int(segmento.version):
        conflicto(
            "SEGMENTO_DESACTUALIZADO",
            "La versión del segmento no coincide; recargue y reintente",
        )
    cambios: dict[str, Any] = {}
    if datos.nombre is not None:
        nombre = datos.nombre.strip()
        if not nombre:
            invalido("El nombre del segmento es obligatorio", "SEGMENTO_REGLA_INVALIDA")
        if nombre != segmento.nombre:
            duplicado = db.execute(
                select(Segmento.id_segmento).where(
                    Segmento.id_clinica == ctx.id_clinica,
                    Segmento.nombre == nombre,
                    Segmento.id_segmento != id_segmento,
                )
            ).scalar_one_or_none()
            if duplicado is not None:
                conflicto(
                    "SEGMENTO_NOMBRE_DUPLICADO",
                    "Ya existe un segmento con ese nombre en la clínica",
                )
            segmento.nombre = nombre
            cambios["nombre"] = nombre
    if datos.estado is not None and datos.estado != segmento.estado:
        segmento.estado = datos.estado
        cambios["estado"] = datos.estado
    if datos.reglas is not None:
        if segmento.tipo == "ESTATICO":
            invalido("Un segmento estático no admite reglas", "SEGMENTO_REGLA_INVALIDA")
        reglas = {"condiciones": validar_reglas(datos.reglas)}
        if reglas != (segmento.reglas or {}):
            segmento.reglas = reglas
            cambios["reglas"] = reglas
    if cambios:
        segmento.version = int(segmento.version) + 1
        if segmento.tipo == "DINAMICO":
            # La membresía dinámica queda invalidada hasta recalcular.
            db.execute(
                SegmentoPaciente.__table__.delete().where(
                    SegmentoPaciente.id_segmento == id_segmento,
                    SegmentoPaciente.origen == "DINAMICO",
                )
            )
        registrar_auditoria(
            db,
            id_usuario=ctx.id_usuario,
            id_clinica=ctx.id_clinica,
            tabla_afectada="crm_segmento",
            registro_id=id_segmento,
            accion="ACTUALIZAR_SEGMENTO",
            descripcion=f"Segmento {segmento.nombre!r} versión {segmento.version}",
            datos_nuevos=cambios,
        )
        db.commit()
    db.refresh(segmento)
    return serializar_segmento(db, segmento)


def recalcular_segmento(db: Session, ctx, id_segmento: int) -> dict:
    consulta_segmento = select(Segmento).where(
        Segmento.id_segmento == id_segmento,
        Segmento.id_clinica == ctx.id_clinica,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        consulta_segmento = consulta_segmento.with_for_update()
    segmento = db.execute(consulta_segmento).scalar_one_or_none()
    if segmento is None:
        no_encontrado(
            "SEGMENTO_NO_ENCONTRADO",
            "No existe el segmento en la clínica de la sesión",
        )
    if segmento.tipo != "DINAMICO":
        conflicto(
            "SEGMENTO_NO_RECALCULABLE", "Solo los segmentos dinámicos se recalculan"
        )
    reglas_snapshot = segmento.reglas or {}
    hoy = ahora_utc().date()

    # Tx1: version bump + invalidación de membresía + ejecución abierta.
    segmento.version = int(segmento.version) + 1
    generacion = int(segmento.version)
    db.execute(
        SegmentoPaciente.__table__.delete().where(
            SegmentoPaciente.id_segmento == id_segmento,
            SegmentoPaciente.origen == "DINAMICO",
        )
    )
    ejecucion = SegmentoRecalculo(
        id_segmento=id_segmento,
        id_clinica=ctx.id_clinica,
        generacion=generacion,
        reglas_snapshot=reglas_snapshot,
        fecha_referencia=hoy,
        estado="EN_PROCESO",
        total=0,
    )
    db.add(ejecucion)
    db.commit()
    db.refresh(ejecucion)

    # Evaluación fuera de la transacción corta de reemplazo.
    metricas = metricas_por_paciente(db, ctx.id_clinica, hoy)
    condiciones = reglas_snapshot.get("condiciones", [])
    elegibles = [
        pid
        for pid, metrica in metricas.items()
        if evaluar_metrica(metrica, condiciones)
    ]

    db.refresh(segmento)
    if int(segmento.version) != generacion:
        ejecucion.estado = "OBSOLETO"
        ejecucion.finalizado_en = ahora_utc()
        registrar_auditoria(
            db,
            id_usuario=ctx.id_usuario,
            id_clinica=ctx.id_clinica,
            tabla_afectada="crm_segmento_recalculo",
            registro_id=int(ejecucion.id_recalculo),
            accion="RECALCULO_OBSOLETO",
            descripcion=(
                f"Generación {generacion} del segmento {id_segmento} superada "
                f"por versión {segmento.version}"
            ),
        )
        db.commit()
        db.refresh(ejecucion)
        return _serializar_recalculo(ejecucion)

    db.execute(
        SegmentoPaciente.__table__.delete().where(
            SegmentoPaciente.id_segmento == id_segmento,
            SegmentoPaciente.origen == "DINAMICO",
        )
    )
    if elegibles:
        db.execute(
            SegmentoPaciente.__table__.insert().values(
                [
                    {
                        "id_segmento": id_segmento,
                        "id_paciente": pid,
                        "id_clinica": ctx.id_clinica,
                        "origen": "DINAMICO",
                        "asignado_por": None,
                    }
                    for pid in elegibles
                ]
            )
        )
    ejecucion.estado = "COMPLETADO"
    ejecucion.total = len(elegibles)
    ejecucion.finalizado_en = ahora_utc()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_segmento_recalculo",
        registro_id=int(ejecucion.id_recalculo),
        accion="RECALCULO_COMPLETADO",
        descripcion=(
            f"Generación {generacion} del segmento {segmento.nombre!r} "
            f"con {len(elegibles)} miembros"
        ),
        datos_nuevos={"reglas": reglas_snapshot, "total": len(elegibles)},
    )
    db.commit()
    db.refresh(ejecucion)
    return _serializar_recalculo(ejecucion)


def _serializar_recalculo(ejecucion: SegmentoRecalculo) -> dict[str, Any]:
    return {
        "id_recalculo": int(ejecucion.id_recalculo),
        "generacion": int(ejecucion.generacion),
        "estado": ejecucion.estado,
        "total": int(ejecucion.total),
        "fecha_referencia": iso_fecha(ejecucion.fecha_referencia),
        "iniciado_en": iso(ejecucion.iniciado_en),
        "finalizado_en": iso(ejecucion.finalizado_en),
    }


def listar_miembros(
    db: Session, ctx, id_segmento: int, *, page: int, page_size: int
) -> dict:
    _segmento_clinica(db, ctx, id_segmento)
    base = select(SegmentoPaciente).where(SegmentoPaciente.id_segmento == id_segmento)
    total = int(db.execute(select(func.count()).select_from(base.subquery())).scalar() or 0)
    filas = (
        db.execute(
            base.order_by(SegmentoPaciente.id_paciente.asc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
        .scalars()
        .all()
    )
    items = [
        {
            "id_paciente": int(m.id_paciente),
            "origen": m.origen,
            "asignado_por": int(m.asignado_por) if m.asignado_por else None,
            "fecha_asignacion": iso(m.fecha_asignacion),
        }
        for m in filas
    ]
    return pagina(items, total, page, page_size)


def agregar_miembro(db: Session, ctx, id_segmento: int, id_paciente: int) -> dict:
    segmento = _segmento_clinica(db, ctx, id_segmento)
    if segmento.tipo != "ESTATICO":
        conflicto(
            "SEGMENTO_NO_ESTATICO",
            "La membresía manual solo aplica a segmentos estáticos",
        )
    paciente = db.execute(
        select(Paciente).where(
            Paciente.id_paciente == id_paciente, Paciente.id_clinica == ctx.id_clinica
        )
    ).scalar_one_or_none()
    if paciente is None:
        no_encontrado(
            "PACIENTE_NO_ENCONTRADO", "No existe el paciente en la clínica de la sesión"
        )
    existente = db.execute(
        select(SegmentoPaciente).where(
            SegmentoPaciente.id_segmento == id_segmento,
            SegmentoPaciente.id_paciente == id_paciente,
        )
    ).scalar_one_or_none()
    if existente is not None:
        conflicto("MIEMBRO_DUPLICADO", "El paciente ya es miembro del segmento")
    membresia = SegmentoPaciente(
        id_segmento=id_segmento,
        id_paciente=id_paciente,
        id_clinica=ctx.id_clinica,
        origen="MANUAL",
        asignado_por=ctx.id_usuario,
    )
    db.add(membresia)
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_segmento_paciente",
        registro_id=id_paciente,
        accion="AGREGAR_MIEMBRO",
        descripcion=f"Paciente {id_paciente} agregado al segmento {segmento.nombre!r}",
        datos_nuevos={"id_segmento": id_segmento, "id_paciente": id_paciente},
    )
    db.commit()
    return {
        "id_paciente": id_paciente,
        "origen": membresia.origen,
        "asignado_por": int(membresia.asignado_por),
        "fecha_asignacion": iso(membresia.fecha_asignacion),
    }


def retirar_miembro(db: Session, ctx, id_segmento: int, id_paciente: int) -> None:
    segmento = _segmento_clinica(db, ctx, id_segmento)
    if segmento.tipo != "ESTATICO":
        conflicto(
            "SEGMENTO_NO_ESTATICO",
            "La membresía manual solo aplica a segmentos estáticos",
        )
    membresia = db.execute(
        select(SegmentoPaciente).where(
            SegmentoPaciente.id_segmento == id_segmento,
            SegmentoPaciente.id_paciente == id_paciente,
        )
    ).scalar_one_or_none()
    if membresia is None:
        no_encontrado("MIEMBRO_NO_ENCONTRADO", "El paciente no es miembro del segmento")
    db.delete(membresia)
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_segmento_paciente",
        registro_id=id_paciente,
        accion="RETIRAR_MIEMBRO",
        descripcion=f"Paciente {id_paciente} retirado del segmento {segmento.nombre!r}",
        datos_anteriores={"id_segmento": id_segmento, "id_paciente": id_paciente},
    )
    db.commit()


def listar_recalculos(
    db: Session, ctx, id_segmento: int, *, page: int, page_size: int
) -> dict:
    _segmento_clinica(db, ctx, id_segmento)
    base = select(SegmentoRecalculo).where(SegmentoRecalculo.id_segmento == id_segmento)
    total = int(db.execute(select(func.count()).select_from(base.subquery())).scalar() or 0)
    filas = (
        db.execute(
            base.order_by(SegmentoRecalculo.generacion.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
        .scalars()
        .all()
    )
    return pagina([_serializar_recalculo(e) for e in filas], total, page, page_size)


# --------------------------------------------------------------------------- #
# Dashboard (KPIs de fidelización)
# --------------------------------------------------------------------------- #
def _restar_meses(fecha: date, meses: int) -> date:
    mes = fecha.month - meses
    anio = fecha.year
    while mes <= 0:
        mes += 12
        anio -= 1
    dia = min(fecha.day, _dias_del_mes(anio, mes))
    return date(anio, mes, dia)


def _dias_del_mes(anio: int, mes: int) -> int:
    siguiente = date(anio + (mes == 12), (mes % 12) + 1, 1)
    return (siguiente - timedelta(days=1)).day


def _metrica_no_disponible() -> dict[str, Any]:
    return {"disponible": False, "valor": None, "causa": "SIN_BASE_DE_CALCULO"}


def dashboard(db: Session, ctx, *, meses: int, fecha_referencia: Optional[date]) -> dict:
    referencia = fecha_referencia or ahora_utc().date()
    desde = _restar_meses(referencia, meses)
    hasta = referencia
    limite_cohorte = desde + timedelta(days=VENTANA_RETENCION_DIAS)
    inicio_ultimo = hasta - timedelta(days=VENTANA_RETENCION_DIAS)

    citas = db.execute(_citas_atribuidas(ctx.id_clinica)).all()
    fechas_por_paciente: dict[int, set] = {}
    for c in citas:
        fecha = _a_fecha(c.fecha_efectiva)
        if fecha is None:
            continue
        fechas_por_paciente.setdefault(int(c.id_paciente), set()).add(fecha)

    cohortes: set[int] = set()
    retenidos: set[int] = set()
    for pid, fechas in fechas_por_paciente.items():
        if any(desde <= f <= limite_cohorte for f in fechas):
            cohortes.add(pid)
            if any(inicio_ultimo <= f <= hasta for f in fechas):
                retenidos.add(pid)

    if cohortes:
        retencion = {
            "disponible": True,
            "valor": round(100.0 * len(retenidos) / len(cohortes), 1),
            "cohorte": len(cohortes),
            "retenidos": len(retenidos),
        }
    else:
        retencion = _metrica_no_disponible()

    desde_dt = datetime(desde.year, desde.month, desde.day, 0, 0, 0, tzinfo=timezone.utc)
    hasta_dt = datetime(hasta.year, hasta.month, hasta.day, 23, 59, 59, tzinfo=timezone.utc)
    movimientos = db.execute(
        select(MovimientoPuntos.tipo, func.sum(MovimientoPuntos.puntos))
        .where(
            MovimientoPuntos.id_clinica == ctx.id_clinica,
            MovimientoPuntos.fecha >= desde_dt,
            MovimientoPuntos.fecha <= hasta_dt,
            MovimientoPuntos.tipo.in_(("ACUMULACION", "CANJE")),
        )
        .group_by(MovimientoPuntos.tipo)
    ).all()
    emitidos = next((int(m) for t, m in movimientos if t == "ACUMULACION"), 0)
    canjeados = abs(next((int(m) for t, m in movimientos if t == "CANJE"), 0))
    if emitidos > 0:
        redencion = {"disponible": True, "valor": round(100.0 * canjeados / emitidos, 1)}
    else:
        redencion = _metrica_no_disponible()

    conversion = _conversion(db, ctx.id_clinica, desde_dt, hasta_dt)

    return {
        "periodo": {
            "desde": desde.isoformat(),
            "hasta": hasta.isoformat(),
            "meses": meses,
        },
        "retencion": retencion,
        "puntos_emitidos": emitidos,
        "puntos_canjeados": canjeados,
        "redencion": redencion,
        "conversion": conversion,
        "generado_en": iso(ahora_utc()),
    }


def _conversion(
    db: Session, id_clinica: int, desde_dt: datetime, hasta_dt: datetime
) -> dict[str, Any]:
    """Conversión sobre entregas REAL confirmadas; atribución al primer envío."""
    from app.modules.analytics.loyalty_campaigns.models import Envio

    contactados: dict[int, datetime] = {}
    envios = db.execute(
        select(Envio.id_paciente, Envio.fecha_envio)
        .where(
            Envio.id_clinica == id_clinica,
            Envio.estado == "ENVIADO",
            Envio.modo_entrega == "REAL",
            Envio.fecha_envio.isnot(None),
            Envio.fecha_envio >= desde_dt,
            Envio.fecha_envio <= hasta_dt,
        )
        .order_by(Envio.fecha_envio.asc(), Envio.id_envio.asc())
    ).all()
    for pid, fecha in envios:
        fecha = como_utc(fecha)
        if pid is None or fecha is None:
            continue
        contactados.setdefault(int(pid), fecha)
    if not contactados:
        return _metrica_no_disponible()

    citas = db.execute(_citas_atribuidas(id_clinica)).all()
    convertidos = 0
    for pid, primera in contactados.items():
        limite = como_utc(primera) + timedelta(days=VENTANA_CONVERSION_DIAS)
        if any(
            int(c.id_paciente) == pid
            and (c.estado or "").upper() != "CANCELADA"
            and c.fecha_creacion is not None
            and desde_dt <= como_utc(c.fecha_creacion) <= limite
            for c in citas
        ):
            convertidos += 1
    return {
        "disponible": True,
        "valor": round(100.0 * convertidos / len(contactados), 1),
        "contactados_reales": len(contactados),
        "convertidos": convertidos,
        "ventana_dias": VENTANA_CONVERSION_DIAS,
    }
