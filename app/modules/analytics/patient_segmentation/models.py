"""Persistencia CU38: Paciente 360 es una vista de agregados; aquí los segmentos.

``crm_segmento`` guarda reglas cerradas; ``crm_segmento_paciente`` la membresía
materializada; ``crm_segmento_recalculo`` las ejecuciones generacionales.
"""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base

ID = BigInteger().with_variant(Integer, "sqlite")
JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")


class Segmento(Base):
    __tablename__ = "crm_segmento"

    id_segmento = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    nombre = Column(String(150), nullable=False)
    tipo = Column(String(20), nullable=False, default="ESTATICO")
    reglas = Column(JSON_VALUE, nullable=False, default=dict)
    version = Column(Integer, nullable=False, default=1, server_default="1")
    estado = Column(String(20), nullable=False, default="ACTIVO", server_default="ACTIVO")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("id_clinica", "nombre", name="uq_crm_segmento_nombre"),
        CheckConstraint("tipo IN ('ESTATICO','DINAMICO')", name="ck_crm_segmento_tipo"),
        CheckConstraint(
            "estado IN ('ACTIVO','INACTIVO')", name="ck_crm_segmento_estado"
        ),
        Index("ix_crm_segmento_clinica_estado", "id_clinica", "estado"),
    )


class SegmentoPaciente(Base):
    """Membresía materializada; única por segmento y paciente."""

    __tablename__ = "crm_segmento_paciente"

    id_segmento = Column(
        ID, ForeignKey("crm_segmento.id_segmento", ondelete="CASCADE"), primary_key=True
    )
    id_paciente = Column(
        ID, ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), primary_key=True
    )
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    origen = Column(String(20), nullable=False, default="MANUAL")
    asignado_por = Column(
        ID, ForeignKey("usuarios.id_usuario", ondelete="SET NULL"), nullable=True
    )
    fecha_asignacion = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("origen IN ('MANUAL','DINAMICO')", name="ck_crm_segmento_miembro_origen"),
        Index("ix_crm_segmento_paciente_paciente", "id_paciente"),
    )


class SegmentoRecalculo(Base):
    """Ejecución generacional de un segmento dinámico."""

    __tablename__ = "crm_segmento_recalculo"

    id_recalculo = Column(ID, primary_key=True, autoincrement=True)
    id_segmento = Column(
        ID, ForeignKey("crm_segmento.id_segmento", ondelete="CASCADE"), nullable=False, index=True
    )
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    generacion = Column(Integer, nullable=False)
    reglas_snapshot = Column(JSON_VALUE, nullable=False)
    fecha_referencia = Column(Date, nullable=False)
    estado = Column(String(20), nullable=False, default="EN_PROCESO")
    total = Column(Integer, nullable=False, default=0, server_default="0")
    iniciado_en = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finalizado_en = Column(DateTime(timezone=True), nullable=True)
    detalle_error = Column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("id_segmento", "generacion", name="uq_crm_segmento_recalculo_generacion"),
        CheckConstraint(
            "estado IN ('EN_PROCESO','COMPLETADO','FALLIDO','OBSOLETO')",
            name="ck_crm_segmento_recalculo_estado",
        ),
        CheckConstraint("generacion >= 1", name="ck_crm_segmento_recalculo_generacion"),
        Index("ix_crm_segmento_recalculo_clinica", "id_clinica"),
    )
