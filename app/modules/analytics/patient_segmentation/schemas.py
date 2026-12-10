"""Esquemas Pydantic v2 estrictos de CU38 — Paciente 360 y segmentos."""
from __future__ import annotations

from typing import Any, Optional

from pydantic import Field

from app.modules.analytics.crm_common.schemas import StrictModel


class SegmentoCreate(StrictModel):
    nombre: str = Field(min_length=1, max_length=150)
    tipo: str = Field(pattern="^(ESTATICO|DINAMICO)$")
    reglas: Optional[dict[str, Any]] = None


class SegmentoUpdate(StrictModel):
    version: int = Field(ge=1)
    nombre: Optional[str] = Field(default=None, min_length=1, max_length=150)
    reglas: Optional[dict[str, Any]] = None
    estado: Optional[str] = Field(default=None, pattern="^(ACTIVO|INACTIVO)$")


class MiembroCreate(StrictModel):
    id_paciente: int = Field(gt=0)
