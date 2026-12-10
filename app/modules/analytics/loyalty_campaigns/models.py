"""Persistencia CU38: consentimiento comercial, plantillas, campañas y entregas."""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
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

CANALES = ("PUSH", "EMAIL", "SMS")


class Consentimiento(Base):
    """Proyección actual por (clínica, paciente, canal); el historial vive en eventos."""

    __tablename__ = "crm_consentimiento"

    id_consentimiento = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_paciente = Column(
        ID, ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), nullable=False, index=True
    )
    canal = Column(String(10), nullable=False)
    otorgado = Column(Boolean, nullable=False, default=False)
    otorgado_en = Column(DateTime(timezone=True), nullable=True)
    revocado_en = Column(DateTime(timezone=True), nullable=True)
    origen = Column(String(50), nullable=False)
    version_texto = Column(String(80), nullable=False)
    evidencia = Column(String(250), nullable=False)
    actor = Column(ID, ForeignKey("usuarios.id_usuario", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "id_clinica", "id_paciente", "canal", name="uq_crm_consentimiento_canal"
        ),
        CheckConstraint("canal IN ('PUSH','EMAIL','SMS')", name="ck_crm_consentimiento_canal"),
        Index("ix_crm_consentimiento_clinica_canal", "id_clinica", "canal"),
    )


class ConsentimientoEvento(Base):
    """Ledger inmutable de opt-in/opt-out; idempotente por (clínica, clave)."""

    __tablename__ = "crm_consentimiento_evento"

    id_evento = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_paciente = Column(
        ID, ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), nullable=False, index=True
    )
    canal = Column(String(10), nullable=False)
    accion = Column(String(20), nullable=False)
    otorgado = Column(Boolean, nullable=False)
    origen = Column(String(50), nullable=False)
    version_texto = Column(String(80), nullable=False)
    evidencia = Column(String(250), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    actor = Column(ID, ForeignKey("usuarios.id_usuario", ondelete="SET NULL"), nullable=True)
    fecha = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("id_clinica", "idempotency_key", name="uq_crm_consent_evento_clave"),
        CheckConstraint("canal IN ('PUSH','EMAIL','SMS')", name="ck_crm_consent_evento_canal"),
        CheckConstraint(
            "accion IN ('OTORGADO','REVOCADO')", name="ck_crm_consent_evento_accion"
        ),
        Index("ix_crm_consent_evento_paciente", "id_clinica", "id_paciente", "fecha"),
    )


class Plantilla(Base):
    __tablename__ = "crm_plantilla"

    id_plantilla = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    nombre = Column(String(150), nullable=False)
    asunto = Column(String(200), nullable=False)
    cuerpo = Column(Text, nullable=False)
    variables = Column(JSON_VALUE, nullable=False, default=list)
    version = Column(Integer, nullable=False, default=1, server_default="1")
    estado = Column(String(20), nullable=False, default="ACTIVA", server_default="ACTIVA")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("id_clinica", "nombre", name="uq_crm_plantilla_nombre"),
        CheckConstraint("estado IN ('ACTIVA','INACTIVA')", name="ck_crm_plantilla_estado"),
        Index("ix_crm_plantilla_clinica_estado", "id_clinica", "estado"),
    )


class Campania(Base):
    __tablename__ = "crm_campania"

    id_campania = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_segmento = Column(
        ID, ForeignKey("crm_segmento.id_segmento", ondelete="RESTRICT"), nullable=False, index=True
    )
    id_plantilla = Column(
        ID, ForeignKey("crm_plantilla.id_plantilla", ondelete="RESTRICT"), nullable=False
    )
    nombre = Column(String(150), nullable=False)
    canales = Column(JSON_VALUE, nullable=False)
    fecha_inicio = Column(DateTime(timezone=True), nullable=True)
    fecha_fin = Column(DateTime(timezone=True), nullable=True)
    estado = Column(String(30), nullable=False, default="BORRADOR", server_default="BORRADOR")
    version = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("id_clinica", "nombre", name="uq_crm_campania_nombre"),
        CheckConstraint(
            "estado IN ('BORRADOR','PROGRAMADA','EN_ENVIO','COMPLETADA',"
            "'COMPLETADA_CON_ERRORES','CANCELADA')",
            name="ck_crm_campania_estado",
        ),
        CheckConstraint(
            "fecha_fin IS NULL OR fecha_fin > fecha_inicio", name="ck_crm_campania_fechas"
        ),
        Index("ix_crm_campania_clinica_estado", "id_clinica", "estado"),
    )


class Envio(Base):
    """Una sola entrega lógica por campaña/paciente/canal; outbox persistente."""

    __tablename__ = "crm_envio"

    id_envio = Column(ID, primary_key=True, autoincrement=True)
    id_clinica = Column(
        ID, ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False, index=True
    )
    id_campania = Column(
        ID, ForeignKey("crm_campania.id_campania", ondelete="CASCADE"), nullable=False, index=True
    )
    id_paciente = Column(
        ID, ForeignKey("pacientes.id_paciente", ondelete="RESTRICT"), nullable=False, index=True
    )
    canal = Column(String(10), nullable=False)
    estado = Column(String(30), nullable=False, default="PENDIENTE", server_default="PENDIENTE")
    intentos = Column(Integer, nullable=False, default=0, server_default="0")
    fecha_envio = Column(DateTime(timezone=True), nullable=True)
    resultado = Column(String(60), nullable=True)
    ultimo_error = Column(Text, nullable=True)
    ultimo_reintentable = Column(Boolean, nullable=False, default=False)
    proximo_intento_en = Column(DateTime(timezone=True), nullable=True)
    proveedor = Column(String(40), nullable=True)
    modo_entrega = Column(String(20), nullable=True)
    mensaje_id = Column(String(200), nullable=True)
    motivo_omision = Column(String(80), nullable=True)
    resolucion_snapshot = Column(JSON_VALUE, nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "id_campania", "id_paciente", "canal", name="uq_crm_envio_destinatario"
        ),
        UniqueConstraint("id_clinica", "idempotency_key", name="uq_crm_envio_idempotencia"),
        CheckConstraint("canal IN ('PUSH','EMAIL','SMS')", name="ck_crm_envio_canal"),
        CheckConstraint(
            "estado IN ('PENDIENTE','EN_PROCESO','ENVIADO','FALLIDO','OMITIDO',"
            "'CONFIRMACION_PENDIENTE')",
            name="ck_crm_envio_estado",
        ),
        CheckConstraint(
            "intentos BETWEEN 0 AND 3", name="ck_crm_envio_intentos"
        ),
        CheckConstraint(
            "modo_entrega IS NULL OR modo_entrega IN ('REAL','SIMULADA')",
            name="ck_crm_envio_modo",
        ),
        Index("ix_crm_envio_clinica_estado", "id_clinica", "estado"),
        Index("ix_crm_envio_campania_estado", "id_campania", "estado"),
        Index("ix_crm_envio_paciente_fecha", "id_paciente", "fecha_envio"),
    )


class EnvioIntento(Base):
    """Historial por intento; conserva fecha, código, mensaje_id, detalle y modo."""

    __tablename__ = "crm_envio_intento"

    id_intento = Column(ID, primary_key=True, autoincrement=True)
    id_envio = Column(
        ID, ForeignKey("crm_envio.id_envio", ondelete="CASCADE"), nullable=False, index=True
    )
    numero = Column(Integer, nullable=False)
    iniciado_en = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finalizado_en = Column(DateTime(timezone=True), nullable=True)
    codigo_resultado = Column(String(60), nullable=True)
    mensaje_id = Column(String(200), nullable=True)
    detalle = Column(Text, nullable=True)
    modo_entrega = Column(String(20), nullable=True)

    __table_args__ = (
        UniqueConstraint("id_envio", "numero", name="uq_crm_envio_intento_numero"),
        CheckConstraint("numero BETWEEN 1 AND 3", name="ck_crm_envio_intento_numero_rango"),
        CheckConstraint(
            "modo_entrega IS NULL OR modo_entrega IN ('REAL','SIMULADA')",
            name="ck_crm_envio_intento_modo",
        ),
    )
