"""Routers CU37: reglas, cuentas, movimientos, recompensas y cupones."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db

from .crm_common.auth import (
    CrmContext,
    es_paciente,
    require_admin_crm,
    require_lectura_crm,
    require_paciente,
)
from .loyalty_points import service as puntos
from .loyalty_points.schemas import (
    Evento,
    ReglaPuntosCreate,
    ReglaPuntosUpdate,
)
from .loyalty_rewards import service as recompensas
from .loyalty_rewards.schemas import (
    CanjeCreate,
    RecompensaCreate,
    RecompensaUpdate,
)

router = APIRouter(prefix="/crm", tags=["CU37 Fidelización"])

Page = Query(1, ge=1)
PageSize = Query(20, ge=1, le=100)


# --------------------------------------------------------------------------- #
# Reglas de puntos — ADMIN
# --------------------------------------------------------------------------- #
@router.get("/reglas-puntos")
def listar_reglas(
    evento: Optional[Evento] = None,
    estado: Optional[str] = Query(None, pattern="^(ACTIVA|INACTIVA)$"),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.listar_reglas(
        db, ctx, evento=evento, estado=estado, page=page, page_size=page_size
    )


@router.post("/reglas-puntos", status_code=201)
def crear_regla(
    datos: ReglaPuntosCreate,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return puntos.crear_regla(db, ctx, datos)


@router.get("/reglas-puntos/{id_regla}")
def obtener_regla(
    id_regla: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.obtener_regla(db, ctx, id_regla)


@router.patch("/reglas-puntos/{id_regla}")
def actualizar_regla(
    id_regla: int,
    datos: ReglaPuntosUpdate,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return puntos.actualizar_regla(db, ctx, id_regla, datos)


# --------------------------------------------------------------------------- #
# Cuentas y movimientos
# --------------------------------------------------------------------------- #
@router.get("/cuentas")
def listar_cuentas(
    id_paciente: Optional[int] = Query(None, gt=0),
    nivel: Optional[str] = Query(None, pattern="^(BRONCE|PLATA|ORO)$"),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.listar_cuentas(
        db, ctx, id_paciente=id_paciente, nivel=nivel, page=page, page_size=page_size
    )


@router.get("/cuentas/{id_paciente}")
def obtener_cuenta(
    id_paciente: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.obtener_cuenta_admin(db, ctx, id_paciente)


@router.get("/movimientos")
def listar_movimientos(
    id_paciente: Optional[int] = Query(None, gt=0),
    tipo: Optional[str] = Query(None, pattern="^(ACUMULACION|CANJE|AJUSTE)$"),
    evento_origen: Optional[Evento] = None,
    fecha_desde: Optional[date] = None,
    fecha_hasta: Optional[date] = None,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.listar_movimientos(
        db,
        ctx,
        id_paciente=id_paciente,
        tipo=tipo,
        evento_origen=evento_origen,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        page=page,
        page_size=page_size,
    )


@router.get("/mi-cuenta")
def mi_cuenta(
    ctx: CrmContext = Depends(require_paciente("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.mi_cuenta(db, ctx)


@router.get("/mis-movimientos")
def mis_movimientos(
    tipo: Optional[str] = Query(None, pattern="^(ACUMULACION|CANJE|AJUSTE)$"),
    evento_origen: Optional[Evento] = None,
    fecha_desde: Optional[date] = None,
    fecha_hasta: Optional[date] = None,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_paciente("crm:read")),
    db: Session = Depends(get_db),
):
    return puntos.mis_movimientos(
        db,
        ctx,
        tipo=tipo,
        evento_origen=evento_origen,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        page=page,
        page_size=page_size,
    )


# --------------------------------------------------------------------------- #
# Recompensas
# --------------------------------------------------------------------------- #
@router.get("/recompensas")
def listar_recompensas(
    estado: Optional[str] = Query(None, pattern="^(ACTIVA|INACTIVA|BAJA)$"),
    q: Optional[str] = Query(None, max_length=120),
    incluir_vencidas: bool = False,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_lectura_crm()),
    db: Session = Depends(get_db),
):
    if es_paciente(ctx):
        return recompensas.listar_recompensas_paciente(
            db, ctx, page=page, page_size=page_size
        )
    return recompensas.listar_recompensas_admin(
        db,
        ctx,
        estado=estado,
        q=q,
        incluir_vencidas=incluir_vencidas,
        page=page,
        page_size=page_size,
    )


@router.post("/recompensas", status_code=201)
def crear_recompensa(
    datos: RecompensaCreate,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return recompensas.crear_recompensa(db, ctx, datos)


@router.get("/recompensas/{id_recompensa}")
def obtener_recompensa(
    id_recompensa: int,
    ctx: CrmContext = Depends(require_lectura_crm()),
    db: Session = Depends(get_db),
):
    return recompensas.obtener_recompensa(
        db, ctx, id_recompensa, paciente=es_paciente(ctx)
    )


@router.patch("/recompensas/{id_recompensa}")
def actualizar_recompensa(
    id_recompensa: int,
    datos: RecompensaUpdate,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return recompensas.actualizar_recompensa(db, ctx, id_recompensa, datos)


@router.post("/recompensas/{id_recompensa}/desactivar")
def desactivar_recompensa(
    id_recompensa: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return recompensas.desactivar_recompensa(db, ctx, id_recompensa)


@router.post("/recompensas/{id_recompensa}/baja")
def dar_baja_recompensa(
    id_recompensa: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return recompensas.dar_baja_recompensa(db, ctx, id_recompensa)


# --------------------------------------------------------------------------- #
# Canje y cupones — paciente
# --------------------------------------------------------------------------- #
@router.post("/canjear")
def canjear(
    datos: CanjeCreate,
    response: Response,
    idempotency_key: str = Header(
        ..., alias="Idempotency-Key", min_length=1, max_length=128
    ),
    ctx: CrmContext = Depends(require_paciente("crm:redeem")),
    db: Session = Depends(get_db),
):
    cupon, creado = recompensas.canjear(
        db,
        ctx,
        id_recompensa=datos.id_recompensa,
        idempotency_key=idempotency_key,
    )
    response.status_code = 201 if creado else 200
    return cupon


@router.get("/mis-cupones")
def mis_cupones(
    estado: Optional[str] = Query(
        None, pattern="^(ACTIVO|USADO|ANULADO|EXPIRADO)$"
    ),
    fecha_desde: Optional[date] = None,
    fecha_hasta: Optional[date] = None,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_paciente("crm:read")),
    db: Session = Depends(get_db),
):
    return recompensas.listar_mis_cupones(
        db,
        ctx,
        estado=estado,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        page=page,
        page_size=page_size,
    )


@router.get("/mis-cupones/{id_canje}/qr")
def mi_cupon_qr(
    id_canje: int,
    ctx: CrmContext = Depends(require_paciente("crm:read")),
    db: Session = Depends(get_db),
):
    canje = recompensas.obtener_cupon_autorizado(
        db, ctx, id_canje, paciente=True
    )
    return Response(
        content=recompensas.qr_de_cupon(canje),
        media_type="image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/mis-cupones/{id_canje}")
def mi_cupon(
    id_canje: int,
    ctx: CrmContext = Depends(require_paciente("crm:read")),
    db: Session = Depends(get_db),
):
    return recompensas.obtener_mi_cupon(db, ctx, id_canje)


# --------------------------------------------------------------------------- #
# Canjes y cupones — ADMIN
# --------------------------------------------------------------------------- #
@router.get("/canjes")
def listar_canjes(
    id_paciente: Optional[int] = Query(None, gt=0),
    id_recompensa: Optional[int] = Query(None, gt=0),
    estado: Optional[str] = Query(
        None, pattern="^(ACTIVO|USADO|ANULADO|EXPIRADO)$"
    ),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return recompensas.listar_canjes_admin(
        db,
        ctx,
        id_paciente=id_paciente,
        id_recompensa=id_recompensa,
        estado=estado,
        page=page,
        page_size=page_size,
    )


@router.get("/cupones/{id_canje}/qr")
def cupon_qr(
    id_canje: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    canje = recompensas.obtener_cupon_autorizado(
        db, ctx, id_canje, paciente=False
    )
    return Response(
        content=recompensas.qr_de_cupon(canje),
        media_type="image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/cupones/{id_canje}")
def cupon(
    id_canje: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:read")),
    db: Session = Depends(get_db),
):
    return recompensas.obtener_cupon_admin(db, ctx, id_canje)


@router.post("/cupones/{id_canje}/anular")
def anular_cupon(
    id_canje: int,
    ctx: CrmContext = Depends(require_admin_crm("crm:write")),
    db: Session = Depends(get_db),
):
    return recompensas.anular_cupon(db, ctx, id_canje)


# --------------------------------------------------------------------------- #
# CU38: Paciente 360 / segmentos y consentimiento / campañas
# --------------------------------------------------------------------------- #
from .patient_segmentation.router import router as router_segmentos  # noqa: E402
from .loyalty_campaigns.router import router as router_campanias  # noqa: E402

router.include_router(router_segmentos)
router.include_router(router_campanias)
