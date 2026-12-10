"""Render del mensaje de campaña CU38 con variables reales controladas.

Sólo las variables de la lista blanca llegan al proveedor; los valores se
resuelven por paciente en el momento del envío. ``enlace_institucional`` usa
la URL pública del backend configurada para el tenant.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.modules.analytics.crm_common.errors import no_encontrado
from app.modules.analytics.loyalty_campaigns.models import Campania, Plantilla
from app.modules.analytics.loyalty_points.models import CuentaPuntos
from app.modules.auth.models import Clinica, Usuario
from app.modules.medical_records.models import Paciente

PATRON_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def _nombre_paciente(paciente: Paciente, usuario: Optional[Usuario]) -> str:
    completo = " ".join(
        parte
        for parte in (
            getattr(paciente, "nombres", None),
            getattr(paciente, "apellidos", None),
        )
        if parte
    ).strip()
    if completo:
        return completo
    nombre_usuario = " ".join(
        parte
        for parte in (
            getattr(usuario, "nombres", None) if usuario is not None else None,
            getattr(usuario, "apellidos", None) if usuario is not None else None,
        )
        if parte
    ).strip()
    if nombre_usuario:
        return nombre_usuario
    return "Paciente"


def _cuenta(db: Session, id_paciente: int) -> Optional[CuentaPuntos]:
    return db.execute(
        select(CuentaPuntos).where(CuentaPuntos.id_paciente == id_paciente)
    ).scalar_one_or_none()


def renderizar_mensaje(
    db: Session, id_campania: int, paciente: Paciente, usuario: Optional[Usuario]
) -> dict[str, str]:
    campania = db.execute(
        select(Campania).where(Campania.id_campania == id_campania)
    ).scalar_one_or_none()
    if campania is None:
        no_encontrado(
            "CAMPANIA_NO_ENCONTRADA", "No existe la campaña al renderizar el envío"
        )
    plantilla = db.execute(
        select(Plantilla).where(Plantilla.id_plantilla == campania.id_plantilla)
    ).scalar_one_or_none()
    if plantilla is None:
        no_encontrado(
            "PLANTILLA_NO_ENCONTRADA", "No existe la plantilla al renderizar el envío"
        )
    nombre_clinica = db.execute(
        select(Clinica.nombre).where(Clinica.id_clinica == campania.id_clinica)
    ).scalar_one_or_none()
    cuenta = _cuenta(db, int(paciente.id_paciente))
    valores: dict[str, str] = {
        "nombre": _nombre_paciente(paciente, usuario),
        "clinica": nombre_clinica or "nuestra clínica",
        "saldo": str(int(cuenta.saldo)) if cuenta is not None else "0",
        "nivel": cuenta.nivel if cuenta is not None else "BRONCE",
        "enlace_institucional": settings.PAYMENT_PUBLIC_BASE_URL,
    }

    def render(texto: str) -> str:
        return PATRON_VARIABLE.sub(
            lambda m: valores.get(m.group(1), ""), texto
        )

    return {
        "asunto": render(plantilla.asunto),
        "cuerpo": render(plantilla.cuerpo),
        "enlace": valores["enlace_institucional"],
    }
