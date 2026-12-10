"""Dominio CU37 — catálogo de recompensas, canje atómico y cupones."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import registrar_auditoria

from ..crm_common.auth import CrmContext
from ..crm_common.errors import conflicto, no_encontrado
from ..crm_common.schemas import (
    ahora_utc,
    como_utc,
    decimal_bob,
    iso,
    iso_fecha,
    pagina,
)
from ..loyalty_points.models import CuentaPuntos
from ..loyalty_points.service import (
    _insertar_movimiento,
    _obtener_cuenta,
    serializar_cuenta,
)
from .models import Canje, Recompensa
from .schemas import RecompensaCreate, RecompensaUpdate

CODIGO_PREFIJO = "CPN-"
MOTIVO_CANJE = "Canje de recompensa"
MOTIVO_ANULACION = "Anulación de cupón"
MOTIVO_EXPIRACION = "Expiración de cupón"


# --------------------------------------------------------------------------- #
# Serialización
# --------------------------------------------------------------------------- #
def _fecha_hoy() -> date:
    # Las vigencias son fechas de negocio (sin hora), igual que en el resto del
    # backend: se comparan con el día local del servidor, no con el día UTC,
    # para que una recompensa que vence "hoy" siga vigente durante hoy.
    return date.today()


def _vigente(recompensa: Recompensa, hoy: date) -> bool:
    if recompensa.vigencia_inicio and recompensa.vigencia_inicio > hoy:
        return False
    if recompensa.vigencia_fin and recompensa.vigencia_fin < hoy:
        return False
    return True


def serializar_recompensa(
    recompensa: Recompensa,
    *,
    saldo: Optional[int] = None,
    paciente: bool = False,
    hoy: Optional[date] = None,
) -> dict:
    datos = {
        "id_recompensa": recompensa.id_recompensa,
        "codigo": recompensa.codigo,
        "nombre": recompensa.nombre,
        "descripcion": recompensa.descripcion,
        "costo_puntos": recompensa.costo_puntos,
        "tipo": recompensa.tipo,
        "valor": None if recompensa.valor is None else decimal_bob(recompensa.valor),
        "stock": recompensa.stock,
        "vigencia_inicio": iso_fecha(recompensa.vigencia_inicio),
        "vigencia_fin": iso_fecha(recompensa.vigencia_fin),
        "estado": recompensa.estado,
        "version": recompensa.version,
    }
    if paciente:
        hoy = hoy or _fecha_hoy()
        vigente = recompensa.estado == "ACTIVA" and _vigente(recompensa, hoy)
        if not vigente:
            motivo = "RECOMPENSA_NO_DISPONIBLE"
        elif recompensa.stock is not None and recompensa.stock <= 0:
            motivo = "RECOMPENSA_SIN_STOCK"
        elif saldo is not None and saldo < recompensa.costo_puntos:
            motivo = "SALDO_INSUFICIENTE"
        else:
            motivo = None
        datos["disponible"] = motivo is None
        datos["motivo_no_disponible"] = motivo
        datos["puede_canjear"] = motivo is None
    return datos


def _estado_efectivo(canje: Canje) -> str:
    if canje.estado == "ACTIVO":
        vence = como_utc(canje.vence_en)
        if vence is not None and vence <= ahora_utc():
            return "EXPIRADO"
    return canje.estado


def serializar_cupon(canje: Canje) -> dict:
    return {
        "id_canje": canje.id_canje,
        "codigo_cupon": canje.codigo_cupon,
        "qr_payload": canje.codigo_cupon,
        "puntos": canje.puntos,
        "recompensa_snapshot": canje.recompensa_snapshot or {},
        "estado": _estado_efectivo(canje),
        "fecha": iso(canje.fecha),
        "vence_en": iso(canje.vence_en),
        "usado_en": iso(canje.usado_en),
        "anulado_en": iso(canje.anulado_en),
    }


# --------------------------------------------------------------------------- #
# Catálogo administrativo
# --------------------------------------------------------------------------- #
def _recompensa_clinica(
    db: Session, id_clinica: int, id_recompensa: int, bloquear: bool = False
) -> Optional[Recompensa]:
    consulta = select(Recompensa).where(
        Recompensa.id_clinica == id_clinica,
        Recompensa.id_recompensa == id_recompensa,
    )
    if bloquear:
        consulta = consulta.with_for_update()
    return db.execute(consulta).scalar_one_or_none()


def listar_recompensas_admin(
    db: Session,
    ctx: CrmContext,
    *,
    estado: Optional[str] = None,
    q: Optional[str] = None,
    incluir_vencidas: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [Recompensa.id_clinica == ctx.id_clinica]
    if estado:
        filtros.append(Recompensa.estado == estado)
    if q:
        patron = f"%{q.strip().lower()}%"
        filtros.append(
            or_(
                func.lower(Recompensa.codigo).like(patron),
                func.lower(Recompensa.nombre).like(patron),
            )
        )
    if not incluir_vencidas:
        hoy = _fecha_hoy()
        filtros.append(
            or_(Recompensa.vigencia_fin.is_(None), Recompensa.vigencia_fin >= hoy)
        )
    total = db.execute(
        select(func.count()).select_from(Recompensa).where(*filtros)
    ).scalar_one()
    filas = (
        db.execute(
            select(Recompensa)
            .where(*filtros)
            .order_by(Recompensa.id_recompensa.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return pagina([serializar_recompensa(r) for r in filas], total, page, page_size)


def listar_recompensas_paciente(
    db: Session,
    ctx: CrmContext,
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    hoy = _fecha_hoy()
    filtros = [
        Recompensa.id_clinica == ctx.id_clinica,
        Recompensa.estado == "ACTIVA",
        Recompensa.vigencia_inicio <= hoy,
        or_(Recompensa.vigencia_fin.is_(None), Recompensa.vigencia_fin >= hoy),
    ]
    total = db.execute(
        select(func.count()).select_from(Recompensa).where(*filtros)
    ).scalar_one()
    filas = (
        db.execute(
            select(Recompensa)
            .where(*filtros)
            .order_by(Recompensa.costo_puntos.asc(), Recompensa.id_recompensa.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    cuenta = _obtener_cuenta(db, ctx.id_clinica, ctx.paciente_id or 0)
    saldo = cuenta.saldo if cuenta is not None else 0
    items = [
        serializar_recompensa(r, saldo=saldo, paciente=True, hoy=hoy) for r in filas
    ]
    return pagina(items, total, page, page_size)


def obtener_recompensa(
    db: Session, ctx: CrmContext, id_recompensa: int, *, paciente: bool
) -> dict:
    recompensa = _recompensa_clinica(db, ctx.id_clinica, id_recompensa)
    if recompensa is None:
        no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
    if paciente:
        hoy = _fecha_hoy()
        if recompensa.estado != "ACTIVA" or not _vigente(recompensa, hoy):
            no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
        cuenta = _obtener_cuenta(db, ctx.id_clinica, ctx.paciente_id or 0)
        saldo = cuenta.saldo if cuenta is not None else 0
        return serializar_recompensa(recompensa, saldo=saldo, paciente=True, hoy=hoy)
    return serializar_recompensa(recompensa)


def _validar_vigencia(inicio: date, fin: Optional[date]) -> None:
    if fin is not None and fin < inicio:
        from ..crm_common.errors import invalido

        invalido("La vigencia final no puede preceder a la inicial")


def crear_recompensa(
    db: Session, ctx: CrmContext, datos: RecompensaCreate
) -> dict:
    _validar_vigencia(datos.vigencia_inicio, datos.vigencia_fin)
    recompensa = Recompensa(
        id_clinica=ctx.id_clinica,
        codigo=datos.codigo.strip(),
        nombre=datos.nombre.strip(),
        descripcion=datos.descripcion,
        costo_puntos=datos.costo_puntos,
        tipo=datos.tipo.strip(),
        valor=datos.valor,
        stock=datos.stock,
        vigencia_inicio=datos.vigencia_inicio,
        vigencia_fin=datos.vigencia_fin,
        estado=datos.estado,
        version=1,
    )
    db.add(recompensa)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        conflicto(
            "RECOMPENSA_CODIGO_DUPLICADO",
            "Ya existe una recompensa con ese código en la clínica",
        )
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_recompensa",
        registro_id=recompensa.id_recompensa,
        accion="CREAR_RECOMPENSA",
        datos_nuevos=serializar_recompensa(recompensa),
    )
    db.commit()
    return serializar_recompensa(recompensa)


def actualizar_recompensa(
    db: Session,
    ctx: CrmContext,
    id_recompensa: int,
    datos: RecompensaUpdate,
) -> dict:
    recompensa = _recompensa_clinica(db, ctx.id_clinica, id_recompensa, bloquear=True)
    if recompensa is None:
        no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
    if recompensa.estado == "BAJA":
        conflicto(
            "RECOMPENSA_NO_DISPONIBLE",
            "Una recompensa dada de baja no puede editarse",
        )
    if recompensa.version != datos.version:
        conflicto(
            "RECOMPENSA_DESACTUALIZADA",
            "La recompensa fue modificada por otra operación",
        )

    anterior = serializar_recompensa(recompensa)
    campos = datos.model_fields_set
    if "codigo" in campos and datos.codigo is not None:
        recompensa.codigo = datos.codigo.strip()
    if "nombre" in campos and datos.nombre is not None:
        recompensa.nombre = datos.nombre.strip()
    if "descripcion" in campos:
        recompensa.descripcion = datos.descripcion
    if "costo_puntos" in campos and datos.costo_puntos is not None:
        recompensa.costo_puntos = datos.costo_puntos
    if "tipo" in campos and datos.tipo is not None:
        recompensa.tipo = datos.tipo.strip()
    if "valor" in campos:
        recompensa.valor = datos.valor
    if "stock" in campos:
        recompensa.stock = datos.stock
    if "vigencia_inicio" in campos and datos.vigencia_inicio is not None:
        recompensa.vigencia_inicio = datos.vigencia_inicio
    if "vigencia_fin" in campos:
        recompensa.vigencia_fin = datos.vigencia_fin
    if "estado" in campos and datos.estado is not None:
        recompensa.estado = datos.estado

    _validar_vigencia(recompensa.vigencia_inicio, recompensa.vigencia_fin)
    recompensa.version += 1
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        conflicto(
            "RECOMPENSA_CODIGO_DUPLICADO",
            "Ya existe una recompensa con ese código en la clínica",
        )
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_recompensa",
        registro_id=recompensa.id_recompensa,
        accion="ACTUALIZAR_RECOMPENSA",
        datos_anteriores=anterior,
        datos_nuevos=serializar_recompensa(recompensa),
    )
    db.commit()
    return serializar_recompensa(recompensa)


def desactivar_recompensa(
    db: Session, ctx: CrmContext, id_recompensa: int
) -> dict:
    recompensa = _recompensa_clinica(db, ctx.id_clinica, id_recompensa, bloquear=True)
    if recompensa is None:
        no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
    if recompensa.estado == "BAJA":
        conflicto(
            "RECOMPENSA_NO_DISPONIBLE",
            "Una recompensa dada de baja no puede reactivarse ni editarse",
        )
    if recompensa.estado != "INACTIVA":
        anterior = serializar_recompensa(recompensa)
        recompensa.estado = "INACTIVA"
        recompensa.version += 1
        db.flush()
        registrar_auditoria(
            db,
            id_usuario=ctx.id_usuario,
            id_clinica=ctx.id_clinica,
            tabla_afectada="crm_recompensa",
            registro_id=recompensa.id_recompensa,
            accion="DESACTIVAR_RECOMPENSA",
            datos_anteriores=anterior,
            datos_nuevos=serializar_recompensa(recompensa),
        )
        db.commit()
    return serializar_recompensa(recompensa)


def dar_baja_recompensa(db: Session, ctx: CrmContext, id_recompensa: int) -> dict:
    recompensa = _recompensa_clinica(db, ctx.id_clinica, id_recompensa, bloquear=True)
    if recompensa is None:
        no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
    if recompensa.estado == "BAJA":
        return serializar_recompensa(recompensa)
    anterior = serializar_recompensa(recompensa)
    recompensa.estado = "BAJA"
    recompensa.version += 1
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_recompensa",
        registro_id=recompensa.id_recompensa,
        accion="DAR_BAJA_RECOMPENSA",
        datos_anteriores=anterior,
        datos_nuevos=serializar_recompensa(recompensa),
    )
    db.commit()
    return serializar_recompensa(recompensa)


# --------------------------------------------------------------------------- #
# Canje y cupones
# --------------------------------------------------------------------------- #
def _hash_solicitud(id_recompensa: int) -> str:
    crudo = json.dumps(
        {"id_recompensa": int(id_recompensa)}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(crudo.encode("utf-8")).hexdigest()


def _clave_ledger(id_clinica: int, id_paciente: int, idempotency_key: str) -> str:
    crudo = f"canje|{id_clinica}|{id_paciente}|{idempotency_key}"
    return hashlib.sha256(crudo.encode("utf-8")).hexdigest()


def codigo_cupon() -> str:
    """128 bits aleatorios en Base32 sin padding; nunca contiene datos del paciente."""
    crudo = base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
    return CODIGO_PREFIJO + crudo


def _vence_cupon(recompensa: Recompensa) -> Optional[datetime]:
    if recompensa.vigencia_fin is None:
        return None
    return datetime.combine(
        recompensa.vigencia_fin, time(23, 59, 59), tzinfo=timezone.utc
    )


def _canje_por_clave(
    db: Session, id_clinica: int, id_paciente: int, idempotency_key: str
) -> Optional[Canje]:
    return db.execute(
        select(Canje).where(
            Canje.id_clinica == id_clinica,
            Canje.id_paciente == id_paciente,
            Canje.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()


def canjear(
    db: Session,
    ctx: CrmContext,
    *,
    id_recompensa: int,
    idempotency_key: str,
) -> tuple[dict, bool]:
    """Devuelve ``(cupón, creado)``. Las repeticiones idénticas no generan efectos."""
    if ctx.paciente_id is None:
        no_encontrado(
            "PACIENTE_NO_ENCONTRADO", "No existe un perfil de paciente activo"
        )
    id_paciente = ctx.paciente_id
    request_hash = _hash_solicitud(id_recompensa)

    existente = _canje_por_clave(db, ctx.id_clinica, id_paciente, idempotency_key)
    if existente is not None:
        if existente.request_hash != request_hash:
            conflicto(
                "IDEMPOTENCY_KEY_REUTILIZADA",
                "La clave de idempotencia ya fue usada con otra solicitud",
            )
        return serializar_cupon(existente), False

    recompensa = _recompensa_clinica(db, ctx.id_clinica, id_recompensa)
    if recompensa is None:
        no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
    if recompensa.estado != "ACTIVA" or not _vigente(recompensa, _fecha_hoy()):
        conflicto(
            "RECOMPENSA_NO_DISPONIBLE",
            "La recompensa está inactiva, dada de baja o fuera de vigencia",
        )

    # Orden fijo de bloqueos: cuenta y luego recompensa.
    cuenta = _obtener_cuenta(db, ctx.id_clinica, id_paciente, bloquear=True)
    recompensa = _recompensa_clinica(db, ctx.id_clinica, id_recompensa, bloquear=True)
    if recompensa is None:
        no_encontrado("RECOMPENSA_NO_ENCONTRADA", "Recompensa no encontrada")
    if recompensa.estado != "ACTIVA" or not _vigente(recompensa, _fecha_hoy()):
        conflicto(
            "RECOMPENSA_NO_DISPONIBLE",
            "La recompensa está inactiva, dada de baja o fuera de vigencia",
        )
    if recompensa.stock is not None and recompensa.stock <= 0:
        conflicto("RECOMPENSA_SIN_STOCK", "La recompensa no tiene stock disponible")
    saldo = cuenta.saldo if cuenta is not None else 0
    if cuenta is None or saldo < recompensa.costo_puntos or saldo < 0:
        conflicto("SALDO_INSUFICIENTE", "El saldo de puntos no es suficiente")

    snapshot = {
        "codigo": recompensa.codigo,
        "nombre": recompensa.nombre,
        "costo_puntos": recompensa.costo_puntos,
        "tipo": recompensa.tipo,
        "valor": None if recompensa.valor is None else decimal_bob(recompensa.valor),
        "version": recompensa.version,
    }
    clave_ledger = _clave_ledger(ctx.id_clinica, id_paciente, idempotency_key)
    codigo = codigo_cupon()
    try:
        with db.begin_nested():
            movimiento = _insertar_movimiento(
                db,
                cuenta=cuenta,
                tipo="CANJE",
                puntos=-int(recompensa.costo_puntos),
                motivo=MOTIVO_CANJE,
                idempotency_key=clave_ledger,
                evento_origen=None,
                id_evento=f"canje:{idempotency_key}",
                datos_origen=snapshot,
            )
            if recompensa.stock is not None:
                recompensa.stock = int(recompensa.stock) - 1
            canje = Canje(
                id_clinica=ctx.id_clinica,
                id_paciente=id_paciente,
                id_cuenta=cuenta.id_cuenta,
                id_recompensa=recompensa.id_recompensa,
                codigo_cupon=codigo,
                puntos=int(recompensa.costo_puntos),
                recompensa_snapshot=snapshot,
                estado="ACTIVO",
                fecha=ahora_utc(),
                vence_en=_vence_cupon(recompensa),
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                id_movimiento_canje=movimiento.id_movimiento,
            )
            db.add(canje)
            db.flush()
    except IntegrityError:
        db.rollback()
        existente = _canje_por_clave(
            db, ctx.id_clinica, id_paciente, idempotency_key
        )
        if existente is None:
            conflicto(
                "RECOMPENSA_SIN_STOCK",
                "No fue posible completar el canje por concurrencia",
            )
        if existente.request_hash != request_hash:
            conflicto(
                "IDEMPOTENCY_KEY_REUTILIZADA",
                "La clave de idempotencia ya fue usada con otra solicitud",
            )
        return serializar_cupon(existente), False

    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_canje",
        registro_id=canje.id_canje,
        accion="CANJEAR_RECOMPENSA",
        datos_nuevos=serializar_cupon(canje),
    )
    db.commit()
    return serializar_cupon(canje), True


def _compensar(
    db: Session,
    *,
    canje: Canje,
    estado: str,
    motivo: str,
    accion: str,
    id_usuario: int,
) -> None:
    """Aplica la única compensación posible sobre un cupón bloqueado."""
    cuenta = db.execute(
        select(CuentaPuntos)
        .where(CuentaPuntos.id_cuenta == canje.id_cuenta)
        .with_for_update()
    ).scalar_one()
    recompensa = _recompensa_clinica(
        db, canje.id_clinica, canje.id_recompensa, bloquear=True
    )
    canje_bloqueado = db.execute(
        select(Canje).where(Canje.id_canje == canje.id_canje).with_for_update()
    ).scalar_one()

    if canje_bloqueado.estado != "ACTIVO" or canje_bloqueado.id_movimiento_ajuste:
        conflicto(
            "CUPON_NO_COMPENSABLE",
            "El cupón ya fue usado, anulado o expirado con compensación",
        )

    movimiento = _insertar_movimiento(
        db,
        cuenta=cuenta,
        tipo="AJUSTE",
        puntos=int(canje_bloqueado.puntos),
        motivo=motivo,
        idempotency_key=f"cupon:{canje_bloqueado.id_canje}:{estado.lower()}",
        evento_origen=None,
        id_evento=f"cupon:{canje_bloqueado.id_canje}",
        id_movimiento_original=canje_bloqueado.id_movimiento_canje,
        datos_origen={"id_canje": canje_bloqueado.id_canje, "estado": estado},
    )
    if recompensa is not None and recompensa.stock is not None:
        recompensa.stock = int(recompensa.stock) + 1
    canje_bloqueado.estado = estado
    canje_bloqueado.id_movimiento_ajuste = movimiento.id_movimiento
    if estado == "ANULADO":
        canje_bloqueado.anulado_en = ahora_utc()
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=id_usuario,
        id_clinica=canje_bloqueado.id_clinica,
        tabla_afectada="crm_canje",
        registro_id=canje_bloqueado.id_canje,
        accion=accion,
        datos_nuevos=serializar_cupon(canje_bloqueado),
    )


def anular_cupon(db: Session, ctx: CrmContext, id_canje: int) -> dict:
    canje = db.execute(
        select(Canje).where(
            Canje.id_clinica == ctx.id_clinica,
            Canje.id_canje == id_canje,
        )
    ).scalar_one_or_none()
    if canje is None:
        no_encontrado("CUPON_NO_ENCONTRADO", "Cupón no encontrado")
    if canje.estado != "ACTIVO":
        conflicto(
            "CUPON_NO_COMPENSABLE",
            "El cupón ya fue usado, anulado o expirado con compensación",
        )
    vencido = como_utc(canje.vence_en)
    estado = "EXPIRADO" if vencido is not None and vencido <= ahora_utc() else "ANULADO"
    try:
        with db.begin_nested():
            _compensar(
                db,
                canje=canje,
                estado=estado,
                motivo=MOTIVO_EXPIRACION if estado == "EXPIRADO" else MOTIVO_ANULACION,
                accion=(
                    "EXPIRAR_CUPON" if estado == "EXPIRADO" else "ANULAR_CUPON"
                ),
                id_usuario=ctx.id_usuario,
            )
    except IntegrityError:
        db.rollback()
        conflicto(
            "CUPON_NO_COMPENSABLE",
            "El cupón ya fue compensado por otra operación",
        )
    db.commit()
    db.refresh(canje)
    return serializar_cupon(canje)


def expirar_cupones_vencidos(db: Session, *, limite: int = 200) -> int:
    """Worker opt-in: materializa EXPIRADO y compensa una sola vez por cupón."""
    ahora = ahora_utc()
    ids = (
        db.execute(
            select(Canje.id_canje)
            .where(
                Canje.estado == "ACTIVO",
                Canje.vence_en.is_not(None),
                Canje.vence_en <= ahora,
            )
            .order_by(Canje.id_canje.asc())
            .limit(limite)
        )
        .scalars()
        .all()
    )
    procesados = 0
    for id_canje in ids:
        try:
            canje = db.execute(
                select(Canje)
                .where(Canje.id_canje == id_canje, Canje.estado == "ACTIVO")
                .with_for_update()
            ).scalar_one_or_none()
            if canje is None:
                db.rollback()
                continue
            _compensar(
                db,
                canje=canje,
                estado="EXPIRADO",
                motivo=MOTIVO_EXPIRACION,
                accion="EXPIRAR_CUPON",
                id_usuario=canje.id_paciente,
            )
            db.commit()
            procesados += 1
        except Exception:
            db.rollback()
    return procesados


# --------------------------------------------------------------------------- #
# Consultas de cupones
# --------------------------------------------------------------------------- #
def _consulta_cupones(filtros, db: Session, page: int, page_size: int) -> dict:
    total = db.execute(
        select(func.count()).select_from(Canje).where(*filtros)
    ).scalar_one()
    filas = (
        db.execute(
            select(Canje)
            .where(*filtros)
            .order_by(Canje.fecha.desc(), Canje.id_canje.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return pagina([serializar_cupon(c) for c in filas], total, page, page_size)


def _filtros_fecha(filtros: list, desde: Optional[date], hasta: Optional[date]) -> None:
    if desde is not None:
        filtros.append(
            Canje.fecha >= datetime.combine(desde, time.min, tzinfo=timezone.utc)
        )
    if hasta is not None:
        filtros.append(
            Canje.fecha
            < datetime.combine(hasta + timedelta(days=1), time.min, tzinfo=timezone.utc)
        )


def listar_mis_cupones(
    db: Session,
    ctx: CrmContext,
    *,
    estado: Optional[str] = None,
    fecha_desde: Optional[date] = None,
    fecha_hasta: Optional[date] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [
        Canje.id_clinica == ctx.id_clinica,
        Canje.id_paciente == ctx.paciente_id,
    ]
    if estado:
        filtros.append(Canje.estado == estado)
    _filtros_fecha(filtros, fecha_desde, fecha_hasta)
    return _consulta_cupones(filtros, db, page, page_size)


def obtener_mi_cupon(db: Session, ctx: CrmContext, id_canje: int) -> dict:
    canje = db.execute(
        select(Canje).where(
            Canje.id_clinica == ctx.id_clinica,
            Canje.id_paciente == ctx.paciente_id,
            Canje.id_canje == id_canje,
        )
    ).scalar_one_or_none()
    if canje is None:
        no_encontrado("CUPON_NO_ENCONTRADO", "Cupón no encontrado")
    return serializar_cupon(canje)


def listar_canjes_admin(
    db: Session,
    ctx: CrmContext,
    *,
    id_paciente: Optional[int] = None,
    id_recompensa: Optional[int] = None,
    estado: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    filtros = [Canje.id_clinica == ctx.id_clinica]
    if id_paciente is not None:
        filtros.append(Canje.id_paciente == id_paciente)
    if id_recompensa is not None:
        filtros.append(Canje.id_recompensa == id_recompensa)
    if estado:
        filtros.append(Canje.estado == estado)
    return _consulta_cupones(filtros, db, page, page_size)


def obtener_cupon_admin(db: Session, ctx: CrmContext, id_canje: int) -> dict:
    canje = db.execute(
        select(Canje).where(
            Canje.id_clinica == ctx.id_clinica,
            Canje.id_canje == id_canje,
        )
    ).scalar_one_or_none()
    if canje is None:
        no_encontrado("CUPON_NO_ENCONTRADO", "Cupón no encontrado")
    return serializar_cupon(canje)


def obtener_cupon_autorizado(
    db: Session, ctx: CrmContext, id_canje: int, *, paciente: bool
) -> Canje:
    condiciones = [
        Canje.id_clinica == ctx.id_clinica,
        Canje.id_canje == id_canje,
    ]
    if paciente:
        condiciones.append(Canje.id_paciente == ctx.paciente_id)
    canje = db.execute(select(Canje).where(*condiciones)).scalar_one_or_none()
    if canje is None:
        no_encontrado("CUPON_NO_ENCONTRADO", "Cupón no encontrado")
    return canje


def qr_de_cupon(canje: Canje) -> bytes:
    from app.modules.payments.service import build_qr_png

    return build_qr_png(canje.codigo_cupon)
