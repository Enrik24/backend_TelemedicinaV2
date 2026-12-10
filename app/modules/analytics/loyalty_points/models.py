"""Persistencia CU37: reglas, cuenta materializada y ledger inmutable."""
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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base

ID = BigInteger().with_variant(Integer, "sqlite")
JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")

EVENTOS = (
    "PERFIL_COMPLETO",
    "TRIAJE_COMPLETADO",
    "CITA_COMPLETADA",
    "PAGO_CONFIRMADO",
    "ADHERENCIA_MENSUAL",
    "REFERIDO",
)


class ReglaPuntos(Base):
    __tablename__ = "crm_regla_puntos"

    id_regla = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    evento = Column(String(40), nullable=False, index=True)
    puntos = Column(Integer, nullable=False)
    condicion = Column(JSON_VALUE, nullable=False, default=dict)
    vigencia_inicio = Column(Date, nullable=False)
    vigencia_fin = Column(Date, nullable=True)
    estado = Column(String(20), nullable=False, default="ACTIVA")
    version = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "id_clinica", "evento", "vigencia_inicio", name="uq_crm_regla_evento_inicio"
        ),
        CheckConstraint("puntos >= 0", name="ck_crm_regla_puntos"),
        CheckConstraint(
            "evento IN ('PERFIL_COMPLETO','TRIAJE_COMPLETADO','CITA_COMPLETADA',"
            "'PAGO_CONFIRMADO','ADHERENCIA_MENSUAL','REFERIDO')",
            name="ck_crm_regla_evento",
        ),
        CheckConstraint("estado IN ('ACTIVA','INACTIVA')", name="ck_crm_regla_estado"),
        CheckConstraint(
            "vigencia_fin IS NULL OR vigencia_fin >= vigencia_inicio",
            name="ck_crm_regla_vigencia",
        ),
        Index("ix_crm_regla_clinica_estado", "id_clinica", "estado", "evento"),
    )


class CuentaPuntos(Base):
    __tablename__ = "crm_cuenta_puntos"

    id_cuenta = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_paciente = Column(
        ID, ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), nullable=False, index=True
    )
    saldo = Column(Integer, nullable=False, default=0, server_default="0")
    total_acumulado = Column(Integer, nullable=False, default=0, server_default="0")
    nivel = Column(String(20), nullable=False, default="BRONCE", server_default="BRONCE")
    estado = Column(String(20), nullable=False, default="ACTIVA", server_default="ACTIVA")
    version = Column(Integer, nullable=False, default=1, server_default="1")
    fecha_actualizacion = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("id_clinica", "id_paciente", name="uq_crm_cuenta_clinica_paciente"),
        CheckConstraint("nivel IN ('BRONCE','PLATA','ORO')", name="ck_crm_cuenta_nivel"),
        CheckConstraint("estado IN ('ACTIVA','INACTIVA')", name="ck_crm_cuenta_estado"),
        Index("ix_crm_cuenta_clinica_nivel", "id_clinica", "nivel"),
    )


class MovimientoPuntos(Base):
    """Ledger append-only; la migración PostgreSQL bloquea UPDATE/DELETE."""

    __tablename__ = "crm_movimiento_puntos"

    id_movimiento = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_cuenta = Column(
        ID, ForeignKey("crm_cuenta_puntos.id_cuenta", ondelete="RESTRICT"), nullable=False
    )
    tipo = Column(String(20), nullable=False)
    puntos = Column(Integer, nullable=False)
    motivo = Column(String(250), nullable=False)
    evento_origen = Column(String(40), nullable=True, index=True)
    id_evento = Column(String(120), nullable=True, index=True)
    id_regla = Column(ID, ForeignKey("crm_regla_puntos.id_regla", ondelete="SET NULL"), nullable=True)
    version_regla = Column(Integer, nullable=True)
    id_movimiento_original = Column(
        ID, ForeignKey("crm_movimiento_puntos.id_movimiento", ondelete="RESTRICT"), nullable=True
    )
    datos_origen = Column(JSON_VALUE, nullable=True)
    idempotency_key = Column(String(128), nullable=False)
    fecha = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("id_clinica", "idempotency_key", name="uq_crm_mov_clinica_idempotencia"),
        CheckConstraint(
            "tipo IN ('ACUMULACION','CANJE','AJUSTE')", name="ck_crm_mov_tipo"
        ),
        CheckConstraint("puntos <> 0", name="ck_crm_mov_puntos_no_cero"),
        CheckConstraint(
            "(tipo = 'ACUMULACION' AND puntos > 0) OR (tipo = 'CANJE' AND puntos < 0) "
            "OR tipo = 'AJUSTE'",
            name="ck_crm_mov_signo",
        ),
        CheckConstraint(
            "tipo <> 'AJUSTE' OR id_movimiento_original IS NOT NULL",
            name="ck_crm_mov_ajuste_original",
        ),
        Index(
            "uq_crm_mov_ajuste_unico",
            "id_movimiento_original",
            unique=True,
            postgresql_where=text("tipo = 'AJUSTE'"),
            sqlite_where=text("tipo = 'AJUSTE'"),
        ),
        Index("ix_crm_mov_cuenta_fecha", "id_cuenta", "fecha"),
        Index("ix_crm_mov_clinica_fecha", "id_clinica", "fecha"),
    )
