"""Esquemas y utilidades comunes a los contratos CRM."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional, Sequence

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def como_utc(valor: Optional[datetime]) -> Optional[datetime]:
    if valor is None:
        return None
    if valor.tzinfo is None:
        return valor.replace(tzinfo=timezone.utc)
    return valor.astimezone(timezone.utc)


def iso(valor: Optional[datetime]) -> Optional[str]:
    normalizado = como_utc(valor)
    return normalizado.isoformat().replace("+00:00", "Z") if normalizado else None


def iso_fecha(valor: Optional[date]) -> Optional[str]:
    return valor.isoformat() if valor else None


def decimal_bob(valor: Any) -> str:
    """Serializa importes BOB con dos decimales exactos."""
    if valor is None:
        return "0.00"
    return str(Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def pagina(items: Sequence[Any], total: int, page: int, page_size: int) -> dict:
    return {
        "items": list(items),
        "total": int(total),
        "page": int(page),
        "page_size": int(page_size),
    }
