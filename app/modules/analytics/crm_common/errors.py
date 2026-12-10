"""Errores de dominio con el formato ``{"codigo","mensaje"}`` de los contratos."""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException


def detalle(codigo: str, mensaje: str) -> dict[str, str]:
    return {"codigo": codigo, "mensaje": mensaje}


def fallar(status_code: int, codigo: str, mensaje: str) -> None:
    """Lanza un error HTTP con el sobre de dominio de CU37/CU38."""
    raise HTTPException(status_code=status_code, detail=detalle(codigo, mensaje))


def no_encontrado(codigo: str, mensaje: str) -> None:
    fallar(404, codigo, mensaje)


def conflicto(codigo: str, mensaje: str) -> None:
    fallar(409, codigo, mensaje)


def invalido(mensaje: str, codigo: str = "VALIDACION") -> None:
    fallar(422, codigo, mensaje)


def prohibido(mensaje: str = "Acceso denegado") -> None:
    # Autenticación/permiso usan detalle textual según el contrato.
    raise HTTPException(status_code=403, detail=mensaje)


def resumen_error(exc: Exception, limite: int = 180) -> Optional[str]:
    texto = str(exc).strip()
    return texto[:limite] if texto else None
