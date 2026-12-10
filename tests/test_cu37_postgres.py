"""CU37 en PostgreSQL local desechable: migraciones, inmutabilidad y carreras.

Requiere ``CU37_LOCAL_DATABASE_URL`` apuntando a una base PostgreSQL local
(patrón ``cu34_test_*``). Nunca toca Neon ni bases reales.
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.modules.analytics.loyalty_points import service as puntos
from app.modules.analytics.loyalty_points.models import (
    CuentaPuntos,
    MovimientoPuntos,
)
from app.modules.analytics.loyalty_rewards import service as recompensas
from app.modules.analytics.loyalty_rewards.models import Canje, Recompensa
from app.modules.analytics.loyalty_rewards.schemas import RecompensaCreate
from app.modules.analytics.loyalty_points.schemas import ReglaPuntosCreate
from app.modules.analytics.crm_common.auth import CrmContext
from app.modules.auth.models import Clinica, Permiso, Rol, RolPermiso, Usuario
from app.modules.medical_records.models import Paciente

HOY = date.today()
REV_BASE = "merge_heads_cu20_cu29_032"
REV_HEAD = "crm_cu37_033"


def local_url():
    raw = os.environ.get("CU37_LOCAL_DATABASE_URL", "")
    if not raw:
        pytest.skip(
            "Set CU37_LOCAL_DATABASE_URL to an isolated local PostgreSQL database"
        )
    url = make_url(raw)
    if (
        url.host not in ("127.0.0.1", "localhost")
        or not re.fullmatch(r"cu34_test_[A-Za-z0-9_]+", url.database or "")
        or url.get_backend_name() != "postgresql"
        or url.query
    ):
        pytest.fail("Only explicit local cu34_test_* PostgreSQL databases are allowed")
    return raw


def _run_alembic(database: str, target: str, down: bool = False) -> None:
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    previous = settings.DB_NAME
    settings.DB_NAME = database
    try:
        if down:
            command.downgrade(config, target)
        else:
            command.upgrade(config, target)
    finally:
        settings.DB_NAME = previous


def _sembrar_base(engine) -> sessionmaker:
    """Datos previos a CU37: dos clínicas, usuarios y pacientes; uno legacy.

    Reutiliza los roles globales sembrados por migraciones previas (ADMIN,
    MEDICO, PACIENTE): la migración CU37 les asigna los permisos por nombre
    (tarea 2.3) y así se comprueba el sembrado real.
    """
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    with SessionLocal() as db:
        db.add_all([
            Clinica(id_clinica=1, nombre="Central", estado="ACTIVO"),
            Clinica(id_clinica=2, nombre="Otra", estado="ACTIVO"),
        ])
        db.flush()
        ids = dict(db.execute(
            select(Rol.nombre, Rol.id_rol).where(Rol.id_clinica.is_(None))
        ).all())
        rol_admin = ids["ADMIN"]
        rol_paciente = ids["PACIENTE"]
        rol_medico = ids["MEDICO"]
        db.add_all([
            Usuario(id_usuario=1, id_clinica=1, id_rol=rol_admin, nombres="Admin",
                    apellidos="Uno", correo="a1@pg.com", password_hash="h",
                    estado="ACTIVO"),
            Usuario(id_usuario=2, id_clinica=1, id_rol=rol_paciente,
                    nombres="Paciente", apellidos="Uno", correo="p1@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=3, id_clinica=1, id_rol=rol_paciente,
                    nombres="Paciente", apellidos="Dos", correo="p3@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=4, id_clinica=2, id_rol=rol_paciente,
                    nombres="Paciente", apellidos="Otra", correo="p2@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=5, id_clinica=1, id_rol=rol_medico,
                    nombres="Medico", apellidos="Uno", correo="m1@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=6, id_clinica=2, id_rol=rol_admin,
                    nombres="Admin", apellidos="Dos", correo="a2@pg.com",
                    password_hash="h", estado="ACTIVO"),
        ])
        db.add_all([
            Paciente(id_paciente=1, id_clinica=1, id_usuario=2, nombres="Paciente",
                     apellidos="Uno", ci="P1", fecha_nacimiento=date(1990, 1, 1),
                     genero="M", telefono="700", estado="ACTIVO"),
            Paciente(id_paciente=2, id_clinica=1, id_usuario=3, nombres="Paciente",
                     apellidos="Dos", ci="P3", fecha_nacimiento=date(1991, 1, 1),
                     genero="F", telefono="703", estado="ACTIVO"),
            Paciente(id_paciente=3, id_clinica=2, id_usuario=4, nombres="Paciente",
                     apellidos="Otra", ci="P2", fecha_nacimiento=date(1992, 1, 1),
                     genero="F", telefono="701", estado="ACTIVO"),
            # Legacy fail-closed: nunca debe aparecer en ninguna clínica.
            Paciente(id_paciente=4, id_clinica=None, id_usuario=5, nombres="Legacy",
                     apellidos="Sin Clinica", ci="P4",
                     fecha_nacimiento=date(1980, 1, 1),
                     genero="M", telefono="704", estado="ACTIVO"),
        ])
        db.commit()
    return SessionLocal


@contextmanager
def base_de_desecho():
    """Base nueva: 032 + datos base + upgrade a la cabeza CU37."""
    raw = local_url()
    url = make_url(raw)
    database = "cu34_test_cu37_" + uuid4().hex
    raiz = create_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    engine = None
    with raiz.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{database}"')
    try:
        _run_alembic(database, REV_BASE)
        engine = create_engine(url.set(database=database), pool_pre_ping=True)
        SessionLocal = _sembrar_base(engine)
        _run_alembic(database, REV_HEAD)
        yield engine, database
    finally:
        if engine is not None:
            engine.dispose()
        with raiz.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{database}"')
        raiz.dispose()


ID_USUARIO_ADMIN = {1: 1, 2: 6}


def _ctx_admin(id_clinica: int, id_usuario: int | None = None):
    actor = id_usuario if id_usuario is not None else ID_USUARIO_ADMIN[id_clinica]
    usuario = Usuario(id_usuario=actor, id_clinica=id_clinica, id_rol=1)
    return CrmContext(user=usuario, id_usuario=actor,
                      id_clinica=id_clinica, id_rol=1, rol="ADMIN")


ID_USUARIO_PACIENTE = {1: 2, 2: 3, 3: 4}


def _ctx_paciente(id_clinica: int, id_paciente: int):
    actor = ID_USUARIO_PACIENTE[id_paciente]
    usuario = Usuario(id_usuario=actor, id_clinica=id_clinica, id_rol=2)
    return CrmContext(user=usuario, id_usuario=actor,
                      id_clinica=id_clinica, id_rol=2, rol="PACIENTE",
                      paciente_id=id_paciente)


def _regla(db, id_clinica: int, evento: str, puntos_: int, **kwargs):
    ctx = _ctx_admin(id_clinica)
    return puntos.crear_regla(
        db, ctx,
        ReglaPuntosCreate(evento=evento, puntos=puntos_,
                          condicion=kwargs.get("condicion", {}),
                          vigencia_inicio=kwargs.get("inicio", HOY),
                          vigencia_fin=kwargs.get("fin")),
    )


def _crear_recompensa(db, id_clinica: int, **kwargs) -> dict:
    return recompensas.crear_recompensa(db, _ctx_admin(id_clinica), RecompensaCreate(
        codigo=kwargs["codigo"], nombre=kwargs["nombre"],
        costo_puntos=kwargs["costo_puntos"], tipo=kwargs.get("tipo", "DESCUENTO"),
        valor=kwargs.get("valor"), stock=kwargs.get("stock"),
        vigencia_inicio=kwargs.get("inicio", HOY),
        vigencia_fin=kwargs.get("fin"),
    ))


def _detalle_error(exc: Exception) -> str:
    detalle = getattr(exc, "detail", None)
    if isinstance(detalle, dict):
        return detalle.get("codigo", "")
    return str(exc)


def test_cabeza_unica_tablas_y_trigger():
    with base_de_desecho() as (engine, _):
        with engine.connect() as conn:
            version = conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert version == REV_HEAD
            tablas = {
                fila[0] for fila in conn.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                    "AND tablename LIKE 'crm_%'"
                ))
            }
            assert tablas == {
                "crm_regla_puntos", "crm_cuenta_puntos", "crm_movimiento_puntos",
                "crm_recompensa", "crm_canje",
            }
            disparadores = conn.execute(text(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = "
                "'crm_movimiento_puntos'::regclass AND NOT tgisinternal"
            )).scalars().all()
            assert "trg_crm_movimiento_inmutable" in disparadores


def test_permisos_sembrados_por_la_migracion():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            crm = dict(db.execute(
                select(Permiso.nombre, Permiso.id_permiso).where(
                    Permiso.modulo == "crm")
            ).all())
            assert set(crm) == {"crm:read", "crm:write", "crm:redeem"}

            ids_rol = dict(db.execute(
                select(Rol.nombre, Rol.id_rol).where(Rol.id_clinica.is_(None))
            ).all())

            def permisos_de_rol(nombre: str) -> set[str]:
                return set(db.execute(
                    select(Permiso.nombre)
                    .join(RolPermiso, RolPermiso.id_permiso == Permiso.id_permiso)
                    .where(RolPermiso.id_rol == ids_rol[nombre],
                           Permiso.modulo == "crm")
                ).scalars().all())

            assert permisos_de_rol("ADMIN") == {"crm:read", "crm:write"}
            assert permisos_de_rol("PACIENTE") == {"crm:read", "crm:redeem"}
            assert permisos_de_rol("MEDICO") == set()   # MEDICO sin acceso
            assert permisos_de_rol("RECEPCION") == set()  # RECEPCION sin acceso CU37


def test_ledger_inmutable_y_unicos():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            _regla(db, 1, "CITA_COMPLETADA", 50)
            mov = puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="cita:pg1",
                id_paciente=1, id_clinica=1, id_usuario_actor=1,
            )
            assert mov["puntos"] == 50
            id_mov = mov["id_movimiento"]
            # Misma referencia externa en otra clínica crea un movimiento propio.
            _regla(db, 2, "CITA_COMPLETADA", 60)
            mov_otra = puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="cita:pg1",
                id_paciente=3, id_clinica=2, id_usuario_actor=1,
            )
            assert mov_otra["id_movimiento"] != id_mov
            assert mov_otra["puntos"] == 60

        with engine.begin() as conn:
            with pytest.raises(Exception):
                conn.execute(text(
                    "UPDATE crm_movimiento_puntos SET puntos = 999 "
                    f"WHERE id_movimiento = {id_mov}"
                ))
            with pytest.raises(Exception):
                conn.execute(text(
                    f"DELETE FROM crm_movimiento_puntos WHERE id_movimiento = {id_mov}"
                ))

        with engine.begin() as conn:
            clave = conn.scalar(text(
                "SELECT idempotency_key FROM crm_movimiento_puntos "
                f"WHERE id_movimiento = {id_mov}"))
            cuenta = conn.scalar(text(
                "SELECT id_cuenta FROM crm_cuenta_puntos "
                "WHERE id_paciente = 1"))
            with pytest.raises(IntegrityError):
                conn.execute(text(
                    "INSERT INTO crm_movimiento_puntos (id_clinica, id_cuenta, "
                    "tipo, puntos, motivo, idempotency_key) VALUES "
                    f"(1, {cuenta}, 'ACUMULACION', 5, 'dup', '{clave}')"
                ))


def test_acumulacion_concurrente_un_solo_movimiento():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            _regla(db, 1, "PAGO_CONFIRMADO", 20,
                   condicion={"monto_bloque": "100.00"})

        def acumular(_):
            with SessionLocal() as db:
                return puntos.acumular_evento(
                    db, evento_origen="PAGO_CONFIRMADO", id_evento="pago:race",
                    id_paciente=1, id_clinica=1,
                    datos_origen={"monto": "150.00", "moneda": "BOB"},
                    id_usuario_actor=1,
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            resultados = list(pool.map(acumular, range(2)))

        assert all(r is not None for r in resultados)
        assert resultados[0]["id_movimiento"] == resultados[1]["id_movimiento"]
        with SessionLocal() as db:
            puntos_registrados = db.execute(
                select(MovimientoPuntos.puntos).where(
                    MovimientoPuntos.evento_origen == "PAGO_CONFIRMADO")
            ).scalars().all()
            assert puntos_registrados == [20]
            cuenta = db.execute(select(CuentaPuntos).where(
                CuentaPuntos.id_paciente == 1)).scalar_one()
            assert cuenta.saldo == 20 and cuenta.total_acumulado == 20


def test_canjes_concurrentes_stock_y_saldo():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            _regla(db, 1, "CITA_COMPLETADA", 500)
            for paciente in (1, 2):
                puntos.acumular_evento(
                    db, evento_origen="CITA_COMPLETADA",
                    id_evento=f"carga:{paciente}", id_paciente=paciente,
                    id_clinica=1, id_usuario_actor=1,
                )
            recompensa = _crear_recompensa(db, 1, codigo="UNICO",
                                           nombre="Único", costo_puntos=200,
                                           stock=1)

        def canjear(args):
            id_paciente, clave = args
            with SessionLocal() as db:
                try:
                    cupon, creado = recompensas.canjear(
                        db, _ctx_paciente(1, id_paciente),
                        id_recompensa=recompensa["id_recompensa"],
                        idempotency_key=clave,
                    )
                    return {"creado": creado, "paciente": id_paciente}
                except Exception as exc:
                    return {"error": _detalle_error(exc)}

        with ThreadPoolExecutor(max_workers=2) as pool:
            resultados = list(pool.map(canjear, [(1, "race-1"), (2, "race-2")]))

        exitosos = [r for r in resultados if r.get("creado")]
        fallidos = [r for r in resultados if r.get("error")]
        assert len(exitosos) == 1
        assert len(fallidos) == 1
        assert fallidos[0]["error"] == "RECOMPENSA_SIN_STOCK"
        ganador = exitosos[0]["paciente"]
        with SessionLocal() as db:
            rec = db.get(Recompensa, recompensa["id_recompensa"])
            assert rec.stock == 0
            assert len(db.execute(select(Canje)).scalars().all()) == 1
            saldo1 = db.scalar(select(CuentaPuntos.saldo).where(
                CuentaPuntos.id_paciente == 1))
            saldo2 = db.scalar(select(CuentaPuntos.saldo).where(
                CuentaPuntos.id_paciente == 2))
            saldos = sorted([saldo1, saldo2])
            assert saldos == [300, 500]
            assert (saldo1 == 300) == (ganador == 1)

        # Dos canjes que compiten por el mismo saldo (300, el exacto del
        # ganador): exactamente uno procede y deja el saldo en 0.
        with SessionLocal() as db:
            r2 = _crear_recompensa(db, 1, codigo="DUELO-A", nombre="Duelo A",
                                   costo_puntos=300, stock=5)
            r3 = _crear_recompensa(db, 1, codigo="DUELO-B", nombre="Duelo B",
                                   costo_puntos=300, stock=5)

        def duelo(args):
            id_recompensa, clave = args
            with SessionLocal() as db:
                try:
                    cupon, creado = recompensas.canjear(
                        db, _ctx_paciente(1, ganador),
                        id_recompensa=id_recompensa, idempotency_key=clave,
                    )
                    return {"creado": creado}
                except Exception as exc:
                    return {"error": _detalle_error(exc)}

        with ThreadPoolExecutor(max_workers=2) as pool:
            duelos = list(pool.map(duelo, [(r2["id_recompensa"], "duelo-1"),
                                           (r3["id_recompensa"], "duelo-2")]))
        assert sum(1 for d in duelos if d.get("creado")) == 1
        with SessionLocal() as db:
            saldo_final = db.scalar(select(CuentaPuntos.saldo).where(
                CuentaPuntos.id_paciente == ganador))
            assert saldo_final == 0


def test_anulacion_y_expiracion_concurrentes_una_compensacion():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            _regla(db, 1, "CITA_COMPLETADA", 500)
            puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="carga:anul",
                id_paciente=1, id_clinica=1, id_usuario_actor=1,
            )
            recompensa = _crear_recompensa(db, 1, codigo="ANUL",
                                           nombre="Anulable",
                                           costo_puntos=200, stock=3)
            cupon, _ = recompensas.canjear(
                db, _ctx_paciente(1, 1),
                id_recompensa=recompensa["id_recompensa"],
                idempotency_key="anul-1",
            )
            id_canje = cupon["id_canje"]

        def anular():
            with SessionLocal() as db:
                try:
                    recompensas.anular_cupon(db, _ctx_admin(1), id_canje)
                    return "anulado"
                except Exception as exc:
                    return _detalle_error(exc)

        def expirar():
            with SessionLocal() as db:
                try:
                    procesados = recompensas.expirar_cupones_vencidos(db)
                    return f"worker:{procesados}"
                except Exception:
                    db.rollback()
                    return "worker:error"

        with ThreadPoolExecutor(max_workers=2) as pool:
            futuros = [pool.submit(anular), pool.submit(expirar)]
            resultados = [f.result() for f in futuros]

        with SessionLocal() as db:
            canje = db.get(Canje, id_canje)
            assert canje.estado in ("ANULADO", "EXPIRADO")
            ajustes = db.execute(select(MovimientoPuntos).where(
                MovimientoPuntos.tipo == "AJUSTE")).scalars().all()
            assert len(ajustes) == 1
            assert ajustes[0].puntos == 200
            saldo = db.scalar(select(CuentaPuntos.saldo).where(
                CuentaPuntos.id_paciente == 1))
            assert saldo == 500


def test_paciente_legacy_y_cruce_clinicas_fail_closed():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            _regla(db, 1, "CITA_COMPLETADA", 50)
            _regla(db, 2, "CITA_COMPLETADA", 50)
            # Paciente de la clínica 2 no acumula en la clínica 1.
            assert puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="cruce:1",
                id_paciente=3, id_clinica=1, id_usuario_actor=1,
            ) is None
            # Paciente legacy (id_clinica NULL) nunca acumula.
            assert puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="cruce:2",
                id_paciente=4, id_clinica=1, id_usuario_actor=1,
            ) is None
            assert puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="cruce:3",
                id_paciente=4, id_clinica=2, id_usuario_actor=1,
            ) is None
            assert db.execute(select(MovimientoPuntos)).scalars().all() == []
            assert db.execute(select(CuentaPuntos)).scalars().all() == []


def test_upgrade_downgrade_upgrade_ciclo():
    """Bases separadas: con datos el downgrade se rechaza; sobre REV_BASE
    la revisión crm_cu37_033 es reversible (U/D/U). El ciclo no baja a
    ``base`` porque la migración CU35 (022) prohíbe por diseño el downgrade
    por debajo de sí misma."""
    with base_de_desecho() as (engine, database):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            _regla(db, 1, "CITA_COMPLETADA", 50)
            mov = puntos.acumular_evento(
                db, evento_origen="CITA_COMPLETADA", id_evento="hist:1",
                id_paciente=1, id_clinica=1, id_usuario_actor=1,
            )
            assert mov is not None
        with pytest.raises(Exception):
            _run_alembic(database, REV_BASE, down=True)
        with engine.connect() as conn:
            assert conn.scalar(
                text("SELECT COUNT(*) FROM crm_movimiento_puntos")) == 1
            assert conn.scalar(
                text("SELECT version_num FROM alembic_version")) == REV_HEAD

    with base_de_desecho() as (engine, database):
        _run_alembic(database, REV_BASE)
        _run_alembic(database, REV_HEAD)
        _run_alembic(database, REV_BASE, down=True)
        with engine.connect() as conn:
            assert conn.scalar(
                text("SELECT version_num FROM alembic_version")) == REV_BASE
            for tabla in ("crm_regla_puntos", "crm_canje", "pacientes", "roles"):
                existe = conn.execute(text(
                    "SELECT 1 FROM pg_tables WHERE tablename = :t"), {"t": tabla}
                ).scalar()
                assert bool(existe) == (tabla in ("pacientes", "roles")), tabla
        _run_alembic(database, REV_HEAD)
        with engine.connect() as conn:
            assert conn.scalar(
                text("SELECT version_num FROM alembic_version")) == REV_HEAD
            for tabla in ("crm_regla_puntos", "crm_canje", "pacientes", "roles"):
                existe = conn.execute(text(
                    "SELECT 1 FROM pg_tables WHERE tablename = :t"), {"t": tabla}
                ).scalar()
                assert existe == 1, tabla
