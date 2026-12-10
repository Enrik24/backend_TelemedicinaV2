"""Autorización CRM: clínica estricta desde la sesión, rol y permiso activos.

CU37/CU38 no reutilizan ``X-Tenant-ID`` como fuente de ámbito: la clínica se
deriva exclusivamente de ``Usuario.id_clinica``. Un usuario, rol o clínica
inactivos, o un rol de otra clínica, producen 403. Un perfil de paciente sin
clínica (o de otra clínica) se trata como inexistente con 404.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import Clinica, Rol, Usuario
from app.modules.medical_records.clinical_documents.dependencies import (
    user_has_permission,
)
from app.modules.medical_records.models import Paciente

from .errors import no_encontrado, prohibido

ROLES_ADMIN = frozenset({"ADMIN", "ADMINISTRADOR", "ADMINISTRACION"})
ROLES_RECEPCION = frozenset({"RECEPCION"})
ROLES_PACIENTE = frozenset({"PACIENTE"})
ROLES_GESTION = ROLES_ADMIN | ROLES_RECEPCION


def normalizar_rol(nombre: Optional[str]) -> str:
    if not nombre:
        return ""
    return "".join(
        c for c in unicodedata.normalize("NFD", nombre.strip().upper())
        if not unicodedata.combining(c)
    )


@dataclass(frozen=True)
class CrmContext:
    user: Usuario
    id_usuario: int
    id_clinica: int
    id_rol: int
    rol: str
    paciente_id: Optional[int] = None


def resolver_paciente(
    db: Session, id_usuario: int, id_clinica: int
) -> Optional[int]:
    """Resuelve el perfil del paciente sólo si pertenece a la clínica de sesión."""
    fila = db.execute(
        select(Paciente.id_paciente, Paciente.id_clinica, Paciente.estado).where(
            Paciente.id_usuario == id_usuario
        )
    ).first()
    if fila is None:
        return None
    id_paciente, clinica, estado = fila
    if clinica is None or int(clinica) != int(id_clinica):
        # ``Paciente.id_clinica IS NULL`` nunca se asocia por aproximación.
        return None
    if (estado or "").strip().upper() != "ACTIVO":
        return None
    return int(id_paciente)


def construir_contexto(
    db: Session,
    user: Usuario,
    permiso: str,
    roles_permitidos: Optional[Iterable[str]] = None,
) -> CrmContext:
    """Valida sesión, clínica, rol y permiso; devuelve el ámbito efectivo."""
    if user is None or user.id_clinica is None:
        prohibido("La cuenta autenticada no está asociada a una clínica")
    if (getattr(user, "estado", "") or "").strip().upper() != "ACTIVO":
        prohibido("La cuenta autenticada no está activa")
    id_clinica = int(user.id_clinica)

    estado_clinica = db.execute(
        select(Clinica.estado).where(Clinica.id_clinica == id_clinica)
    ).scalar_one_or_none()
    if not estado_clinica or estado_clinica.strip().upper() != "ACTIVO":
        prohibido("La clínica de la sesión no está activa")

    fila_rol = db.execute(
        select(Rol.id_rol, Rol.nombre, Rol.estado, Rol.id_clinica).where(
            Rol.id_rol == user.id_rol
        )
    ).first()
    if fila_rol is None:
        prohibido("El rol del usuario no existe")
    _, nombre_rol, estado_rol, rol_clinica = fila_rol
    if (estado_rol or "").strip().upper() != "ACTIVO":
        prohibido("El rol del usuario no está activo")
    if rol_clinica is not None and int(rol_clinica) != id_clinica:
        prohibido("El rol no pertenece a la clínica de la sesión")

    rol = normalizar_rol(nombre_rol)
    if roles_permitidos is not None:
        permitidos = {normalizar_rol(r) for r in roles_permitidos}
        if rol not in permitidos:
            prohibido("El rol del usuario no está autorizado para esta operación")

    if not user_has_permission(db, user.id_rol, permiso):
        prohibido(f"Permiso denegado. Se requiere el permiso '{permiso}'.")

    paciente_id = None
    if rol in ROLES_PACIENTE:
        paciente_id = resolver_paciente(db, user.id_usuario, id_clinica)
        if paciente_id is None:
            no_encontrado(
                "PACIENTE_NO_ENCONTRADO",
                "No existe un perfil de paciente activo en la clínica de la sesión",
            )

    return CrmContext(
        user=user,
        id_usuario=int(user.id_usuario),
        id_clinica=id_clinica,
        id_rol=int(user.id_rol),
        rol=rol,
        paciente_id=paciente_id,
    )


def require_crm(
    permiso: str, roles: Optional[Iterable[str]] = None
):
    """Dependencia FastAPI que exige permiso y, opcionalmente, roles concretos."""

    def dependencia(
        user: Usuario = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> CrmContext:
        return construir_contexto(db, user, permiso, roles)

    return dependencia


def require_paciente(permiso: str = "crm:read"):
    return require_crm(permiso, ROLES_PACIENTE)


def require_gestion(permiso: str):
    return require_crm(permiso, ROLES_GESTION)


def require_admin_crm(permiso: str):
    return require_crm(permiso, ROLES_ADMIN)


def require_lectura_crm():
    """Lectura compartida: ADMIN ve el catálogo completo, PACIENTE solo elegibles."""
    return require_crm("crm:read", ROLES_ADMIN | ROLES_PACIENTE)


def es_paciente(ctx: CrmContext) -> bool:
    return ctx.rol in ROLES_PACIENTE
