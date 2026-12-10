"""CU37 puntos y recompensas: contrato, aislamiento, idempotencia y canje."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import Clinica, Permiso, Rol, RolPermiso, Usuario
from app.modules.medical_records.models import Paciente
from app.modules.analytics.loyalty_points import service as puntos
from app.modules.analytics.loyalty_points.models import CuentaPuntos, MovimientoPuntos
from app.modules.analytics.loyalty_rewards.models import Canje, Recompensa

BASE = "/api/v1/crm"
HOY = date.today()


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as db:
        db.add_all([
            Clinica(id_clinica=1, nombre="Central", estado="ACTIVO"),
            Clinica(id_clinica=2, nombre="Otra", estado="ACTIVO"),
            Rol(id_rol=1, id_clinica=1, nombre="Administración", estado="ACTIVO"),
            Rol(id_rol=2, id_clinica=1, nombre="Paciente", estado="ACTIVO"),
            Rol(id_rol=3, id_clinica=1, nombre="Médico", estado="ACTIVO"),
            Rol(id_rol=4, id_clinica=2, nombre="Administración", estado="ACTIVO"),
            Rol(id_rol=5, id_clinica=2, nombre="Paciente", estado="ACTIVO"),
        ])
        permisos = {
            "crm:read": ("Consultar", "read"),
            "crm:write": ("Configurar", "write"),
            "crm:redeem": ("Canjear", "redeem"),
        }
        for i, (nombre, (desc, accion)) in enumerate(permisos.items(), start=1):
            db.add(Permiso(id_permiso=i, nombre=nombre, descripcion=desc,
                           modulo="crm", accion=accion, estado="ACTIVO"))
        db.add_all([
            RolPermiso(id_rol=1, id_permiso=1), RolPermiso(id_rol=1, id_permiso=2),
            RolPermiso(id_rol=2, id_permiso=1), RolPermiso(id_rol=2, id_permiso=3),
            RolPermiso(id_rol=4, id_permiso=1), RolPermiso(id_rol=4, id_permiso=2),
            RolPermiso(id_rol=5, id_permiso=1), RolPermiso(id_rol=5, id_permiso=3),
        ])
        db.add_all([
            Usuario(id_usuario=1, id_clinica=1, id_rol=1, nombres="Admin", apellidos="Uno",
                    correo="a1@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=2, id_clinica=1, id_rol=2, nombres="Paciente", apellidos="Uno",
                    correo="p1@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=3, id_clinica=2, id_rol=4, nombres="Admin", apellidos="Dos",
                    correo="a2@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=4, id_clinica=2, id_rol=5, nombres="Paciente", apellidos="Dos",
                    correo="p2@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=5, id_clinica=1, id_rol=3, nombres="Medico", apellidos="Uno",
                    correo="m1@x.com", password_hash="h", estado="ACTIVO"),
        ])
        db.add_all([
            Paciente(id_paciente=1, id_clinica=1, id_usuario=2, nombres="Paciente",
                     apellidos="Uno", ci="1", fecha_nacimiento=date(1990, 1, 1),
                     genero="M", telefono="700", estado="ACTIVO"),
            Paciente(id_paciente=2, id_clinica=2, id_usuario=4, nombres="Paciente",
                     apellidos="Dos", ci="2", fecha_nacimiento=date(1990, 1, 1),
                     genero="F", telefono="701", estado="ACTIVO"),
        ])
        db.commit()

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    actores: dict[int, int] = {}

    def override_user():
        db = SessionLocal()
        try:
            return db.get(Usuario, actores["id"])
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_user
    cliente = TestClient(app)

    def login(uid: int):
        actores["id"] = uid

    def nuevo_db() -> Session:
        return SessionLocal()

    yield cliente, login, nuevo_db
    cliente.close()
    app.dependency_overrides.clear()
    engine.dispose()


def _regla(db: Session, id_clinica: int, evento: str, puntos_: int,
           inicio: date, fin: date | None = None, condicion: dict | None = None):
    return puntos.crear_regla(
        db,
        _ctx(id_clinica, 1 if id_clinica == 1 else 3),
        __import__(
            "app.modules.analytics.loyalty_points.schemas", fromlist=["ReglaPuntosCreate"]
        ).ReglaPuntosCreate(
            evento=evento, puntos=puntos_, condicion=condicion or {},
            vigencia_inicio=inicio, vigencia_fin=fin,
        ),
    )


def _ctx(id_clinica: int, id_usuario: int):
    from app.modules.analytics.crm_common.auth import CrmContext

    db_user = Usuario(id_usuario=id_usuario, id_clinica=id_clinica, id_rol=1)
    return CrmContext(
        user=db_user, id_usuario=id_usuario, id_clinica=id_clinica,
        id_rol=1, rol="ADMIN",
    )


def test_reglas_crud_solape_version_y_permisos(env):
    c, login, ndb = env
    with ndb() as db:
        _regla(db, 1, "CITA_COMPLETADA", 50, HOY, HOY + timedelta(days=30))

    login(5)  # MEDICO no tiene crm:*
    assert c.get(f"{BASE}/reglas-puntos").status_code == 403

    login(1)
    r = c.post(f"{BASE}/reglas-puntos", json={
        "evento": "PAGO_CONFIRMADO", "puntos": 20,
        "condicion": {"monto_bloque": "100.00"},
        "vigencia_inicio": str(HOY), "vigencia_fin": str(HOY + timedelta(days=10)),
    })
    assert r.status_code == 201, r.text
    regla = r.json()
    assert regla["version"] == 1

    assert c.post(f"{BASE}/reglas-puntos", json={
        "evento": "CITA_COMPLETADA", "puntos": 10,
        "condicion": {}, "vigencia_inicio": str(HOY),
    }).json()["detail"]["codigo"] == "REGLA_SOLAPADA"

    assert c.post(f"{BASE}/reglas-puntos", json={
        "evento": "CITA_COMPLETADA", "puntos": -1,
        "condicion": {}, "vigencia_inicio": str(HOY),
    }).status_code == 422

    r = c.patch(f"{BASE}/reglas-puntos/{regla['id_regla']}", json={
        "version": 1, "puntos": 30,
    })
    assert r.status_code == 200 and r.json()["version"] == 2
    r = c.patch(f"{BASE}/reglas-puntos/{regla['id_regla']}", json={
        "version": 1, "puntos": 40,
    })
    assert r.status_code == 409
    assert r.json()["detail"]["codigo"] == "REGLA_DESACTUALIZADA"

    login(3)  # ADMIN de otra clínica
    assert c.get(f"{BASE}/reglas-puntos/{regla['id_regla']}").status_code == 404


def test_acumulacion_idempotente_pago_bloques_niveles_y_ajuste(env):
    _, _, ndb = env
    with ndb() as db:
        _regla(db, 1, "PAGO_CONFIRMADO", 20, HOY, condicion={"monto_bloque": "100.00"})

    with ndb() as db:
        mov = puntos.acumular_evento(
            db, evento_origen="PAGO_CONFIRMADO", id_evento="pago:91",
            id_paciente=1, id_clinica=1, fecha=datetime.now(timezone.utc),
            datos_origen={"monto": "250.99", "moneda": "BOB"}, id_usuario_actor=1,
        )
        assert mov["puntos"] == 40
    with ndb() as db:
        repetido = puntos.acumular_evento(
            db, evento_origen="PAGO_CONFIRMADO", id_evento="pago:91",
            id_paciente=1, id_clinica=1, datos_origen={"monto": "250.99"},
            id_usuario_actor=1,
        )
        assert repetido["id_movimiento"] == mov["id_movimiento"]
        assert db.execute(select(MovimientoPuntos)).scalars().all().__len__() == 1
        cuenta = db.execute(select(CuentaPuntos)).scalar_one()
        assert (cuenta.saldo, cuenta.total_acumulado, cuenta.nivel) == (40, 40, "BRONCE")

    # Pago por debajo del bloque no crea movimiento.
    with ndb() as db:
        assert puntos.acumular_evento(
            db, evento_origen="PAGO_CONFIRMADO", id_evento="pago:92",
            id_paciente=1, id_clinica=1, datos_origen={"monto": "99.99"},
            id_usuario_actor=1,
        ) is None

    # Ajuste único por original; el canje no reduce total_acumulado.
    with ndb() as db:
        ajuste = puntos.ajustar_movimiento(
            db, id_movimiento=mov["id_movimiento"], id_clinica=1,
            motivo="Reverso", id_usuario_actor=1,
        )
        assert ajuste["puntos"] == -40
    with ndb() as db:
        again = puntos.ajustar_movimiento(
            db, id_movimiento=mov["id_movimiento"], id_clinica=1,
            motivo="Reverso", id_usuario_actor=1,
        )
        assert again["id_movimiento"] == ajuste["id_movimiento"]
        cuenta = db.execute(select(CuentaPuntos)).scalar_one()
        assert (cuenta.saldo, cuenta.total_acumulado) == (0, 0)


def test_adherencia_umbral_y_referido(env):
    _, _, ndb = env
    with ndb() as db:
        _regla(db, 1, "ADHERENCIA_MENSUAL", 100, HOY,
               condicion={"umbral": 80})
        _regla(db, 1, "REFERIDO", 75, HOY)

    with ndb() as db:
        assert puntos.acumular_evento(
            db, evento_origen="ADHERENCIA_MENSUAL", id_evento="x",
            id_paciente=1, id_clinica=1,
            datos_origen={"periodo": "2026-11", "valor_adherencia": 85},
            id_usuario_actor=1,
        )["puntos"] == 100
    with ndb() as db:
        # Mismo período no duplica aunque cambie el id_evento.
        repetido = puntos.acumular_evento(
            db, evento_origen="ADHERENCIA_MENSUAL", id_evento="y",
            id_paciente=1, id_clinica=1,
            datos_origen={"periodo": "2026-11", "valor_adherencia": 90},
            id_usuario_actor=1,
        )
        assert repetido is not None
        assert db.execute(select(MovimientoPuntos)).scalars().all().__len__() == 1
    with ndb() as db:
        assert puntos.acumular_evento(
            db, evento_origen="ADHERENCIA_MENSUAL", id_evento="z",
            id_paciente=1, id_clinica=1,
            datos_origen={"periodo": "2026-10", "valor_adherencia": 60},
            id_usuario_actor=1,
        ) is None

    with ndb() as db:
        with pytest.raises(Exception):
            puntos.acumular_referido(
                db, id_referido="r1", id_paciente=1, id_paciente_referente=1,
                id_clinica=1,
            )
        # Sin cita completada previa no acumula ni revierte nada.
        assert puntos.acumular_referido(
            db, id_referido="r2", id_paciente=1, id_paciente_referente=2,
            id_clinica=1,
        ) is None


def test_recompensas_catalogo_canje_idempotencia_qr_y_anulacion(env):
    c, login, ndb = env
    with ndb() as db:
        _regla(db, 1, "CITA_COMPLETADA", 500, HOY)
        puntos.acumular_evento(
            db, evento_origen="CITA_COMPLETADA", id_evento="cita:1",
            id_paciente=1, id_clinica=1, id_usuario_actor=1,
        )

    login(1)
    r = c.post(f"{BASE}/recompensas", json={
        "codigo": "DESC-LAB-20", "nombre": "Descuento laboratorio",
        "costo_puntos": 200, "tipo": "DESCUENTO", "valor": "20.00",
        "stock": 2, "vigencia_inicio": str(HOY),
        "vigencia_fin": str(HOY + timedelta(days=30)),
    })
    assert r.status_code == 201, r.text
    recompensa = r.json()
    rid = recompensa["id_recompensa"]

    assert c.post(f"{BASE}/recompensas", json={
        "codigo": "DESC-LAB-20", "nombre": "Otro", "costo_puntos": 10,
        "tipo": "X", "vigencia_inicio": str(HOY),
    }).json()["detail"]["codigo"] == "RECOMPENSA_CODIGO_DUPLICADO"

    login(2)
    r = c.get(f"{BASE}/recompensas")
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["puede_canjear"] is True and item["stock"] == 2

    r = c.post(f"{BASE}/canjear", json={"id_recompensa": rid},
               headers={"Idempotency-Key": "k-1"})
    assert r.status_code == 201, r.text
    cupon = r.json()

    r = c.post(f"{BASE}/canjear", json={"id_recompensa": rid},
               headers={"Idempotency-Key": "k-1"})
    assert r.status_code == 200 and r.json()["id_canje"] == cupon["id_canje"]

    r = c.post(f"{BASE}/canjear", json={"id_recompensa": rid},
               headers={"Idempotency-Key": "k-2"})
    assert r.status_code == 201
    assert r.json()["codigo_cupon"] != cupon["codigo_cupon"]

    r = c.post(f"{BASE}/canjear", json={"id_recompensa": rid},
               headers={"Idempotency-Key": "k-1"})
    assert r.status_code == 200

    # Stock 0 → 409 sin efectos.
    r = c.post(f"{BASE}/canjear", json={"id_recompensa": rid},
               headers={"Idempotency-Key": "k-3"})
    assert r.status_code == 409
    assert r.json()["detail"]["codigo"] == "RECOMPENSA_SIN_STOCK"

    with ndb() as db:
        cuenta = db.execute(select(CuentaPuntos)).scalar_one()
        assert cuenta.saldo == 500 - 400
        assert cuenta.total_acumulado == 500
        assert cuenta.nivel == "PLATA"

    # QR del titular con MIME y nosniff.
    r = c.get(f"{BASE}/mis-cupones/{cupon['id_canje']}/qr")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.content.startswith(b"\x89PNG")

    # Otro paciente no ve el cupón ni su QR.
    login(4)
    assert c.get(f"{BASE}/mis-cupones/{cupon['id_canje']}").status_code == 404
    assert c.get(f"{BASE}/mis-cupones/{cupon['id_canje']}/qr").status_code == 404

    # ADMIN de otra clínica tampoco.
    login(3)
    assert c.get(f"{BASE}/cupones/{cupon['id_canje']}").status_code == 404

    # Anulación: ajuste positivo, stock repuesto y única compensación.
    login(1)
    r = c.post(f"{BASE}/cupones/{cupon['id_canje']}/anular")
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "ANULADO"
    assert c.post(f"{BASE}/cupones/{cupon['id_canje']}/anular").status_code == 409
    with ndb() as db:
        rec = db.get(Recompensa, rid)
        cuenta = db.execute(select(CuentaPuntos)).scalar_one()
        assert rec.stock == 1
        assert cuenta.saldo == 300
        # El ajuste de cupón no modifica el total acumulado.
        assert cuenta.total_acumulado == 500


def test_saldo_insuficiente_y_baja_terminal(env):
    c, login, ndb = env
    login(1)
    rid = c.post(f"{BASE}/recompensas", json={
        "codigo": "CARO", "nombre": "Caro", "costo_puntos": 200,
        "tipo": "X", "stock": None, "vigencia_inicio": str(HOY),
    }).json()["id_recompensa"]

    login(2)
    r = c.post(f"{BASE}/canjear", json={"id_recompensa": rid},
               headers={"Idempotency-Key": "s-1"})
    assert r.status_code == 409
    assert r.json()["detail"]["codigo"] == "SALDO_INSUFICIENTE"

    login(1)
    assert c.post(f"{BASE}/recompensas/{rid}/baja").json()["estado"] == "BAJA"
    assert c.post(f"{BASE}/recompensas/{rid}/baja").json()["estado"] == "BAJA"
    assert c.patch(f"{BASE}/recompensas/{rid}", json={
        "version": 1, "nombre": "Editada",
    }).status_code == 409

    login(2)
    assert c.get(f"{BASE}/recompensas/{rid}").status_code == 404


def test_paciente_legacy_sin_clinica_404(env):
    c, login, ndb = env
    with ndb() as db:
        p = db.get(Paciente, 1)
        p.id_clinica = None
        db.commit()
    login(2)
    r = c.get(f"{BASE}/mi-cuenta")
    assert r.status_code == 404
    assert r.json()["detail"]["codigo"] == "PACIENTE_NO_ENCONTRADO"


def test_cuentas_movimientos_paginacion_y_cuerpo_cerrado(env):
    c, login, ndb = env
    with ndb() as db:
        _regla(db, 1, "CITA_COMPLETADA", 120, HOY)
        puntos.acumular_evento(
            db, evento_origen="CITA_COMPLETADA", id_evento="cita:9",
            id_paciente=1, id_clinica=1, id_usuario_actor=1,
        )

    login(1)
    r = c.get(f"{BASE}/cuentas", params={"nivel": "BRONCE", "page": 1, "page_size": 1})
    assert r.status_code == 200
    assert r.json()["total"] == 1 and r.json()["items"][0]["saldo"] == 120

    assert c.get(f"{BASE}/cuentas/1").json()["nivel"] == "BRONCE"
    assert c.get(f"{BASE}/cuentas/2").status_code == 404

    r = c.get(f"{BASE}/movimientos", params={"id_paciente": 1, "tipo": "ACUMULACION"})
    assert r.json()["total"] == 1

    # El cuerpo no admite ámbitos de clínica/paciente ni puntos del cliente.
    r = c.post(f"{BASE}/reglas-puntos", json={
        "evento": "REFERIDO", "puntos": 5, "condicion": {},
        "vigencia_inicio": str(HOY), "id_clinica": 2,
    })
    assert r.status_code == 422

    # Sin autenticación → 401.
    original = app.dependency_overrides.pop(get_current_user)
    try:
        assert c.get(f"{BASE}/mi-cuenta").status_code == 401
    finally:
        app.dependency_overrides[get_current_user] = original

    # Cuenta inexistente del paciente responde vacía sin persistirla.
    login(4)
    r = c.get(f"{BASE}/mi-cuenta")
    assert r.status_code == 200
    assert r.json()["saldo"] == 0 and r.json()["nivel"] == "BRONCE"
    assert r.json()["id_paciente"] == 2
    with ndb() as db:
        assert db.execute(
            select(CuentaPuntos).where(CuentaPuntos.id_paciente == 2)
        ).scalars().all() == []


def test_recompensa_stock_ilimitado_y_vigencia(env):
    c, login, ndb = env
    login(1)
    rid = c.post(f"{BASE}/recompensas", json={
        "codigo": "ILIM", "nombre": "Ilimitada", "costo_puntos": 10,
        "tipo": "BENEFICIO", "stock": None, "vigencia_inicio": str(HOY),
    }).json()["id_recompensa"]

    r = c.patch(f"{BASE}/recompensas/{rid}", json={"version": 1, "stock": 0})
    assert r.status_code == 200 and r.json()["stock"] == 0
    r = c.patch(f"{BASE}/recompensas/{rid}", json={"version": 2, "stock": None})
    assert r.status_code == 200 and r.json()["stock"] is None
    r = c.patch(f"{BASE}/recompensas/{rid}", json={
        "version": 3, "vigencia_fin": str(HOY - timedelta(days=1)),
    })
    assert r.status_code == 422

    # Recompensa vencida desaparece del catálogo del paciente.
    r = c.patch(f"{BASE}/recompensas/{rid}", json={
        "version": 3, "vigencia_fin": str(HOY),
    })
    assert r.status_code == 200, r.text
    login(2)
    assert c.get(f"{BASE}/recompensas/{rid}").status_code == 200
    login(1)
    c.patch(f"{BASE}/recompensas/{rid}", json={
        "version": 4, "estado": "INACTIVA",
    })
    login(2)
    assert c.get(f"{BASE}/recompensas/{rid}").status_code == 404
