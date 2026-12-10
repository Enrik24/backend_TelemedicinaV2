"""Puerto interno CU37 para eventos de otros casos de uso.

Los ganchos se ejecutan **después** del commit del evento original y con una
sesión propia: un fallo de puntos nunca revierte la operación clínica o de pago.
Los reintentos son idempotentes por ``clínica|evento|id_evento``.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.medical_records.models import Paciente

from .models import MovimientoPuntos
from .service import acumular_evento, acumular_referido, ajustar_movimiento

logger = logging.getLogger(__name__)


def emitir(
    evento_origen: str,
    id_evento: str,
    id_paciente: int,
    id_clinica: Optional[int],
    *,
    fecha: Optional[datetime] = None,
    datos_origen: Optional[dict[str, Any]] = None,
    id_usuario_actor: Optional[int] = None,
    session: Optional[Session] = None,
) -> Optional[dict]:
    """Acumula en una transacción aislada; cualquier error se registra y se ignora.

    Si se entrega ``session`` (ya confirmada la operación original), se reutiliza
    para no abrir una conexión adicional; el fallo sólo revierte el intento de
    puntos y la operación original permanece confirmada.
    """
    if not id_clinica or not id_paciente:
        return None
    db = session or SessionLocal()
    try:
        return acumular_evento(
            db,
            evento_origen=evento_origen,
            id_evento=id_evento,
            id_paciente=id_paciente,
            id_clinica=int(id_clinica),
            fecha=fecha,
            datos_origen=datos_origen,
            id_usuario_actor=id_usuario_actor,
        )
    except Exception:
        db.rollback()
        logger.exception(
            "CU37: no se pudo acumular %s %s (clínica %s); queda para reconciliación",
            evento_origen,
            id_evento,
            id_clinica,
        )
        return None
    finally:
        if session is None:
            db.close()


def ajustar_evento(
    evento_origen: str,
    id_evento: str,
    id_clinica: Optional[int],
    *,
    motivo: str,
    id_usuario_actor: Optional[int] = None,
    session: Optional[Session] = None,
) -> Optional[dict]:
    """Compensa una acumulación previa del mismo origen; único e idempotente."""
    if not id_clinica:
        return None
    db = session or SessionLocal()
    try:
        original = db.execute(
            select(MovimientoPuntos)
            .where(
                MovimientoPuntos.id_clinica == int(id_clinica),
                MovimientoPuntos.evento_origen == evento_origen,
                MovimientoPuntos.id_evento == id_evento,
                MovimientoPuntos.tipo == "ACUMULACION",
            )
            .limit(1)
        ).scalar_one_or_none()
        if original is None:
            return None
        return ajustar_movimiento(
            db,
            id_movimiento=original.id_movimiento,
            id_clinica=int(id_clinica),
            motivo=motivo,
            id_usuario_actor=id_usuario_actor or original.id_cuenta,
        )
    except Exception:
        db.rollback()
        logger.exception(
            "CU37: no se pudo ajustar %s %s (clínica %s); queda para reconciliación",
            evento_origen,
            id_evento,
            id_clinica,
        )
        return None
    finally:
        if session is None:
            db.close()


# --------------------------------------------------------------------------- #
# Adaptadores por caso de uso (llamar tras el commit del evento original)
# --------------------------------------------------------------------------- #
def puntos_pago_confirmado(
    *,
    id_pago: int,
    id_paciente: Optional[int],
    id_clinica: Optional[int],
    monto: Any,
    id_usuario: Optional[int] = None,
    fecha: Optional[datetime] = None,
    session: Optional[Session] = None,
) -> Optional[dict]:
    return emitir(
        "PAGO_CONFIRMADO",
        f"pago:{id_pago}",
        id_paciente or 0,
        id_clinica,
        fecha=fecha,
        datos_origen={"monto": str(monto), "moneda": "BOB", "id_pago": id_pago},
        id_usuario_actor=id_usuario,
        session=session,
    )


def puntos_cita_completada(
    *,
    id_cita: int,
    id_paciente: Optional[int],
    id_clinica: Optional[int],
    fecha: Optional[datetime] = None,
    session: Optional[Session] = None,
) -> Optional[dict]:
    return emitir(
        "CITA_COMPLETADA",
        f"cita:{id_cita}",
        id_paciente or 0,
        id_clinica,
        fecha=fecha,
        datos_origen={"id_cita": id_cita},
        session=session,
    )


def puntos_cita_cancelada(
    *, id_cita: int, id_clinica: Optional[int], session: Optional[Session] = None
) -> Optional[dict]:
    return ajustar_evento(
        "CITA_COMPLETADA", f"cita:{id_cita}", id_clinica,
        motivo="Cita cancelada",
        session=session,
    )


def puntos_perfil_completado(
    p: Paciente,
    *,
    fecha: Optional[datetime] = None,
    session: Optional[Session] = None,
) -> Optional[dict]:
    """Una sola acumulación por paciente, derivada de su perfil persistido."""
    return emitir(
        "PERFIL_COMPLETO",
        f"perfil:{p.id_paciente}",
        p.id_paciente,
        p.id_clinica,
        fecha=fecha,
        datos_origen={"id_paciente": p.id_paciente},
        session=session,
    )


def puntos_adherencia_mensual(
    *,
    id_paciente: int,
    id_clinica: Optional[int],
    periodo: str,
    valor: Optional[float] = None,
    fecha: Optional[datetime] = None,
    session: Optional[Session] = None,
) -> Optional[dict]:
    datos = {"periodo": periodo}
    if valor is not None:
        datos["valor_adherencia"] = valor
    return emitir(
        "ADHERENCIA_MENSUAL",
        f"adherencia:{id_paciente}:{periodo}",
        id_paciente,
        id_clinica,
        fecha=fecha,
        datos_origen=datos,
        session=session,
    )


def puntos_referido(
    *,
    id_referido: str,
    id_paciente: int,
    id_paciente_referente: int,
    id_clinica: Optional[int],
    session: Optional[Session] = None,
) -> Optional[dict]:
    if not id_clinica:
        return None
    db = session or SessionLocal()
    try:
        return acumular_referido(
            db,
            id_referido=str(id_referido),
            id_paciente=id_paciente,
            id_paciente_referente=id_paciente_referente,
            id_clinica=int(id_clinica),
        )
    except Exception:
        db.rollback()
        logger.exception(
            "CU37: no se pudo acumular el referido %s; queda para reconciliación",
            id_referido,
        )
        return None
    finally:
        if session is None:
            db.close()


# --------------------------------------------------------------------------- #
# Reconciliación manual (opt-in, sin endpoints públicos)
# --------------------------------------------------------------------------- #
def reconciliar_evento(
    db: Session,
    *,
    evento_origen: str,
    id_evento: str,
    id_paciente: int,
    id_clinica: int,
    fecha: Optional[date] = None,
    datos_origen: Optional[dict[str, Any]] = None,
    id_usuario_actor: Optional[int] = None,
) -> Optional[dict]:
    """Reintento idempotente para eventos que fallaron después del commit."""
    return acumular_evento(
        db,
        evento_origen=evento_origen,
        id_evento=id_evento,
        id_paciente=id_paciente,
        id_clinica=id_clinica,
        fecha=(
            datetime.combine(fecha, datetime.min.time()) if fecha is not None else None
        ),
        datos_origen=datos_origen,
        id_usuario_actor=id_usuario_actor,
    )
