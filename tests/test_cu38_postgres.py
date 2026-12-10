"""CU38 en PostgreSQL local desechable: migraciones, trigger de consentimiento y carreras.

Requiere ``CU38_LOCAL_DATABASE_URL`` apuntando a una base PostgreSQL local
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
from app.modules.analytics.crm_common.auth import CrmContext
from app.modules.analytics.loyalty_campaigns import service as campanias
from app.modules.analytics.loyalty_campaigns import worker as worker_cu38
from app.modules.analytics.loyalty_campaigns.models import (
    Campania,
    Consentimiento,
    ConsentimientoEvento,
    Envio,
    EnvioIntento,
    Plantilla,
)
from app.modules.analytics.loyalty_campaigns.schemas import (
    CampaniaCreate,
    ConsentimientoPut,
    PlantillaCreate,
)
from app.modules.analytics.patient_segmentation import service as segmentacion
from app.modules.analytics.patient_segmentation.models import SegmentoPaciente
from app.modules.analytics.patient_segmentation.schemas import SegmentoCreate
from app.modules.appointments.models import Cita, Especialidad, Medico, MedicoEspecialidad
from app.modules.auth.models import Clinica, Permiso, Rol, RolPermiso, Usuario
from app.modules.medical_records.models import Paciente

REV_BASE = "crm_cu37_033"
REV_HEAD = "cu38_crm_campanias_034"


def local_url():
    raw = os.environ.get("CU38_LOCAL_DATABASE_URL", "")
    if not raw:
        pytest.skip(
            "Set CU38_LOCAL_DATABASE_URL to an isolated local PostgreSQL database"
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
        rol_recepcion = ids["RECEPCION"]
        rol_paciente = ids["PACIENTE"]
        db.add_all([
            Usuario(id_usuario=1, id_clinica=1, id_rol=rol_admin, nombres="Admin",
                    apellidos="Uno", correo="a1@pg.com", password_hash="h",
                    estado="ACTIVO"),
            Usuario(id_usuario=2, id_clinica=1, id_rol=rol_paciente,
                    nombres="Paciente", apellidos="Uno", correo="p1@pg.com",
                    password_hash="h", estado="ACTIVO", telefono="777000111"),
            Usuario(id_usuario=3, id_clinica=1, id_rol=rol_recepcion,
                    nombres="Recep", apellidos="Uno", correo="r1@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=4, id_clinica=2, id_rol=rol_admin,
                    nombres="Admin", apellidos="Dos", correo="a2@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=5, id_clinica=2, id_rol=rol_paciente,
                    nombres="Paciente", apellidos="Dos", correo="p2@pg.com",
                    password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=6, id_clinica=1, id_rol=rol_paciente,
                    nombres="Solo", apellidos="Clinica", correo="p5@pg.com",
                    password_hash="h", estado="ACTIVO"),
        ])
        db.add_all([
            Paciente(id_paciente=1, id_clinica=1, id_usuario=2, nombres="Paciente",
                     apellidos="Uno", ci="P1", fecha_nacimiento=date(1990, 1, 1),
                     genero="M", telefono="777000111", correo="p1@pg.com",
                     estado="ACTIVO"),
            Paciente(id_paciente=2, id_clinica=1, id_usuario=6, nombres="Solo",
                     apellidos="Clinica", ci="P5", fecha_nacimiento=date(1985, 1, 1),
                     genero="F", telefono="777000222", correo="p5@pg.com",
                     estado="ACTIVO"),
            Paciente(id_paciente=3, id_clinica=2, id_usuario=5, nombres="Paciente",
                     apellidos="Dos", ci="P2", fecha_nacimiento=date(1992, 1, 1),
                     genero="F", telefono="701", estado="ACTIVO"),
            Paciente(id_paciente=4, id_clinica=None, id_usuario=None, nombres="Legacy",
                     apellidos="Sin Clinica", ci="P4",
                     fecha_nacimiento=date(1980, 1, 1),
                     genero="M", telefono="704", estado="ACTIVO"),
        ])
        db.add_all([
            Especialidad(id_especialidad=1, nombre="Cardiología", estado="activo"),
            Medico(id_medico=1, id_usuario=1, id_clinica=1, matricula_profesional="M-1",
                   estado="activo"),
            MedicoEspecialidad(id_medico=1, id_especialidad=1),
        ])
        db.commit()
    return SessionLocal


@contextmanager
def base_de_desecho():
    """Base nueva: 033 + datos base + upgrade a la cabeza CU38."""
    raw = local_url()
    url = make_url(raw)
    database = "cu34_test_cu38_" + uuid4().hex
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


def _ctx(id_clinica: int, id_usuario: int, id_rol: int, rol: str) -> CrmContext:
    usuario = Usuario(id_usuario=id_usuario, id_clinica=id_clinica, id_rol=id_rol)
    return CrmContext(user=usuario, id_usuario=id_usuario,
                      id_clinica=id_clinica, id_rol=id_rol, rol=rol)


def _ctx_admin(id_clinica: int) -> CrmContext:
    return _ctx(id_clinica, {1: 1, 2: 4}[id_clinica], 1, "ADMIN")


def _detalle_error(exc: Exception) -> str:
    detalle = getattr(exc, "detail", None)
    if isinstance(detalle, dict):
        return detalle.get("codigo", "")
    return str(exc)


def _plantilla_de_prueba(db, id_clinica: int) -> dict:
    return campanias.crear_plantilla(db, _ctx_admin(id_clinica), PlantillaCreate(
        nombre="Promo PG",
        asunto="Hola {{nombre}}",
        cuerpo="Tienes {{saldo}} puntos, nivel {{nivel}}. {{enlace_institucional}}",
    ))


def _segmento_estatico(db, id_clinica: int, nombre: str, miembros: list[int]) -> dict:
    ctx = _ctx_admin(id_clinica)
    segmento = segmentacion.crear_segmento(
        db, ctx, SegmentoCreate(nombre=nombre, tipo="ESTATICO")
    )
    for id_paciente in miembros:
        segmentacion.agregar_miembro(db, ctx, segmento["id_segmento"], id_paciente)
    return segmento


def _campania_email(db, id_clinica: int, nombre: str, id_segmento: int,
                    id_plantilla: int) -> dict:
    campania = campanias.crear_campania(db, _ctx_admin(id_clinica), CampaniaCreate(
        nombre=nombre, id_segmento=id_segmento, id_plantilla=id_plantilla,
        canales=["EMAIL"],
    ))
    return campania


def test_cabeza_unica_tablas_trigger_y_permisos():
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
            esperadas = {
                "crm_regla_puntos", "crm_cuenta_puntos", "crm_movimiento_puntos",
                "crm_recompensa", "crm_canje",
                "crm_segmento", "crm_segmento_paciente", "crm_segmento_recalculo",
                "crm_consentimiento", "crm_consentimiento_evento",
                "crm_plantilla", "crm_campania", "crm_envio", "crm_envio_intento",
            }
            assert esperadas <= tablas
            disparadores = conn.execute(text(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = "
                "'crm_consentimiento_evento'::regclass AND NOT tgisinternal"
            )).scalars().all()
            assert "trg_crm_consentimiento_evento_inmutable" in disparadores

        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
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

            # CU37 sembró crm:read/write/redeem; CU38 agrega campaigns:manage.
            assert permisos_de_rol("ADMIN") == {
                "crm:read", "crm:write", "campaigns:manage"
            }
            assert permisos_de_rol("RECEPCION") == {
                "crm:read", "crm:write", "campaigns:manage"
            }
            assert permisos_de_rol("PACIENTE") == {"crm:read", "crm:redeem"}
            assert permisos_de_rol("MEDICO") == set()


def test_consentimiento_inmutable_idempotente_y_fail_closed():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            ctx = _ctx_admin(1)
            datos = ConsentimientoPut(otorgado=True, origen="FORM_WEB",
                                      version_texto="texto-v1",
                                      evidencia="casilla marcada")
            primera = campanias.registrar_consentimiento(
                db, ctx, 1, "EMAIL", datos, "pg-consent-0001")
            assert primera["otorgado"] is True
            id_evento = int(db.execute(
                select(ConsentimientoEvento.id_evento)
            ).scalars().first())

            replay = campanias.registrar_consentimiento(
                db, ctx, 1, "EMAIL", datos, "pg-consent-0001")
            assert replay["otorgado"] is True
            assert db.execute(
                select(ConsentimientoEvento)
            ).scalars().all().__len__() == 1

            with pytest.raises(Exception) as exc:
                campanias.registrar_consentimiento(
                    db, ctx, 1, "EMAIL",
                    ConsentimientoPut(otorgado=True, origen="FORM_WEB",
                                      version_texto="texto-v1",
                                      evidencia="otra evidencia"),
                    "pg-consent-0001")
            assert _detalle_error(exc.value) == "IDEMPOTENCY_KEY_REUTILIZADA"

            # Paciente de otra clínica y legacy sin clínica: 404 fail-closed.
            for id_paciente in (3, 4):
                with pytest.raises(Exception) as exc:
                    campanias.registrar_consentimiento(
                        db, ctx, id_paciente, "EMAIL",
                        ConsentimientoPut(otorgado=True, origen="FORM_WEB",
                                          version_texto="texto-v1",
                                          evidencia="ok"),
                        f"pg-consent-otro-{id_paciente}")
                assert _detalle_error(exc.value) == "PACIENTE_NO_ENCONTRADO"

        with engine.begin() as conn:
            with pytest.raises(Exception):
                conn.execute(text(
                    "UPDATE crm_consentimiento_evento SET evidencia = 'x' "
                    f"WHERE id_evento = {id_evento}"
                ))
            with pytest.raises(Exception):
                conn.execute(text(
                    f"DELETE FROM crm_consentimiento_evento WHERE id_evento = {id_evento}"
                ))


def test_envios_unicos_y_worker_concurrente_sin_doble_envio():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            ctx = _ctx_admin(1)
            plantilla = _plantilla_de_prueba(db, 1)
            segmento = _segmento_estatico(db, 1, "Estático PG", [1, 2])
            campania = _campania_email(db, 1, "Campaña PG",
                                       segmento["id_segmento"],
                                       plantilla["id_plantilla"])
            for id_paciente in (1, 2):
                campanias.registrar_consentimiento(
                    db, ctx, id_paciente, "EMAIL",
                    ConsentimientoPut(otorgado=True, origen="FORM_WEB",
                                      version_texto="texto-v1", evidencia="ok"),
                    f"pg-env-cons-{id_paciente}")
            resultado = campanias.enviar_campania(db, ctx, campania["id_campania"])
            assert resultado["creados"] == 2
            # Reenvío idempotente: mismos destinatarios, cero duplicados.
            repetido = campanias.enviar_campania(db, ctx, campania["id_campania"])
            assert repetido["existentes"] == 2
            assert repetido["creados"] == 0

        llamadas: list[str] = []

        class AdaptadorContador:
            def enviar(self, correo, titulo, cuerpo, enlace=None):
                llamadas.append(correo)
                from app.modules.communications.notificaciones.adapters import (
                    DeliveryResult,
                )
                return DeliveryResult(exito=True, codigo="ACEPTADO",
                                      mensaje_id=f"pg-{len(llamadas)}")

        def procesar():
            return worker_cu38.procesar_ciclo(
                session_factory=SessionLocal,
                adaptadores={"PWA": AdaptadorContador(),
                             "FLUTTER": AdaptadorContador(),
                             "EMAIL": AdaptadorContador(),
                             "SMS": AdaptadorContador()},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            resumenes = list(pool.map(lambda _: procesar(), range(2)))

        assert sum(r["enviados"] for r in resumenes) == 2
        assert len(llamadas) == 2  # ninguna entrega procesada dos veces
        with engine.begin() as conn:
            filas = conn.execute(text(
                "SELECT estado, intentos FROM crm_envio ORDER BY id_envio"
            )).all()
            assert filas == [("ENVIADO", 1), ("ENVIADO", 1)]
            intentos = conn.execute(text(
                "SELECT numero FROM crm_envio_intento ORDER BY id_envio, numero"
            )).scalars().all()
            assert intentos == [1, 1]
            campania_estado = conn.scalar(text(
                "SELECT estado FROM crm_campania ORDER BY id_campania"
            ))
            assert campania_estado == "COMPLETADA"


def test_recalculo_concurrente_generacion_unica_y_obsoleto():
    with base_de_desecho() as (engine, _):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            db.add(Cita(id_clinica=1, id_paciente=1, id_medico=1, id_especialidad=1,
                        fecha_cita=date.today(), modalidad="VIRTUAL",
                        estado="CONFIRMADA"))
            db.commit()
            ctx = _ctx_admin(1)
            segmento = segmentacion.crear_segmento(
                db, ctx, SegmentoCreate(
                    nombre="Recientes PG", tipo="DINAMICO",
                    reglas={"condiciones": [
                        {"campo": "recencia_dias", "operador": "lte", "valor": 30}
                    ]},
                ))

        def recalcular(_):
            with SessionLocal() as db:
                return segmentacion.recalcular_segmento(
                    db, _ctx_admin(1), segmento["id_segmento"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            resultados = list(pool.map(recalcular, range(2)))

        # El bloqueo de fila en Tx1 serializa las generaciones: nunca hay
        # IntegrityError ni doble generación; una puede quedar OBSOLETO si su
        # evaluación se solapó con el bump del otro.
        estados = [r["estado"] for r in resultados]
        assert set(estados) <= {"COMPLETADO", "OBSOLETO"}
        assert estados.count("COMPLETADO") >= 1
        generaciones = sorted(r["generacion"] for r in resultados)
        assert len(set(generaciones)) == 2

        with engine.begin() as conn:
            total = conn.scalar(text(
                "SELECT count(*) FROM crm_segmento_paciente "
                f"WHERE id_segmento = {segmento['id_segmento']}"
            ))
            assert total == 1
            ejecuciones = conn.execute(text(
                "SELECT estado FROM crm_segmento_recalculo "
                f"WHERE id_segmento = {segmento['id_segmento']} ORDER BY generacion"
            )).scalars().all()
            assert set(ejecuciones) <= {"COMPLETADO", "OBSOLETO"}
            assert len(ejecuciones) == 2


def test_upgrade_downgrade_upgrade_con_guarda_de_evidencia():
    with base_de_desecho() as (engine, database):
        SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        with SessionLocal() as db:
            ctx = _ctx_admin(1)
            plantilla = _plantilla_de_prueba(db, 1)
            segmento = _segmento_estatico(db, 1, "Down PG", [1])
            campania = _campania_email(db, 1, "Down campaña",
                                       segmento["id_segmento"],
                                       plantilla["id_plantilla"])
            campanias.registrar_consentimiento(
                db, ctx, 1, "EMAIL",
                ConsentimientoPut(otorgado=True, origen="FORM_WEB",
                                  version_texto="texto-v1", evidencia="ok"),
                "pg-down-cons-1")
            campanias.enviar_campania(db, ctx, campania["id_campania"])
            id_envio = int(db.execute(
                select(Envio.id_envio).order_by(Envio.id_envio.asc())
            ).scalars().first())
        # Confirmación externa simulada: la entrega ENVIADO deja intentos.
        with SessionLocal() as db:
            worker_cu38.procesar_ciclo(
                session_factory=SessionLocal,
                adaptadores={"PWA": _AdaptadorPg(), "FLUTTER": _AdaptadorPg(),
                             "EMAIL": _AdaptadorPg(), "SMS": _AdaptadorPg()},
            )
        with engine.begin() as conn:
            estado = conn.scalar(
                text(f"SELECT estado FROM crm_envio WHERE id_envio = {id_envio}"))
            assert estado == "ENVIADO"

        # Con evidencia histórica el downgrade se rechaza.
        with pytest.raises(RuntimeError, match="CU38"):
            _run_alembic(database, REV_BASE, down=True)

        # Conciliación de la evidencia: TRUNCATE (DDL, no dispara el trigger
        # row-level del ledger) para permitir el ciclo U/D/U de la migración.
        with engine.begin() as conn:
            conn.execute(text(
                "TRUNCATE crm_envio_intento, crm_envio, crm_consentimiento_evento, "
                "crm_consentimiento CASCADE"
            ))
        _run_alembic(database, REV_BASE, down=True)
        with engine.begin() as conn:
            version = conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert version == REV_BASE
            tablas = {
                fila[0] for fila in conn.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                    "AND tablename LIKE 'crm_%'"
                ))
            }
            assert "crm_campania" not in tablas
        _run_alembic(database, REV_HEAD)
        with engine.begin() as conn:
            version = conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert version == REV_HEAD


class _AdaptadorPg:
    def enviar(self, *args, **kwargs):
        from app.modules.communications.notificaciones.adapters import DeliveryResult

        return DeliveryResult(exito=True, codigo="ACEPTADO", mensaje_id="pg-ok")
