"""CU37: tablas CRM de puntos/recompensas, permisos y ledger inmutable.

Aditiva y reversible sobre ``merge_heads_cu20_cu29_032``. El downgrade se
rechaza si existen movimientos o canjes para no destruir historia.
"""
from alembic import op
import sqlalchemy as sa

revision = "crm_cu37_033"
down_revision = "merge_heads_cu20_cu29_032"
branch_labels = depends_on = None

_PK = sa.BigInteger().with_variant(sa.Integer, "sqlite")
_FK = sa.BigInteger()

PERMISOS_CU37 = [
    ("crm:read", "Consultar puntos, recompensas y cupones de la clínica", "crm", "read"),
    ("crm:write", "Configurar reglas y recompensas, anular cupones", "crm", "write"),
    ("crm:redeem", "Canjear puntos por recompensas", "crm", "redeem"),
]

MATRIZ_ROLES_PERMISOS = {
    "ADMIN": ["crm:read", "crm:write"],
    "PACIENTE": ["crm:read", "crm:redeem"],
}


def _lit(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _es_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def sembrar_permisos() -> None:
    for nombre, descripcion, modulo, accion in PERMISOS_CU37:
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
    nombres = ", ".join(_lit(p[0]) for p in PERMISOS_CU37)
    op.execute(
        "DELETE FROM rol_permisos WHERE id_permiso IN "
        f"(SELECT id_permiso FROM permisos WHERE nombre IN ({nombres}))"
    )
    op.execute(f"DELETE FROM permisos WHERE nombre IN ({nombres})")


def _crear_ledger_inmutable() -> None:
    if not _es_postgres():
        return
    op.execute(
        """
        CREATE OR REPLACE FUNCTION crm_movimiento_puntos_inmutable()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'crm_movimiento_puntos es un ledger inmutable';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_crm_movimiento_inmutable
        BEFORE UPDATE OR DELETE ON crm_movimiento_puntos
        FOR EACH ROW EXECUTE FUNCTION crm_movimiento_puntos_inmutable();
        """
    )


def _retirar_ledger_inmutable() -> None:
    if not _es_postgres():
        return
    op.execute("DROP TRIGGER IF EXISTS trg_crm_movimiento_inmutable ON crm_movimiento_puntos")
    op.execute("DROP FUNCTION IF EXISTS crm_movimiento_puntos_inmutable()")


def upgrade() -> None:
    op.create_table(
        "crm_regla_puntos",
        sa.Column("id_regla", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("evento", sa.String(40), nullable=False),
        sa.Column("puntos", sa.Integer(), nullable=False),
        sa.Column("condicion", sa.JSON(), nullable=False),
        sa.Column("vigencia_inicio", sa.Date(), nullable=False),
        sa.Column("vigencia_fin", sa.Date(), nullable=True),
        sa.Column("estado", sa.String(20), nullable=False, server_default="ACTIVA"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("puntos >= 0", name="ck_crm_regla_puntos"),
        sa.CheckConstraint(
            "evento IN ('PERFIL_COMPLETO','TRIAJE_COMPLETADO','CITA_COMPLETADA',"
            "'PAGO_CONFIRMADO','ADHERENCIA_MENSUAL','REFERIDO')",
            name="ck_crm_regla_evento",
        ),
        sa.CheckConstraint("estado IN ('ACTIVA','INACTIVA')", name="ck_crm_regla_estado"),
        sa.CheckConstraint(
            "vigencia_fin IS NULL OR vigencia_fin >= vigencia_inicio",
            name="ck_crm_regla_vigencia",
        ),
        sa.UniqueConstraint("id_clinica", "evento", "vigencia_inicio", name="uq_crm_regla_evento_inicio"),
    )
    op.create_index("ix_crm_regla_puntos_id_clinica", "crm_regla_puntos", ["id_clinica"])
    op.create_index("ix_crm_regla_puntos_evento", "crm_regla_puntos", ["evento"])
    op.create_index("ix_crm_regla_clinica_estado", "crm_regla_puntos", ["id_clinica", "estado", "evento"])

    op.create_table(
        "crm_cuenta_puntos",
        sa.Column("id_cuenta", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_paciente", _FK, sa.ForeignKey("pacientes.id_paciente", ondelete="CASCADE"), nullable=False),
        sa.Column("saldo", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_acumulado", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("nivel", sa.String(20), nullable=False, server_default="BRONCE"),
        sa.Column("estado", sa.String(20), nullable=False, server_default="ACTIVA"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("fecha_actualizacion", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("nivel IN ('BRONCE','PLATA','ORO')", name="ck_crm_cuenta_nivel"),
        sa.CheckConstraint("estado IN ('ACTIVA','INACTIVA')", name="ck_crm_cuenta_estado"),
        sa.UniqueConstraint("id_clinica", "id_paciente", name="uq_crm_cuenta_clinica_paciente"),
    )
    op.create_index("ix_crm_cuenta_puntos_id_clinica", "crm_cuenta_puntos", ["id_clinica"])
    op.create_index("ix_crm_cuenta_puntos_id_paciente", "crm_cuenta_puntos", ["id_paciente"])
    op.create_index("ix_crm_cuenta_clinica_nivel", "crm_cuenta_puntos", ["id_clinica", "nivel"])

    op.create_table(
        "crm_movimiento_puntos",
        sa.Column("id_movimiento", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_cuenta", _FK, sa.ForeignKey("crm_cuenta_puntos.id_cuenta", ondelete="RESTRICT"), nullable=False),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("puntos", sa.Integer(), nullable=False),
        sa.Column("motivo", sa.String(250), nullable=False),
        sa.Column("evento_origen", sa.String(40), nullable=True),
        sa.Column("id_evento", sa.String(120), nullable=True),
        sa.Column("id_regla", _FK, sa.ForeignKey("crm_regla_puntos.id_regla", ondelete="SET NULL"), nullable=True),
        sa.Column("version_regla", sa.Integer(), nullable=True),
        sa.Column(
            "id_movimiento_original",
            _FK,
            sa.ForeignKey("crm_movimiento_puntos.id_movimiento", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("datos_origen", sa.JSON(), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("fecha", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("tipo IN ('ACUMULACION','CANJE','AJUSTE')", name="ck_crm_mov_tipo"),
        sa.CheckConstraint("puntos <> 0", name="ck_crm_mov_puntos_no_cero"),
        sa.CheckConstraint(
            "(tipo = 'ACUMULACION' AND puntos > 0) OR (tipo = 'CANJE' AND puntos < 0) "
            "OR tipo = 'AJUSTE'",
            name="ck_crm_mov_signo",
        ),
        sa.CheckConstraint(
            "tipo <> 'AJUSTE' OR id_movimiento_original IS NOT NULL",
            name="ck_crm_mov_ajuste_original",
        ),
        sa.UniqueConstraint("id_clinica", "idempotency_key", name="uq_crm_mov_clinica_idempotencia"),
    )
    op.create_index("ix_crm_movimiento_puntos_id_clinica", "crm_movimiento_puntos", ["id_clinica"])
    op.create_index("ix_crm_movimiento_puntos_evento_origen", "crm_movimiento_puntos", ["evento_origen"])
    op.create_index("ix_crm_movimiento_puntos_id_evento", "crm_movimiento_puntos", ["id_evento"])
    op.create_index(
        "uq_crm_mov_ajuste_unico",
        "crm_movimiento_puntos",
        ["id_movimiento_original"],
        unique=True,
        postgresql_where=sa.text("tipo = 'AJUSTE'"),
        sqlite_where=sa.text("tipo = 'AJUSTE'"),
    )
    op.create_index("ix_crm_mov_cuenta_fecha", "crm_movimiento_puntos", ["id_cuenta", "fecha"])
    op.create_index("ix_crm_mov_clinica_fecha", "crm_movimiento_puntos", ["id_clinica", "fecha"])

    op.create_table(
        "crm_recompensa",
        sa.Column("id_recompensa", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("codigo", sa.String(60), nullable=False),
        sa.Column("nombre", sa.String(150), nullable=False),
        sa.Column("descripcion", sa.Text(), nullable=True),
        sa.Column("costo_puntos", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(40), nullable=False, server_default="DESCUENTO"),
        sa.Column("valor", sa.Numeric(14, 2), nullable=True),
        sa.Column("stock", sa.Integer(), nullable=True),
        sa.Column("vigencia_inicio", sa.Date(), nullable=False),
        sa.Column("vigencia_fin", sa.Date(), nullable=True),
        sa.Column("estado", sa.String(20), nullable=False, server_default="ACTIVA"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("costo_puntos > 0", name="ck_crm_recompensa_costo"),
        sa.CheckConstraint("stock IS NULL OR stock >= 0", name="ck_crm_recompensa_stock"),
        sa.CheckConstraint("estado IN ('ACTIVA','INACTIVA','BAJA')", name="ck_crm_recompensa_estado"),
        sa.CheckConstraint(
            "vigencia_fin IS NULL OR vigencia_fin >= vigencia_inicio",
            name="ck_crm_recompensa_vigencia",
        ),
        sa.UniqueConstraint("id_clinica", "codigo", name="uq_crm_recompensa_codigo"),
    )
    op.create_index("ix_crm_recompensa_id_clinica", "crm_recompensa", ["id_clinica"])
    op.create_index("ix_crm_recompensa_clinica_estado", "crm_recompensa", ["id_clinica", "estado"])

    op.create_table(
        "crm_canje",
        sa.Column("id_canje", _PK, primary_key=True, autoincrement=True),
        sa.Column("id_clinica", _FK, sa.ForeignKey("clinicas.id_clinica", ondelete="CASCADE"), nullable=False),
        sa.Column("id_paciente", _FK, sa.ForeignKey("pacientes.id_paciente", ondelete="RESTRICT"), nullable=False),
        sa.Column("id_cuenta", _FK, sa.ForeignKey("crm_cuenta_puntos.id_cuenta", ondelete="RESTRICT"), nullable=False),
        sa.Column("id_recompensa", _FK, sa.ForeignKey("crm_recompensa.id_recompensa", ondelete="RESTRICT"), nullable=False),
        sa.Column("codigo_cupon", sa.String(64), nullable=False),
        sa.Column("puntos", sa.Integer(), nullable=False),
        sa.Column("recompensa_snapshot", sa.JSON(), nullable=False),
        sa.Column("estado", sa.String(20), nullable=False, server_default="ACTIVO"),
        sa.Column("fecha", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("vence_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "id_movimiento_canje",
            _FK,
            sa.ForeignKey("crm_movimiento_puntos.id_movimiento", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "id_movimiento_ajuste",
            _FK,
            sa.ForeignKey("crm_movimiento_puntos.id_movimiento", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("usado_en", sa.DateTime(timezone=True), nullable=True),
        sa.Column("anulado_en", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "estado IN ('ACTIVO','USADO','ANULADO','EXPIRADO')", name="ck_crm_canje_estado"
        ),
        sa.CheckConstraint("puntos > 0", name="ck_crm_canje_puntos"),
        sa.UniqueConstraint("id_clinica", "id_paciente", "idempotency_key", name="uq_crm_canje_idempotencia"),
        sa.UniqueConstraint("id_movimiento_canje", name="uq_crm_canje_movimiento"),
        sa.UniqueConstraint("id_movimiento_ajuste", name="uq_crm_canje_ajuste"),
    )
    op.create_index("ix_crm_canje_id_clinica", "crm_canje", ["id_clinica"])
    op.create_index("ix_crm_canje_id_paciente", "crm_canje", ["id_paciente"])
    op.create_index("ix_crm_canje_codigo_cupon", "crm_canje", ["codigo_cupon"], unique=True)
    op.create_index("ix_crm_canje_clinica_estado", "crm_canje", ["id_clinica", "estado"])
    op.create_index("ix_crm_canje_paciente_fecha", "crm_canje", ["id_paciente", "fecha"])

    _crear_ledger_inmutable()
    sembrar_permisos()


def downgrade() -> None:
    bind = op.get_bind()
    movimientos = bind.execute(sa.text("SELECT COUNT(*) FROM crm_movimiento_puntos")).scalar() or 0
    canjes = bind.execute(sa.text("SELECT COUNT(*) FROM crm_canje")).scalar() or 0
    if movimientos or canjes:
        raise RuntimeError(
            "CU37: no se permite el downgrade con movimientos o canjes históricos"
        )

    _retirar_ledger_inmutable()
    retirar_permisos()

    op.drop_index("ix_crm_canje_paciente_fecha", table_name="crm_canje")
    op.drop_index("ix_crm_canje_clinica_estado", table_name="crm_canje")
    op.drop_index("ix_crm_canje_codigo_cupon", table_name="crm_canje")
    op.drop_index("ix_crm_canje_id_paciente", table_name="crm_canje")
    op.drop_index("ix_crm_canje_id_clinica", table_name="crm_canje")
    op.drop_table("crm_canje")

    op.drop_index("ix_crm_recompensa_clinica_estado", table_name="crm_recompensa")
    op.drop_index("ix_crm_recompensa_id_clinica", table_name="crm_recompensa")
    op.drop_table("crm_recompensa")

    op.drop_index("ix_crm_mov_clinica_fecha", table_name="crm_movimiento_puntos")
    op.drop_index("ix_crm_mov_cuenta_fecha", table_name="crm_movimiento_puntos")
    op.drop_index("uq_crm_mov_ajuste_unico", table_name="crm_movimiento_puntos")
    op.drop_index("ix_crm_movimiento_puntos_id_evento", table_name="crm_movimiento_puntos")
    op.drop_index("ix_crm_movimiento_puntos_evento_origen", table_name="crm_movimiento_puntos")
    op.drop_index("ix_crm_movimiento_puntos_id_clinica", table_name="crm_movimiento_puntos")
    op.drop_table("crm_movimiento_puntos")

    op.drop_index("ix_crm_cuenta_clinica_nivel", table_name="crm_cuenta_puntos")
    op.drop_index("ix_crm_cuenta_puntos_id_paciente", table_name="crm_cuenta_puntos")
    op.drop_index("ix_crm_cuenta_puntos_id_clinica", table_name="crm_cuenta_puntos")
    op.drop_table("crm_cuenta_puntos")

    op.drop_index("ix_crm_regla_clinica_estado", table_name="crm_regla_puntos")
    op.drop_index("ix_crm_regla_puntos_evento", table_name="crm_regla_puntos")
    op.drop_index("ix_crm_regla_puntos_id_clinica", table_name="crm_regla_puntos")
    op.drop_table("crm_regla_puntos")
