"""Router CU38 — consentimiento, plantillas, campañas, entregas (bajo /crm)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.analytics.crm_common.auth import CrmContext, require_gestion

from . import service
from .schemas import (
    CampaniaCreate,
    CampaniaProgramar,
    CampaniaUpdate,
    ConsentimientoPut,
    PlantillaCreate,
    PlantillaUpdate,
    ReconciliarEnvio,
)

router = APIRouter(tags=["CU38 Consentimiento y Campañas"])

Page = Query(1, ge=1)
PageSize = Query(20, ge=1, le=100)


# --------------------------------------------------------------------------- #
# Consentimiento comercial (crm:read / crm:write)
# --------------------------------------------------------------------------- #
@router.get("/consentimientos")
def listar_consentimientos(
    id_paciente: Optional[int] = Query(None, gt=0),
    canal: Optional[str] = Query(None, pattern="^(PUSH|EMAIL|SMS)$"),
    otorgado: Optional[bool] = None,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.listar_consentimientos(
        db,
        ctx,
        id_paciente=id_paciente,
        canal=canal,
        otorgado=otorgado,
        page=page,
        page_size=page_size,
    )


@router.get("/consentimientos/{id_paciente}")
def obtener_consentimientos(
    id_paciente: int,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.obtener_consentimientos(db, ctx, id_paciente)


@router.put("/consentimientos/{id_paciente}/{canal}")
def registrar_consentimiento(
    id_paciente: int,
    canal: str,
    datos: ConsentimientoPut,
    idempotency_key: str = Header(..., min_length=8, max_length=128),
    ctx: CrmContext = Depends(require_gestion("crm:write")),
    db: Session = Depends(get_db),
):
    return service.registrar_consentimiento(
        db, ctx, id_paciente, canal, datos, idempotency_key
    )


# --------------------------------------------------------------------------- #
# Plantillas (campaigns:manage)
# --------------------------------------------------------------------------- #
@router.get("/plantillas")
def listar_plantillas(
    q: Optional[str] = Query(None, max_length=120),
    estado: Optional[str] = Query(None, pattern="^(ACTIVA|INACTIVA)$"),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.listar_plantillas(
        db, ctx, q=q, estado=estado, page=page, page_size=page_size
    )


@router.post("/plantillas", status_code=201)
def crear_plantilla(
    datos: PlantillaCreate,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.crear_plantilla(db, ctx, datos)


@router.get("/plantillas/{id_plantilla}")
def obtener_plantilla(
    id_plantilla: int,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.obtener_plantilla(db, ctx, id_plantilla)


@router.patch("/plantillas/{id_plantilla}")
def actualizar_plantilla(
    id_plantilla: int,
    datos: PlantillaUpdate,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.actualizar_plantilla(db, ctx, id_plantilla, datos)


# --------------------------------------------------------------------------- #
# Campañas (campaigns:manage)
# --------------------------------------------------------------------------- #
@router.get("/campanias")
def listar_campanias(
    estado: Optional[str] = Query(
        None,
        pattern="^(BORRADOR|PROGRAMADA|EN_ENVIO|COMPLETADA|COMPLETADA_CON_ERRORES|CANCELADA)$",
    ),
    id_segmento: Optional[int] = Query(None, gt=0),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.listar_campanias(
        db, ctx, estado=estado, id_segmento=id_segmento, page=page, page_size=page_size
    )


@router.post("/campanias", status_code=201)
def crear_campania(
    datos: CampaniaCreate,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.crear_campania(db, ctx, datos)


@router.get("/campanias/{id_campania}")
def obtener_campania(
    id_campania: int,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.obtener_campania(db, ctx, id_campania)


@router.patch("/campanias/{id_campania}")
def actualizar_campania(
    id_campania: int,
    datos: CampaniaUpdate,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.actualizar_campania(db, ctx, id_campania, datos)


@router.post("/campanias/{id_campania}/programar")
def programar_campania(
    id_campania: int,
    datos: CampaniaProgramar,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.programar_campania(db, ctx, id_campania, datos)


@router.post("/campanias/{id_campania}/enviar")
def enviar_campania(
    id_campania: int,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.enviar_campania(db, ctx, id_campania)


@router.post("/campanias/{id_campania}/cancelar")
def cancelar_campania(
    id_campania: int,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.cancelar_campania(db, ctx, id_campania)


@router.post("/campanias/{id_campania}/reintentar")
def reintentar_envios(
    id_campania: int,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.reintentar_envios(db, ctx, id_campania)


# --------------------------------------------------------------------------- #
# Entregas (campaigns:manage)
# --------------------------------------------------------------------------- #
@router.get("/envios")
def listar_envios(
    id_campania: Optional[int] = Query(None, gt=0),
    id_paciente: Optional[int] = Query(None, gt=0),
    canal: Optional[str] = Query(None, pattern="^(PUSH|EMAIL|SMS)$"),
    estado: Optional[str] = Query(
        None,
        pattern="^(PENDIENTE|EN_PROCESO|ENVIADO|FALLIDO|OMITIDO|CONFIRMACION_PENDIENTE)$",
    ),
    modo_entrega: Optional[str] = Query(None, pattern="^(REAL|SIMULADA)$"),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.listar_envios(
        db,
        ctx,
        id_campania=id_campania,
        id_paciente=id_paciente,
        canal=canal,
        estado=estado,
        modo_entrega=modo_entrega,
        page=page,
        page_size=page_size,
    )


@router.get("/envios/{id_envio}")
def obtener_envio(
    id_envio: int,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.obtener_envio(db, ctx, id_envio)


@router.post("/envios/{id_envio}/reconciliar")
def reconciliar_envio(
    id_envio: int,
    datos: ReconciliarEnvio,
    ctx: CrmContext = Depends(require_gestion("campaigns:manage")),
    db: Session = Depends(get_db),
):
    return service.reconciliar_envio(db, ctx, id_envio, datos)
