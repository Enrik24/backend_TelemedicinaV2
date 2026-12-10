"""Esquemas Pydantic v2 estrictos de CU38 — consentimiento, plantillas y campañas."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import Field

from app.modules.analytics.crm_common.schemas import StrictModel

CANALES_VALIDOS = ("PUSH", "EMAIL", "SMS")


class ConsentimientoPut(StrictModel):
    otorgado: bool
    origen: str = Field(min_length=1, max_length=50)
    version_texto: str = Field(min_length=1, max_length=80)
    evidencia: str = Field(min_length=1, max_length=250)


class PlantillaCreate(StrictModel):
    nombre: str = Field(min_length=1, max_length=150)
    asunto: str = Field(min_length=1, max_length=200)
    cuerpo: str = Field(min_length=1, max_length=4000)


class PlantillaUpdate(StrictModel):
    version: int = Field(ge=1)
    nombre: Optional[str] = Field(default=None, min_length=1, max_length=150)
    asunto: Optional[str] = Field(default=None, min_length=1, max_length=200)
    cuerpo: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    estado: Optional[str] = Field(default=None, pattern="^(ACTIVA|INACTIVA)$")


class CampaniaCreate(StrictModel):
    nombre: str = Field(min_length=1, max_length=150)
    id_segmento: int = Field(gt=0)
    id_plantilla: int = Field(gt=0)
    canales: list[str] = Field(min_length=1, max_length=3)


class CampaniaUpdate(StrictModel):
    version: int = Field(ge=1)
    nombre: Optional[str] = Field(default=None, min_length=1, max_length=150)
    id_segmento: Optional[int] = Field(default=None, gt=0)
    id_plantilla: Optional[int] = Field(default=None, gt=0)
    canales: Optional[list[str]] = Field(default=None, min_length=1, max_length=3)


class CampaniaProgramar(StrictModel):
    version: int = Field(ge=1)
    fecha_inicio: datetime
    fecha_fin: Optional[datetime] = None


class ReconciliarEnvio(StrictModel):
    resultado: str = Field(pattern="^(ACEPTADO|RECHAZADO)$")
    mensaje_id: Optional[str] = Field(default=None, max_length=200)
    evidencia: str = Field(min_length=1, max_length=250)
