"""Esquemas de entrada CU37 — puntos y reglas (Pydantic v2 estricto)."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import Field

from app.modules.analytics.crm_common.schemas import StrictModel

Evento = Literal[
    "PERFIL_COMPLETO",
    "TRIAJE_COMPLETADO",
    "CITA_COMPLETADA",
    "PAGO_CONFIRMADO",
    "ADHERENCIA_MENSUAL",
    "REFERIDO",
]


class ReglaPuntosCreate(StrictModel):
    evento: Evento
    puntos: int = Field(ge=0, le=1_000_000)
    condicion: dict = Field(default_factory=dict)
    vigencia_inicio: date
    vigencia_fin: Optional[date] = None
    estado: Literal["ACTIVA", "INACTIVA"] = "ACTIVA"


class ReglaPuntosUpdate(StrictModel):
    version: int = Field(ge=1)
    puntos: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    condicion: Optional[dict] = None
    vigencia_inicio: Optional[date] = None
    vigencia_fin: Optional[date] = None
    estado: Optional[Literal["ACTIVA", "INACTIVA"]] = None
