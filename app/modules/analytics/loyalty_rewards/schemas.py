"""Esquemas de entrada CU37 — recompensas y canje (Pydantic v2 estricto)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal, Optional

from pydantic import Field

from app.modules.analytics.crm_common.schemas import StrictModel


class RecompensaInput(StrictModel):
    codigo: str = Field(min_length=1, max_length=60)
    nombre: str = Field(min_length=1, max_length=150)
    descripcion: Optional[str] = Field(default=None, max_length=2000)
    costo_puntos: int = Field(gt=0, le=10_000_000)
    tipo: str = Field(min_length=1, max_length=40)
    valor: Optional[Decimal] = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    stock: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    vigencia_inicio: date
    vigencia_fin: Optional[date] = None
    estado: Literal["ACTIVA", "INACTIVA"] = "ACTIVA"


class RecompensaCreate(RecompensaInput):
    pass


class RecompensaUpdate(StrictModel):
    version: int = Field(ge=1)
    codigo: Optional[str] = Field(default=None, min_length=1, max_length=60)
    nombre: Optional[str] = Field(default=None, min_length=1, max_length=150)
    descripcion: Optional[str] = Field(default=None, max_length=2000)
    costo_puntos: Optional[int] = Field(default=None, gt=0, le=10_000_000)
    tipo: Optional[str] = Field(default=None, min_length=1, max_length=40)
    valor: Optional[Decimal] = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    stock: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    vigencia_inicio: Optional[date] = None
    vigencia_fin: Optional[date] = None
    estado: Optional[Literal["ACTIVA", "INACTIVA"]] = None


class CanjeCreate(StrictModel):
    id_recompensa: int = Field(gt=0)
