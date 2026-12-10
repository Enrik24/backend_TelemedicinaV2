"""Persistencia CU37: catálogo de recompensas y cupones emitidos."""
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
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base

ID = BigInteger().with_variant(Integer, "sqlite")
JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")


class Recompensa(Base):
    __tablename__ = "crm_recompensa"

    id_recompensa = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    codigo = Column(String(60), nullable=False)
    nombre = Column(String(150), nullable=False)
    descripcion = Column(Text, nullable=True)
    costo_puntos = Column(Integer, nullable=False)
    tipo = Column(String(40), nullable=False, default="DESCUENTO")
    valor = Column(Numeric(14, 2), nullable=True)
    stock = Column(Integer, nullable=True)
    vigencia_inicio = Column(Date, nullable=False)
    vigencia_fin = Column(Date, nullable=True)
    estado = Column(String(20), nullable=False, default="ACTIVA", server_default="ACTIVA")
    version = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("id_clinica", "codigo", name="uq_crm_recompensa_codigo"),
        CheckConstraint("costo_puntos > 0", name="ck_crm_recompensa_costo"),
        CheckConstraint("stock IS NULL OR stock >= 0", name="ck_crm_recompensa_stock"),
        CheckConstraint(
            "estado IN ('ACTIVA','INACTIVA','BAJA')", name="ck_crm_recompensa_estado"
        ),
        CheckConstraint(
            "vigencia_fin IS NULL OR vigencia_fin >= vigencia_inicio",
            name="ck_crm_recompensa_vigencia",
        ),
        Index("ix_crm_recompensa_clinica_estado", "id_clinica", "estado"),
    )


class Canje(Base):
    __tablename__ = "crm_canje"

    id_canje = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_paciente = Column(
        ID, ForeignKey("pacientes.id_paciente", ondelete="RESTRICT"), nullable=False, index=True
    )
    id_cuenta = Column(
        ID, ForeignKey("crm_cuenta_puntos.id_cuenta", ondelete="RESTRICT"), nullable=False
    )
    id_recompensa = Column(
        ID, ForeignKey("crm_recompensa.id_recompensa", ondelete="RESTRICT"), nullable=False
    )
    codigo_cupon = Column(String(64), nullable=False, unique=True, index=True)
    puntos = Column(Integer, nullable=False)
    recompensa_snapshot = Column(JSON_VALUE, nullable=False)
    estado = Column(String(20), nullable=False, default="ACTIVO", server_default="ACTIVO")
    fecha = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    vence_en = Column(DateTime(timezone=True), nullable=True)
    idempotency_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    id_movimiento_canje = Column(
        ID,
        ForeignKey("crm_movimiento_puntos.id_movimiento", ondelete="RESTRICT"),
        nullable=False,
    )
    id_movimiento_ajuste = Column(
        ID,
        ForeignKey("crm_movimiento_puntos.id_movimiento", ondelete="RESTRICT"),
        nullable=True,
    )
    usado_en = Column(DateTime(timezone=True), nullable=True)
    anulado_en = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "id_clinica",
            "id_paciente",
            "idempotency_key",
            name="uq_crm_canje_idempotencia",
        ),
        UniqueConstraint("id_movimiento_canje", name="uq_crm_canje_movimiento"),
        UniqueConstraint("id_movimiento_ajuste", name="uq_crm_canje_ajuste"),
        CheckConstraint(
            "estado IN ('ACTIVO','USADO','ANULADO','EXPIRADO')", name="ck_crm_canje_estado"
        ),
        CheckConstraint("puntos > 0", name="ck_crm_canje_puntos"),
        Index("ix_crm_canje_clinica_estado", "id_clinica", "estado"),
        Index("ix_crm_canje_paciente_fecha", "id_paciente", "fecha"),
    )
