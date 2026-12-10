"""CU38: segmentos, consentimiento comercial, plantillas, campañas y entregas.

Aditiva y reversible sobre ``crm_cu37_033``. El downgrade se rechaza si existe
consentimiento o entregas registradas (evidencia comercial) y nunca borra el
historial; con tablas vacías es reversible.
"""
from alembic import op
import sqlalchemy as sa

revision = "cu38_crm_campanias_034"
down_revision = "crm_cu37_033"
branch_labels = depends_on = None

_PK = sa.BigInteger().with_variant(sa.Integer, "sqlite")
_FK = sa.BigInteger()

PERMISO_CU38 = (
    "campaigns:manage",
    "Gestionar plantillas, campañas, envíos, reintentos y cancelaciones",
    "crm",
    "manage",
)
# crm:read/crm:write existen desde CU37 para ADMIN; CU38 los extiende a
# RECEPCION y añade campaigns:manage para ADMIN/RECEPCION. Idempotente: nunca
# reasigna ni retira permisos existentes.
MATRIZ_ROLES_PERMISOS = {
    "ADMIN": ["campaigns:manage"],
    "RECEPCION": ["crm:read", "crm:write", "campaigns:manage"],
}


def _lit(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _es_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def sembrar_permisos() -> None:
    nombre, descripcion, modulo, accion = PERMISO_CU38
    op.execute(
        "INSERT INTO permisos (nombre, descripcion, modulo, accion, estado) "
        f"SELECT {_lit(nombre)}, {_lit(descripcion)}, {_lit(modulo)}, {_lit(accion)}, 'ACTIVO' "
        f"WHERE NOT EXISTS (SELECT 1 FROM permisos WHERE nombre = {_lit(nombre)})"
    )
    for rol, permisos in MATRIZ_ROLES_PERMISOS.items():
        for nombre in permisos:
            op.execute(
                "INSERT INTO rol_permisos (id_rol, id_permiso) "
                "SELECT r.id_rol, p.id_permiso FROM roles r, permisos p "
                f"WHERE UPPER(r.nombre) = {_lit(rol)} AND p.nombre = {_lit(nombre)} "
                "AND NOT EXISTS (SELECT 1 FROM rol_permisos rp "
                "WHERE rp.id_rol = r.id_rol AND rp.id_permiso = p.id_permiso)"
            )


def retirar_permisos() -> None:
    nombres = [_lit(PERMISO_CU38[0])]
    # Sólo se retira la asignación de los permisos que CU38 añadió
    # (RECEPCION); los grants preexistentes de CU37 permanecen intactos.
    op.execute(
        "DELETE FROM rol_permisos WHERE id_rol IN (SELECT id_rol FROM roles WHERE UPPER(nombre) = 'RECEPCION') "
        "AND id_permiso IN (SELECT id_permiso FROM permisos WHERE nombre IN ('crm:read', 'crm:write'))"
    )
    op.execute(
        "DELETE FROM rol_permisos WHERE id_permiso IN "
        f"(SELECT id_permiso FROM permisos WHERE nombre IN ({', '.join(nombres)}))"
    )
    op.execute(f"DELETE FROM permisos WHERE nombre IN ({', '.join(nombres)})")


def _crear_ledger_consentimiento() -> None:
    if not _es_postgres():
        return
    op.execute(
        """
        CREATE OR REPLACE FUNCTION crm_consentimiento_evento_inmutable()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'crm_consentimiento_evento es un ledger inmutable';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_crm_consentimiento_evento_inmutable
        BEFORE UPDATE OR DELETE ON crm_consentimiento_evento
        FOR EACH ROW EXECUTE FUNCTION crm_consentimiento_evento_inmutable();
        """
    )


def _retirar_ledger_consentimiento() -> None:
    if not _es_postgres():
        return
    op.execute(
        "DROP TRIGGER IF EXISTS trg_crm_consentimiento_evento_inmutable "
        "ON crm_consentimiento_evento"
    )
    op.execute("DROP FUNCTION IF EXISTS crm_consentimiento_evento_inmutable()")


def upgrade() -> None:
    op.create_table(
        "crm_segmento",
        sa.Column("id_segmento", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("nombre", sa.String(150), nullable=False),
        sa.Column("tipo", sa.String(20), nullable=False, server_default="ESTATICO"),
        sa.Column("reglas", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("estado", sa.String(20), nullable=False, server_default="ACTIVO"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id_clinica", "nombre", name="uq_crm_segmento_nombre"),
        sa.CheckConstraint("tipo IN ('ESTATICO','DINAMICO')", name="ck_crm_segmento_tipo"),
        sa.CheckConstraint("estado IN ('ACTIVO','INACTIVO')", name="ck_crm_segmento_estado"),
    )
    op.create_index("ix_crm_segmento_id_clinica", "crm_segmento", ["id_clinica"])
    op.create_index("ix_crm_segmento_clinica_estado", "crm_segmento", ["id_clinica", "estado"])

    op.create_table(
        "crm_segmento_paciente",
        sa.Column("id_segmento", _FK, sa.ForeignKey("crm_segmento.id_segmento", ondelete="CASCADE"), primary_key=True),
        sa.Column("id_paciente", _FK, sa.ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), primary_key=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("origen", sa.String(20), nullable=False, server_default="MANUAL"),
        sa.Column("asignado_por", _FK, sa.ForeignKey("usuarios.id_usuario", ondelete="SET NULL"), nullable=True),
        sa.Column("fecha_asignacion", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("origen IN ('MANUAL','DINAMICO')", name="ck_crm_segmento_miembro_origen"),
    )
    op.create_index("ix_crm_segmento_paciente_id_clinica", "crm_segmento_paciente", ["id_clinica"])
    op.create_index("ix_crm_segmento_paciente_paciente", "crm_segmento_paciente", ["id_paciente"])

    op.create_table(
        "crm_segmento_recalculo",
        sa.Column("id_recalculo", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_segmento", _FK, sa.ForeignKey("crm_segmento.id_segmento", ondelete="CASCADE"), nullable=False),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("generacion", sa.Integer(), nullable=False),
        sa.Column("reglas_snapshot", sa.JSON(), nullable=False),
        sa.Column("fecha_referencia", sa.Date(), nullable=False),
        sa.Column("estado", sa.String(20), nullable=False, server_default="EN_PROCESO"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("iniciado_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finalizado_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detalle_error", sa.Text(), nullable=True),
        sa.UniqueConstraint("id_segmento", "generacion", name="uq_crm_segmento_recalculo_generacion"),
        sa.CheckConstraint(
            "estado IN ('EN_PROCESO','COMPLETADO','FALLIDO','OBSOLETO')",
            name="ck_crm_segmento_recalculo_estado",
        ),
        sa.CheckConstraint("generacion >= 1", name="ck_crm_segmento_recalculo_generacion"),
    )
    op.create_index("ix_crm_segmento_recalculo_id_segmento", "crm_segmento_recalculo", ["id_segmento"])
    op.create_index("ix_crm_segmento_recalculo_id_clinica", "crm_segmento_recalculo", ["id_clinica"])

    op.create_table(
        "crm_consentimiento",
        sa.Column("id_consentimiento", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_paciente", _FK, sa.ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), nullable=False),
        sa.Column("canal", sa.String(10), nullable=False),
        sa.Column("otorgado", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("otorgado_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocado_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("origen", sa.String(50), nullable=False),
        sa.Column("version_texto", sa.String(80), nullable=False),
        sa.Column("evidencia", sa.String(250), nullable=False),
        sa.Column("actor", _FK, sa.ForeignKey("usuarios.id_usuario", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id_clinica", "id_paciente", "canal", name="uq_crm_consentimiento_canal"),
        sa.CheckConstraint("canal IN ('PUSH','EMAIL','SMS')", name="ck_crm_consentimiento_canal"),
    )
    op.create_index("ix_crm_consentimiento_id_clinica", "crm_consentimiento", ["id_clinica"])
    op.create_index("ix_crm_consentimiento_id_paciente", "crm_consentimiento", ["id_paciente"])
    op.create_index("ix_crm_consentimiento_clinica_canal", "crm_consentimiento", ["id_clinica", "canal"])

    op.create_table(
        "crm_consentimiento_evento",
        sa.Column("id_evento", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_paciente", _FK, sa.ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), nullable=False),
        sa.Column("canal", sa.String(10), nullable=False),
        sa.Column("accion", sa.String(20), nullable=False),
        sa.Column("otorgado", sa.Boolean(), nullable=False),
        sa.Column("origen", sa.String(50), nullable=False),
        sa.Column("version_texto", sa.String(80), nullable=False),
        sa.Column("evidencia", sa.String(250), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("actor", _FK, sa.ForeignKey("usuarios.id_usuario", ondelete="SET NULL"), nullable=True),
        sa.Column("fecha", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id_clinica", "idempotency_key", name="uq_crm_consent_evento_clave"),
        sa.CheckConstraint("canal IN ('PUSH','EMAIL','SMS')", name="ck_crm_consent_evento_canal"),
        sa.CheckConstraint("accion IN ('OTORGADO','REVOCADO')", name="ck_crm_consent_evento_accion"),
    )
    op.create_index("ix_crm_consentimiento_evento_id_clinica", "crm_consentimiento_evento", ["id_clinica"])
    op.create_index("ix_crm_consentimiento_evento_id_paciente", "crm_consentimiento_evento", ["id_paciente"])
    op.create_index(
        "ix_crm_consent_evento_paciente", "crm_consentimiento_evento", ["id_clinica", "id_paciente", "fecha"]
    )

    op.create_table(
        "crm_plantilla",
        sa.Column("id_plantilla", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("nombre", sa.String(150), nullable=False),
        sa.Column("asunto", sa.String(200), nullable=False),
        sa.Column("cuerpo", sa.Text(), nullable=False),
        sa.Column("variables", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("estado", sa.String(20), nullable=False, server_default="ACTIVA"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id_clinica", "nombre", name="uq_crm_plantilla_nombre"),
        sa.CheckConstraint("estado IN ('ACTIVA','INACTIVA')", name="ck_crm_plantilla_estado"),
    )
    op.create_index("ix_crm_plantilla_id_clinica", "crm_plantilla", ["id_clinica"])
    op.create_index("ix_crm_plantilla_clinica_estado", "crm_plantilla", ["id_clinica", "estado"])

    op.create_table(
        "crm_campania",
        sa.Column("id_campania", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_segmento", _FK, sa.ForeignKey("crm_segmento.id_segmento", ondelete="RESTRICT"), nullable=False),
        sa.Column("id_plantilla", _FK, sa.ForeignKey("crm_plantilla.id_plantilla", ondelete="RESTRICT"), nullable=False),
        sa.Column("nombre", sa.String(150), nullable=False),
        sa.Column("canales", sa.JSON(), nullable=False),
        sa.Column("fecha_inicio", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fecha_fin", sa.DateTime(timezone=True), nullable=True),
        sa.Column("estado", sa.String(30), nullable=False, server_default="BORRADOR"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id_clinica", "nombre", name="uq_crm_campania_nombre"),
        sa.CheckConstraint(
            "estado IN ('BORRADOR','PROGRAMADA','EN_ENVIO','COMPLETADA',"
            "'COMPLETADA_CON_ERRORES','CANCELADA')",
            name="ck_crm_campania_estado",
        ),
        sa.CheckConstraint("fecha_fin IS NULL OR fecha_fin > fecha_inicio", name="ck_crm_campania_fechas"),
    )
    op.create_index("ix_crm_campania_id_clinica", "crm_campania", ["id_clinica"])
    op.create_index("ix_crm_campania_id_segmento", "crm_campania", ["id_segmento"])
    op.create_index("ix_crm_campania_clinica_estado", "crm_campania", ["id_clinica", "estado"])

    op.create_table(
        "crm_envio",
        sa.Column("id_envio", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_campania", _FK, sa.ForeignKey("crm_campania.id_campania", ondelete="CASCADE"), nullable=False),
        sa.Column("id_paciente", _FK, sa.ForeignKey("pacientes.id_paciente", ondelete="RESTRICT"), nullable=False),
        sa.Column("canal", sa.String(10), nullable=False),
        sa.Column("estado", sa.String(30), nullable=False, server_default="PENDIENTE"),
        sa.Column("intentos", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fecha_envio", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resultado", sa.String(60), nullable=True),
        sa.Column("ultimo_error", sa.Text(), nullable=True),
        sa.Column("ultimo_reintentable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("proximo_intento_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("proveedor", sa.String(40), nullable=True),
        sa.Column("modo_entrega", sa.String(20), nullable=True),
        sa.Column("mensaje_id", sa.String(200), nullable=True),
        sa.Column("motivo_omision", sa.String(80), nullable=True),
        sa.Column("resolucion_snapshot", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id_campania", "id_paciente", "canal", name="uq_crm_envio_destinatario"),
        sa.UniqueConstraint("id_clinica", "idempotency_key", name="uq_crm_envio_idempotencia"),
        sa.CheckConstraint("canal IN ('PUSH','EMAIL','SMS')", name="ck_crm_envio_canal"),
        sa.CheckConstraint(
            "estado IN ('PENDIENTE','EN_PROCESO','ENVIADO','FALLIDO','OMITIDO',"
            "'CONFIRMACION_PENDIENTE')",
            name="ck_crm_envio_estado",
        ),
        sa.CheckConstraint("intentos BETWEEN 0 AND 3", name="ck_crm_envio_intentos"),
        sa.CheckConstraint(
            "modo_entrega IS NULL OR modo_entrega IN ('REAL','SIMULADA')", name="ck_crm_envio_modo"
        ),
    )
    op.create_index("ix_crm_envio_id_clinica", "crm_envio", ["id_clinica"])
    op.create_index("ix_crm_envio_id_campania", "crm_envio", ["id_campania"])
    op.create_index("ix_crm_envio_id_paciente", "crm_envio", ["id_paciente"])
    op.create_index("ix_crm_envio_clinica_estado", "crm_envio", ["id_clinica", "estado"])
    op.create_index("ix_crm_envio_campania_estado", "crm_envio", ["id_campania", "estado"])
    op.create_index("ix_crm_envio_paciente_fecha", "crm_envio", ["id_paciente", "fecha_envio"])

    op.create_table(
        "crm_envio_intento",
        sa.Column("id_intento", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_envio", _FK, sa.ForeignKey("crm_envio.id_envio", ondelete="CASCADE"), nullable=False),
        sa.Column("numero", sa.Integer(), nullable=False),
        sa.Column("iniciado_en", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finalizado_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("codigo_resultado", sa.String(60), nullable=True),
        sa.Column("mensaje_id", sa.String(200), nullable=True),
        sa.Column("detalle", sa.Text(), nullable=True),
        sa.Column("modo_entrega", sa.String(20), nullable=True),
        sa.UniqueConstraint("id_envio", "numero", name="uq_crm_envio_intento_numero"),
        sa.CheckConstraint("numero BETWEEN 1 AND 3", name="ck_crm_envio_intento_numero_rango"),
        sa.CheckConstraint(
            "modo_entrega IS NULL OR modo_entrega IN ('REAL','SIMULADA')",
            name="ck_crm_envio_intento_modo",
        ),
    )
    op.create_index("ix_crm_envio_intento_id_envio", "crm_envio_intento", ["id_envio"])

    _crear_ledger_consentimiento()
    sembrar_permisos()


def downgrade() -> None:
    bind = op.get_bind()
    eventos_consentimiento = bind.execute(
        sa.text("SELECT COUNT(*) FROM crm_consentimiento_evento")
    ).scalar() or 0
    envios = bind.execute(
        sa.text("SELECT COUNT(*) FROM crm_envio WHERE intentos > 0")
    ).scalar() or 0
    if eventos_consentimiento or envios:
        raise RuntimeError(
            "CU38: no se permite el downgrade con consentimiento o entregas "
            "históricas; la evidencia comercial no se destruye"
        )

    _retirar_ledger_consentimiento()
    retirar_permisos()

    op.drop_index("ix_crm_envio_intento_id_envio", table_name="crm_envio_intento")
    op.drop_table("crm_envio_intento")

    op.drop_index("ix_crm_envio_paciente_fecha", table_name="crm_envio")
    op.drop_index("ix_crm_envio_campania_estado", table_name="crm_envio")
    op.drop_index("ix_crm_envio_clinica_estado", table_name="crm_envio")
    op.drop_index("ix_crm_envio_id_paciente", table_name="crm_envio")
    op.drop_index("ix_crm_envio_id_campania", table_name="crm_envio")
    op.drop_index("ix_crm_envio_id_clinica", table_name="crm_envio")
    op.drop_table("crm_envio")

    op.drop_index("ix_crm_campania_clinica_estado", table_name="crm_campania")
    op.drop_index("ix_crm_campania_id_segmento", table_name="crm_campania")
    op.drop_index("ix_crm_campania_id_clinica", table_name="crm_campania")
    op.drop_table("crm_campania")

    op.drop_index("ix_crm_plantilla_clinica_estado", table_name="crm_plantilla")
    op.drop_index("ix_crm_plantilla_id_clinica", table_name="crm_plantilla")
    op.drop_table("crm_plantilla")

    op.drop_index("ix_crm_consent_evento_paciente", table_name="crm_consentimiento_evento")
    op.drop_index("ix_crm_consentimiento_evento_id_paciente", table_name="crm_consentimiento_evento")
    op.drop_index("ix_crm_consentimiento_evento_id_clinica", table_name="crm_consentimiento_evento")
    op.drop_table("crm_consentimiento_evento")

    op.drop_index("ix_crm_consentimiento_clinica_canal", table_name="crm_consentimiento")
    op.drop_index("ix_crm_consentimiento_id_paciente", table_name="crm_consentimiento")
    op.drop_index("ix_crm_consentimiento_id_clinica", table_name="crm_consentimiento")
    op.drop_table("crm_consentimiento")

    op.drop_index("ix_crm_segmento_recalculo_id_clinica", table_name="crm_segmento_recalculo")
    op.drop_index("ix_crm_segmento_recalculo_id_segmento", table_name="crm_segmento_recalculo")
    op.drop_table("crm_segmento_recalculo")

    op.drop_index("ix_crm_segmento_paciente_paciente", table_name="crm_segmento_paciente")
    op.drop_index("ix_crm_segmento_paciente_id_clinica", table_name="crm_segmento_paciente")
    op.drop_table("crm_segmento_paciente")

    op.drop_index("ix_crm_segmento_clinica_estado", table_name="crm_segmento")
    op.drop_index("ix_crm_segmento_id_clinica", table_name="crm_segmento")
    op.drop_table("crm_segmento")
