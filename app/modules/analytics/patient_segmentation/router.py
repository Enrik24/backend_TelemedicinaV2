"""Router CU38 — Paciente 360, segmentos y dashboard (prefijo compartido /crm)."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.analytics.crm_common.auth import CrmContext, require_gestion
from app.modules.analytics.crm_common.errors import invalido

from . import service
from .schemas import MiembroCreate, SegmentoCreate, SegmentoUpdate

router = APIRouter(tags=["CU38 Segmentos y Paciente 360"])

Page = Query(1, ge=1)
PageSize = Query(20, ge=1, le=100)


# --------------------------------------------------------------------------- #
# Paciente 360
# --------------------------------------------------------------------------- #
@router.get("/pacientes")
def listar_pacientes(
    q: Optional[str] = Query(None, max_length=120),
    modalidad: Optional[str] = Query(None, max_length=50),
    id_especialidad: Optional[int] = Query(None, gt=0),
    recencia_min: Optional[int] = Query(None, ge=0),
    recencia_max: Optional[int] = Query(None, ge=0),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.listar_pacientes_360(
        db,
        ctx,
        q=q,
        modalidad=modalidad,
        id_especialidad=id_especialidad,
        recencia_min=recencia_min,
        recencia_max=recencia_max,
        page=page,
        page_size=page_size,
    )


@router.get("/pacientes/{id_paciente}")
def obtener_paciente(
    id_paciente: int,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.obtener_paciente_360(db, ctx, id_paciente)


# --------------------------------------------------------------------------- #
# Segmentos
# --------------------------------------------------------------------------- #
@router.get("/segmentos")
def listar_segmentos(
    tipo: Optional[str] = Query(None, pattern="^(ESTATICO|DINAMICO)$"),
    estado: Optional[str] = Query(None, pattern="^(ACTIVO|INACTIVO)$"),
    q: Optional[str] = Query(None, max_length=120),
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.listar_segmentos(
        db, ctx, tipo=tipo, estado=estado, q=q, page=page, page_size=page_size
    )


@router.post("/segmentos", status_code=201)
def crear_segmento(
    datos: SegmentoCreate,
    ctx: CrmContext = Depends(require_gestion("crm:write")),
    db: Session = Depends(get_db),
):
    return service.crear_segmento(db, ctx, datos)


@router.get("/segmentos/{id_segmento}")
def obtener_segmento(
    id_segmento: int,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.obtener_segmento(db, ctx, id_segmento)


@router.patch("/segmentos/{id_segmento}")
def actualizar_segmento(
    id_segmento: int,
    datos: SegmentoUpdate,
    ctx: CrmContext = Depends(require_gestion("crm:write")),
    db: Session = Depends(get_db),
):
    return service.actualizar_segmento(db, ctx, id_segmento, datos)


@router.post("/segmentos/{id_segmento}/recalcular")
def recalcular_segmento(
    id_segmento: int,
    ctx: CrmContext = Depends(require_gestion("crm:write")),
    db: Session = Depends(get_db),
):
    return service.recalcular_segmento(db, ctx, id_segmento)


@router.get("/segmentos/{id_segmento}/miembros")
def listar_miembros(
    id_segmento: int,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.listar_miembros(
        db, ctx, id_segmento, page=page, page_size=page_size
    )


@router.post("/segmentos/{id_segmento}/miembros", status_code=201)
def agregar_miembro(
    id_segmento: int,
    datos: MiembroCreate,
    ctx: CrmContext = Depends(require_gestion("crm:write")),
    db: Session = Depends(get_db),
):
    return service.agregar_miembro(db, ctx, id_segmento, datos.id_paciente)


@router.delete("/segmentos/{id_segmento}/miembros/{id_paciente}", status_code=204)
def retirar_miembro(
    id_segmento: int,
    id_paciente: int,
    ctx: CrmContext = Depends(require_gestion("crm:write")),
    db: Session = Depends(get_db),
):
    service.retirar_miembro(db, ctx, id_segmento, id_paciente)


@router.get("/segmentos/{id_segmento}/recalculos")
def listar_recalculos(
    id_segmento: int,
    page: int = Page,
    page_size: int = PageSize,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    return service.listar_recalculos(
        db, ctx, id_segmento, page=page, page_size=page_size
    )


# --------------------------------------------------------------------------- #
# Dashboard
# --------------------------------------------------------------------------- #
@router.get("/dashboard")
def dashboard(
    meses: int = Query(6, ge=1, le=12),
    fecha_referencia: Optional[date] = None,
    ctx: CrmContext = Depends(require_gestion("crm:read")),
    db: Session = Depends(get_db),
):
    if meses not in (6, 12):
        invalido("El parámetro meses admite 6 o 12")
    return service.dashboard(db, ctx, meses=meses, fecha_referencia=fecha_referencia)
