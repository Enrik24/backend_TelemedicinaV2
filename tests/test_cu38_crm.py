"""CU38 consentimiento, plantillas, campañas, entregas, segmentos y 360 (SQLite)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.modules.auth.dependencies import get_current_user
from app.modules.analytics.crm_common.auth import CrmContext, normalizar_rol
from app.modules.analytics.loyalty_campaigns.models import (
    Campania,
    ConsentimientoEvento,
    Envio,
    EnvioIntento,
)
from app.modules.analytics.loyalty_campaigns import worker as worker_cu38
from app.modules.analytics.patient_segmentation.models import (
    Segmento,
    SegmentoPaciente,
    SegmentoRecalculo,
)
from app.modules.analytics.patient_segmentation import service as segmentacion
from app.modules.appointments.models import Cita, Especialidad, Medico, MedicoEspecialidad
from app.modules.auth.models import Clinica, Permiso, Rol, RolPermiso, Usuario
from app.modules.communications.notificaciones.adapters import DeliveryResult
from app.modules.analytics.loyalty_points.models import CuentaPuntos, MovimientoPuntos
from app.modules.medical_records.models import Paciente
from app.modules.payments.models import Pago

BASE = "/api/v1/crm"
HOY = datetime.now(timezone.utc).date()


class AdaptadorFalso:
    def __init__(self, resultado: DeliveryResult | None = None, error: Exception | None = None):
        self.resultado = resultado or DeliveryResult(
            exito=True, codigo="ACEPTADO", mensaje_id="fake-1"
        )
        self.error = error
        self.llamadas: list[tuple] = []

    def enviar(self, *args, **kwargs) -> DeliveryResult:
        self.llamadas.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return self.resultado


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
            Rol(id_rol=2, id_clinica=1, nombre="Recepción", estado="ACTIVO"),
            Rol(id_rol=3, id_clinica=1, nombre="Paciente", estado="ACTIVO"),
            Rol(id_rol=4, id_clinica=2, nombre="Administración", estado="ACTIVO"),
            Rol(id_rol=5, id_clinica=2, nombre="Paciente", estado="ACTIVO"),
            Rol(id_rol=6, id_clinica=1, nombre="Médico", estado="ACTIVO"),
        ])
        permisos = {
            1: "crm:read",
            2: "crm:write",
            3: "campaigns:manage",
        }
        for id_permiso, nombre in permisos.items():
            db.add(Permiso(id_permiso=id_permiso, nombre=nombre, descripcion=nombre,
                           modulo="crm", accion="manage", estado="ACTIVO"))
        db.add_all([
            RolPermiso(id_rol=1, id_permiso=1), RolPermiso(id_rol=1, id_permiso=2),
            RolPermiso(id_rol=1, id_permiso=3),
            RolPermiso(id_rol=2, id_permiso=1), RolPermiso(id_rol=2, id_permiso=2),
            RolPermiso(id_rol=2, id_permiso=3),
            RolPermiso(id_rol=3, id_permiso=1),
            RolPermiso(id_rol=4, id_permiso=1), RolPermiso(id_rol=4, id_permiso=2),
            RolPermiso(id_rol=5, id_permiso=1),
        ])
        db.add_all([
            Usuario(id_usuario=1, id_clinica=1, id_rol=1, nombres="Admin", apellidos="Uno",
                    correo="a1@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=2, id_clinica=1, id_rol=2, nombres="Recep", apellidos="Uno",
                    correo="r1@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=3, id_clinica=1, id_rol=3, nombres="Paciente", apellidos="Uno",
                    correo="p1@x.com", password_hash="h", estado="ACTIVO",
                    telefono="777111222"),
            Usuario(id_usuario=4, id_clinica=2, id_rol=4, nombres="Admin", apellidos="Dos",
                    correo="a2@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=5, id_clinica=2, id_rol=5, nombres="Paciente", apellidos="Dos",
                    correo="p2@x.com", password_hash="h", estado="ACTIVO"),
            Usuario(id_usuario=6, id_clinica=1, id_rol=6, nombres="Medico", apellidos="Uno",
                    correo="m1@x.com", password_hash="h", estado="ACTIVO"),
        ])
        db.add_all([
            Paciente(id_paciente=1, id_clinica=1, id_usuario=3, nombres="Paciente",
                     apellidos="Uno", ci="1", fecha_nacimiento=date(1990, 1, 1),
                     genero="M", telefono="777111222", correo="p1@x.com", estado="ACTIVO"),
            Paciente(id_paciente=2, id_clinica=2, id_usuario=5, nombres="Paciente",
                     apellidos="Dos", ci="2", fecha_nacimiento=date(1990, 1, 1),
                     genero="F", telefono="701", correo="p2@x.com", estado="ACTIVO"),
            Paciente(id_paciente=3, id_clinica=1, nombres="Solo", apellidos="Clinica",
                     ci="3", fecha_nacimiento=date(1985, 5, 5), genero="F",
                     telefono="777333444", correo="p3@x.com", estado="ACTIVO"),
        ])
        db.add_all([
            Especialidad(id_especialidad=1, nombre="Cardiología", estado="activo"),
            Medico(id_medico=1, id_usuario=6, id_clinica=1, matricula_profesional="M-1",
                   estado="activo"),
            MedicoEspecialidad(id_medico=1, id_especialidad=1),
        ])
        db.commit()

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    actores: dict[str, int] = {}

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

    yield cliente, login, nuevo_db, SessionLocal
    cliente.close()
    app.dependency_overrides.clear()
    engine.dispose()


def _ctx(db: Session, id_clinica: int, id_usuario: int) -> CrmContext:
    usuario = db.get(Usuario, id_usuario)
    rol = db.get(Rol, usuario.id_rol)
    return CrmContext(
        user=usuario,
        id_usuario=id_usuario,
        id_clinica=id_clinica,
        id_rol=usuario.id_rol,
        rol=normalizar_rol(rol.nombre),
        paciente_id=None,
    )


def _consentimiento(cliente, login, id_paciente: int, canal: str, otorgado: bool = True,
                    key: str = "cu38-consent-0001", evidencia: str = "casilla marcada",
                    origen: str = "FORM_WEB"):
    login(1)
    return cliente.put(
        f"{BASE}/consentimientos/{id_paciente}/{canal}",
        headers={"Idempotency-Key": key},
        json={
            "otorgado": otorgado,
            "origen": origen,
            "version_texto": "texto-v1.2",
            "evidencia": evidencia,
        },
    )


def _plantilla(cliente, login, nombre: str = "Promo puntos") -> dict:
    login(1)
    respuesta = cliente.post(
        f"{BASE}/plantillas",
        json={
            "nombre": nombre,
            "asunto": "Hola {{nombre}}",
            "cuerpo": "Tienes {{saldo}} puntos, nivel {{nivel}}. Entra: {{enlace_institucional}}",
        },
    )
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()


def _segmento_estatico(cliente, login, nombre: str, miembros: list[int]) -> dict:
    login(1)
    respuesta = cliente.post(
        f"{BASE}/segmentos", json={"nombre": nombre, "tipo": "ESTATICO"}
    )
    assert respuesta.status_code == 201, respuesta.text
    segmento = respuesta.json()
    for id_paciente in miembros:
        alta = cliente.post(
            f"{BASE}/segmentos/{segmento['id_segmento']}/miembros",
            json={"id_paciente": id_paciente},
        )
        assert alta.status_code == 201, alta.text
    return segmento


def _campania(cliente, login, nombre: str, id_segmento: int, id_plantilla: int,
              canales: list[str]) -> dict:
    login(1)
    respuesta = cliente.post(
        f"{BASE}/campanias",
        json={
            "nombre": nombre,
            "id_segmento": id_segmento,
            "id_plantilla": id_plantilla,
            "canales": canales,
        },
    )
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()


def _programada(cliente, login, campania: dict) -> dict:
    login(1)
    futuro = datetime.now(timezone.utc) + timedelta(days=7)
    respuesta = cliente.post(
        f"{BASE}/campanias/{campania['id_campania']}/programar",
        json={"version": campania["version"], "fecha_inicio": futuro.isoformat()},
    )
    assert respuesta.status_code == 200, respuesta.text
    return respuesta.json()


def _detalle_envio(nuevo_db, id_envio: int) -> dict:
    with nuevo_db() as db:
        envio = db.get(Envio, id_envio)
        assert envio is not None
        intentos = db.execute(
            select(EnvioIntento)
            .where(EnvioIntento.id_envio == id_envio)
            .order_by(EnvioIntento.numero.asc())
        ).scalars().all()
        return {
            "estado": envio.estado,
            "intentos": int(envio.intentos),
            "resultado": envio.resultado,
            "modo_entrega": envio.modo_entrega,
            "mensaje_id": envio.mensaje_id,
            "reintentable": bool(envio.ultimo_reintentable),
            "ultimo_error": envio.ultimo_error,
            "proveedor": envio.proveedor,
            "intentos_detalle": [
                (int(i.numero), i.codigo_resultado, i.finalizado_en is not None)
                for i in intentos
            ],
        }


# --------------------------------------------------------------------------- #
# Consentimiento comercial
# --------------------------------------------------------------------------- #
def test_consentimiento_put_get_idempotencia_y_aislamiento(env):
    cliente, login, nuevo_db, _ = env
    login(1)

    respuesta = _consentimiento(cliente, login, 1, "EMAIL")
    assert respuesta.status_code == 200, respuesta.text
    cuerpo = respuesta.json()
    assert cuerpo["otorgado"] is True
    assert cuerpo["canal"] == "EMAIL"
    assert cuerpo["otorgado_en"]
    assert cuerpo["revocado_en"] is None
    assert cuerpo["origen"] == "FORM_WEB"
    assert cuerpo["version_texto"] == "texto-v1.2"

    detalle = cliente.get(f"{BASE}/consentimientos/1").json()
    assert len(detalle["proyecciones"]) == 1
    assert len(detalle["eventos"]) == 1
    assert detalle["eventos"][0]["accion"] == "OTORGADO"

    replay = _consentimiento(cliente, login, 1, "EMAIL")
    assert replay.status_code == 200
    with nuevo_db() as db:
        eventos = db.execute(select(ConsentimientoEvento)).scalars().all()
        assert len(eventos) == 1

    reutilizada = _consentimiento(
        cliente, login, 1, "EMAIL", evidencia="otra evidencia",
        key="cu38-consent-0001",
    )
    assert reutilizada.status_code == 409
    assert reutilizada.json()["detail"]["codigo"] == "IDEMPOTENCY_KEY_REUTILIZADA"

    vacia = cliente.put(
        f"{BASE}/consentimientos/1/EMAIL",
        headers={"Idempotency-Key": "cu38-consent-0002"},
        json={"otorgado": True, "origen": "FORM_WEB", "version_texto": "v1",
              "evidencia": " "},
    )
    assert vacia.status_code == 422
    assert vacia.json()["detail"]["codigo"] == "CONSENTIMIENTO_EVIDENCIA_REQUERIDA"

    vacia_schema = cliente.put(
        f"{BASE}/consentimientos/1/EMAIL",
        headers={"Idempotency-Key": "cu38-consent-0003"},
        json={"otorgado": True, "origen": "FORM_WEB", "version_texto": "v1",
              "evidencia": ""},
    )
    assert vacia_schema.status_code == 422

    login(4)
    cruzada = cliente.put(
        f"{BASE}/consentimientos/1/EMAIL",
        headers={"Idempotency-Key": "cu38-consent-otra-clinica"},
        json={"otorgado": True, "origen": "FORM_WEB", "version_texto": "v1",
              "evidencia": "ok"},
    )
    assert cruzada.status_code == 404
    assert cruzada.json()["detail"]["codigo"] == "PACIENTE_NO_ENCONTRADO"

    login(1)
    revocacion = _consentimiento(
        cliente, login, 1, "EMAIL", otorgado=False, key="cu38-consent-0005",
        origen="CALL_CENTER",
    )
    assert revocacion.status_code == 200
    cuerpo = revocacion.json()
    assert cuerpo["otorgado"] is False
    assert cuerpo["revocado_en"] is not None
    detalle = cliente.get(f"{BASE}/consentimientos/1").json()
    assert [e["accion"] for e in detalle["eventos"]] == ["OTORGADO", "REVOCADO"]

    filtro = cliente.get(f"{BASE}/consentimientos?canal=SMS&otorgado=true")
    assert filtro.status_code == 200
    assert filtro.json()["items"] == []


def test_consentimiento_requiere_permiso_gestion(env):
    cliente, login, nuevo_db, _ = env
    login(3)
    respuesta = cliente.put(
        f"{BASE}/consentimientos/1/EMAIL",
        headers={"Idempotency-Key": "cu38-paciente-0001"},
        json={"otorgado": True, "origen": "FORM_WEB", "version_texto": "v1",
              "evidencia": "ok"},
    )
    assert respuesta.status_code == 403
    login(2)
    respuesta = _consentimiento(cliente, login, 1, "SMS", key="cu38-recep-0001")
    assert respuesta.status_code == 200
    assert respuesta.json()["canal"] == "SMS"


# --------------------------------------------------------------------------- #
# Plantillas
# --------------------------------------------------------------------------- #
def test_plantillas_variables_whitelist_contenido_y_version(env):
    cliente, login, nuevo_db, _ = env
    plantilla = _plantilla(cliente, login)
    assert plantilla["variables"] == ["nombre", "saldo", "nivel", "enlace_institucional"]
    assert plantilla["version"] == 1
    assert plantilla["estado"] == "ACTIVA"

    login(1)
    duplicada = cliente.post(
        f"{BASE}/plantillas",
        json={"nombre": "Promo puntos", "asunto": "x", "cuerpo": "y"},
    )
    assert duplicada.status_code == 409
    assert duplicada.json()["detail"]["codigo"] == "PLANTILLA_NOMBRE_DUPLICADO"

    variable_prohibida = cliente.post(
        f"{BASE}/plantillas",
        json={"nombre": "Otra", "asunto": "Hola {{descuento}}", "cuerpo": "x"},
    )
    assert variable_prohibida.status_code == 422
    assert variable_prohibida.json()["detail"]["codigo"] == "PLANTILLA_CONTENIDO_SENSIBLE"

    contenido_clinico = cliente.post(
        f"{BASE}/plantillas",
        json={"nombre": "Otra", "asunto": "Su diagnóstico", "cuerpo": "x"},
    )
    assert contenido_clinico.status_code == 422
    assert contenido_clinico.json()["detail"]["codigo"] == "PLANTILLA_CONTENIDO_SENSIBLE"

    detalle = cliente.get(f"{BASE}/plantillas/{plantilla['id_plantilla']}").json()
    assert detalle["vista_previa"]["sintetico"] is True
    assert detalle["vista_previa"]["asunto"] == "Hola Paciente Demostrativo"
    assert "{{" not in detalle["vista_previa"]["cuerpo"]

    patch_ok = cliente.patch(
        f"{BASE}/plantillas/{plantilla['id_plantilla']}",
        json={"version": plantilla["version"], "asunto": "Cambiado"},
    )
    assert patch_ok.status_code == 200
    assert patch_ok.json()["version"] == plantilla["version"] + 1

    patch_viejo = cliente.patch(
        f"{BASE}/plantillas/{plantilla['id_plantilla']}",
        json={"version": plantilla["version"], "asunto": "Cambiado de nuevo"},
    )
    assert patch_viejo.status_code == 409
    assert patch_viejo.json()["detail"]["codigo"] == "PLANTILLA_DESACTUALIZADA"

    patch_estado = cliente.patch(
        f"{BASE}/plantillas/{plantilla['id_plantilla']}",
        json={"version": plantilla["version"] + 1, "estado": "INACTIVA"},
    )
    assert patch_estado.status_code == 200
    assert patch_estado.json()["version"] == plantilla["version"] + 2
    assert patch_estado.json()["estado"] == "INACTIVA"

    login(4)
    with nuevo_db() as db:
        db.add(RolPermiso(id_rol=4, id_permiso=3))
        db.commit()
    ajena = cliente.get(f"{BASE}/plantillas/{plantilla['id_plantilla']}")
    assert ajena.status_code == 404
    assert ajena.json()["detail"]["codigo"] == "PLANTILLA_NO_ENCONTRADA"


# --------------------------------------------------------------------------- #
# Campañas
# --------------------------------------------------------------------------- #
def test_campanias_flujo_borrador_programar_enviar_cancelar(env):
    cliente, login, nuevo_db, _ = env
    plantilla = _plantilla(cliente, login)
    segmento = _segmento_estatico(cliente, login, "Estático básico", [1, 3])
    campania = _campania(cliente, login, "Reactivación EMAIL", segmento["id_segmento"],
                         plantilla["id_plantilla"], ["EMAIL"])
    assert campania["estado"] == "BORRADOR"
    assert campania["version"] == 1

    login(1)
    patch = cliente.patch(
        f"{BASE}/campanias/{campania['id_campania']}",
        json={"version": campania["version"], "canales": ["EMAIL", "SMS"]},
    )
    assert patch.status_code == 200
    campania = patch.json()
    assert campania["canales"] == ["EMAIL", "SMS"]
    assert campania["version"] == 2

    pasado = cliente.post(
        f"{BASE}/campanias/{campania['id_campania']}/programar",
        json={
            "version": campania["version"],
            "fecha_inicio": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
        },
    )
    assert pasado.status_code == 422
    assert pasado.json()["detail"]["codigo"] == "FECHA_INVALIDA"

    programada = _programada(cliente, login, campania)
    assert programada["estado"] == "PROGRAMADA"

    patch_tarde = cliente.patch(
        f"{BASE}/campanias/{campania['id_campania']}",
        json={"version": programada["version"], "canales": ["EMAIL"]},
    )
    assert patch_tarde.status_code == 409
    assert patch_tarde.json()["detail"]["codigo"] == "CAMPANIA_NO_EDITABLE"

    # Sin consentimiento: 200 COMPLETADA con destinatarios 0 y omisiones 2x2.
    envio = cliente.post(f"{BASE}/campanias/{campania['id_campania']}/enviar")
    assert envio.status_code == 200
    cuerpo = envio.json()
    assert cuerpo["estado"] == "COMPLETADA"
    assert cuerpo["destinatarios"] == 0
    assert cuerpo["omitidos_sin_consentimiento"] == 4

    with nuevo_db() as db:
        estado = db.get(Campania, campania["id_campania"]).estado
        assert estado == "COMPLETADA"

    # Reinicio con una campaña nueva y consentimiento activo.
    campania2 = _campania(cliente, login, "Reactivación EMAIL 2",
                          segmento["id_segmento"], plantilla["id_plantilla"], ["EMAIL"])
    assert _consentimiento(cliente, login, 1, "EMAIL",
                           key="cu38-consent-env-1").status_code == 200
    resultado = cliente.post(f"{BASE}/campanias/{campania2['id_campania']}/enviar")
    assert resultado.status_code == 200
    cuerpo = resultado.json()
    assert cuerpo == {
        "estado": "EN_ENVIO",
        "destinatarios": 1,
        "creados": 1,
        "existentes": 0,
        "omitidos_sin_consentimiento": 1,
    }

    repetido = cliente.post(f"{BASE}/campanias/{campania2['id_campania']}/enviar")
    assert repetido.status_code == 200
    assert repetido.json()["estado"] == "EN_ENVIO"
    assert repetido.json()["existentes"] == 1
    assert repetido.json()["creados"] == 0

    with nuevo_db() as db:
        envios = db.execute(select(Envio)).scalars().all()
        assert len(envios) == 1
        envio = envios[0]
        assert envio.estado == "PENDIENTE"
        assert envio.idempotency_key == (
            f"cu38:{campania2['id_campania']}:1:EMAIL"
        )
        assert envio.resolucion_snapshot["segmento_version"] == segmento["version"]
        assert envio.resolucion_snapshot["plantilla_version"] == plantilla["version"]
        assert "consentimiento_version" in envio.resolucion_snapshot

    # El paciente sin usuario (3) tiene consentimiento pero sin preferencia ni
    # contacto resuelto vía usuario: sólo se cuenta la omisión por consentimiento.
    cancelada = cliente.post(
        f"{BASE}/campanias/{campania2['id_campania']}/cancelar"
    )
    assert cancelada.status_code == 200
    assert cancelada.json()["estado"] == "CANCELADA"
    with nuevo_db() as db:
        envio = db.execute(select(Envio)).scalars().first()
        assert envio.estado == "OMITIDO"
        assert envio.motivo_omision == "CAMPANIA_CANCELADA"

    de_nuevo = cliente.post(f"{BASE}/campanias/{campania2['id_campania']}/cancelar")
    assert de_nuevo.status_code == 200
    assert de_nuevo.json()["estado"] == "CANCELADA"

    tras_cancelar = cliente.post(
        f"{BASE}/campanias/{campania2['id_campania']}/enviar"
    )
    assert tras_cancelar.status_code == 409
    assert tras_cancelar.json()["detail"]["codigo"] == "CAMPANIA_NO_EDITABLE"


def test_campanias_segmento_dinamico_se_recalcula_al_enviar(env):
    cliente, login, nuevo_db, _ = env
    login(1)
    plantilla = _plantilla(cliente, login)
    dinamico = cliente.post(
        f"{BASE}/segmentos",
        json={
            "nombre": "Inactivos 30d",
            "tipo": "DINAMICO",
            "reglas": {"condiciones": [
                {"campo": "recencia_dias", "operador": "lte", "valor": 30}
            ]},
        },
    )
    assert dinamico.status_code == 201
    id_segmento = dinamico.json()["id_segmento"]

    with nuevo_db() as db:
        db.add_all([
            Cita(id_clinica=1, id_paciente=1, id_medico=1, id_especialidad=1,
                 fecha_cita=HOY - timedelta(days=10), modalidad="VIRTUAL",
                 estado="CONFIRMADA",
                 fecha_hora_inicio=datetime.combine(HOY - timedelta(days=10), time(9, 0))),
            Cita(id_clinica=1, id_paciente=3, id_medico=1, id_especialidad=1,
                 fecha_cita=HOY - timedelta(days=45), modalidad="PRESENCIAL",
                 estado="CONFIRMADA",
                 fecha_hora_inicio=datetime.combine(HOY - timedelta(days=45), time(9, 0))),
        ])
        db.commit()

    campania = _campania(cliente, login, "Dinámica", id_segmento,
                         plantilla["id_plantilla"], ["EMAIL"])
    vacia = cliente.post(f"{BASE}/campanias/{campania['id_campania']}/enviar")
    assert vacia.status_code == 200
    # Recalcula al enviar: p1 recencia 10d entra, p3 45d no entra.
    with nuevo_db() as db:
        miembros = db.execute(
            select(SegmentoPaciente).where(SegmentoPaciente.id_segmento == id_segmento)
        ).scalars().all()
        assert {int(m.id_paciente) for m in miembros} == {1}

    regla_vacia = cliente.post(
        f"{BASE}/segmentos",
        json={"nombre": "Vacía", "tipo": "DINAMICO", "reglas": {"condiciones": []}},
    )
    assert regla_vacia.status_code == 422
    assert regla_vacia.json()["detail"]["codigo"] == "SEGMENTO_REGLA_INVALIDA"

    estatica_con_reglas = cliente.post(
        f"{BASE}/segmentos",
        json={"nombre": "Estática con reglas", "tipo": "ESTATICO",
              "reglas": {"condiciones": [
                  {"campo": "recencia_dias", "operador": "lte", "valor": 30}
              ]}},
    )
    assert estatica_con_reglas.status_code == 422

    miembro_dinamico = cliente.post(
        f"{BASE}/segmentos/{id_segmento}/miembros", json={"id_paciente": 1}
    )
    assert miembro_dinamico.status_code == 409
    assert miembro_dinamico.json()["detail"]["codigo"] == "SEGMENTO_NO_ESTATICO"


def test_segmentos_dinamicos_recalculo_generacional_y_obsoleto(env, monkeypatch):
    cliente, login, nuevo_db, _ = env
    login(1)
    creado = cliente.post(
        f"{BASE}/segmentos",
        json={
            "nombre": "Recientes",
            "tipo": "DINAMICO",
            "reglas": {"condiciones": [
                {"campo": "recencia_dias", "operador": "lte", "valor": 30}
            ]},
        },
    )
    assert creado.status_code == 201
    segmento = creado.json()
    id_segmento = segmento["id_segmento"]

    with nuevo_db() as db:
        db.add(Cita(id_clinica=1, id_paciente=1, id_medico=1, id_especialidad=1,
                    fecha_cita=HOY - timedelta(days=10), modalidad="VIRTUAL",
                    estado="CONFIRMADA",
                    fecha_hora_inicio=datetime.combine(HOY - timedelta(days=10), time(9, 0))))
        db.commit()

    recalculo = cliente.post(f"{BASE}/segmentos/{id_segmento}/recalcular")
    assert recalculo.status_code == 200
    cuerpo = recalculo.json()
    assert cuerpo["estado"] == "COMPLETADO"
    assert cuerpo["generacion"] == segmento["version"] + 1
    assert cuerpo["total"] == 1
    assert cuerpo["fecha_referencia"] == HOY.isoformat()

    miembros = cliente.get(f"{BASE}/segmentos/{id_segmento}/miembros").json()
    assert miembros["total"] == 1
    assert miembros["items"][0]["origen"] == "DINAMICO"

    patch = cliente.patch(
        f"{BASE}/segmentos/{id_segmento}",
        json={"version": cuerpo["generacion"], "reglas": {"condiciones": [
            {"campo": "recencia_dias", "operador": "gte", "valor": 400}
        ]}},
    )
    assert patch.status_code == 200
    miembros_tras_patch = cliente.get(
        f"{BASE}/segmentos/{id_segmento}/miembros"
    ).json()
    assert miembros_tras_patch["total"] == 0

    recalculo2 = cliente.post(f"{BASE}/segmentos/{id_segmento}/recalcular")
    assert recalculo2.status_code == 200
    assert recalculo2.json()["total"] == 0
    assert recalculo2.json()["estado"] == "COMPLETADO"

    historial = cliente.get(f"{BASE}/segmentos/{id_segmento}/recalculos").json()
    assert historial["total"] == 2

    # Carrera: la versión cambia durante la evaluación → OBSOLETO, sin membresía.
    original_metricas = segmentacion.metricas_por_paciente

    def metricas_con_carrera(db, id_clinica, fecha):
        with nuevo_db() as otra:
            fila = otra.get(Segmento, id_segmento)
            fila.version = int(fila.version) + 1
            otra.commit()
        return original_metricas(db, id_clinica, fecha)

    monkeypatch.setattr(segmentacion, "metricas_por_paciente", metricas_con_carrera)
    obsoleto = cliente.post(f"{BASE}/segmentos/{id_segmento}/recalcular")
    monkeypatch.undo()
    monkeypatch.setattr(segmentacion, "metricas_por_paciente", original_metricas)
    assert obsoleto.status_code == 200
    assert obsoleto.json()["estado"] == "OBSOLETO"

    con_datos = cliente.post(f"{BASE}/segmentos/{id_segmento}/recalcular")
    assert con_datos.status_code == 200
    assert con_datos.json()["estado"] == "COMPLETADO"
    assert con_datos.json()["total"] == 0  # reglas gte 400 no incluyen a p1

    # Estatico: duplicado y baja
    estatico = _segmento_estatico(cliente, login, "Estático X", [1])
    duplicado = cliente.post(
        f"{BASE}/segmentos/{estatico['id_segmento']}/miembros",
        json={"id_paciente": 1},
    )
    assert duplicado.status_code == 409
    assert duplicado.json()["detail"]["codigo"] == "MIEMBRO_DUPLICADO"
    baja = cliente.delete(
        f"{BASE}/segmentos/{estatico['id_segmento']}/miembros/1"
    )
    assert baja.status_code == 204
    baja_de_nuevo = cliente.delete(
        f"{BASE}/segmentos/{estatico['id_segmento']}/miembros/1"
    )
    assert baja_de_nuevo.status_code == 404
    assert baja_de_nuevo.json()["detail"]["codigo"] == "MIEMBRO_NO_ENCONTRADO"


# --------------------------------------------------------------------------- #
# Worker del outbox
# --------------------------------------------------------------------------- #
def _adaptadores(adaptador: AdaptadorFalso, canal: str = "EMAIL") -> dict:
    base = {
        "PWA": AdaptadorFalso(),
        "FLUTTER": AdaptadorFalso(),
        "EMAIL": AdaptadorFalso(),
        "SMS": AdaptadorFalso(),
    }
    base[canal] = adaptador
    return base


def test_worker_email_simulada_fallas_y_reintento(env, monkeypatch):
    cliente, login, nuevo_db, SessionLocal = env
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    monkeypatch.setattr(settings, "SMS_PROVIDER", "console")
    login(1)
    plantilla = _plantilla(cliente, login)
    segmento = _segmento_estatico(cliente, login, "Email worker", [1])
    assert _consentimiento(cliente, login, 1, "EMAIL",
                           key="cu38-worker-cons-1").status_code == 200

    def nueva_campania(nombre: str) -> dict:
        campania = _campania(cliente, login, nombre, segmento["id_segmento"],
                             plantilla["id_plantilla"], ["EMAIL"])
        envio = cliente.post(f"{BASE}/campanias/{campania['id_campania']}/enviar")
        assert envio.status_code == 200
        assert envio.json()["creados"] == 1
        return campania

    # 1) éxito en modo simulado
    campania1 = nueva_campania("Worker éxito")
    fake = AdaptadorFalso()
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake)
    )
    assert resumen["enviados"] == 1
    assert resumen["simulados"] == 1
    with nuevo_db() as db:
        envio = db.execute(select(Envio)).scalars().first()
        assert envio.estado == "ENVIADO"
        assert envio.modo_entrega == "SIMULADA"
        assert envio.mensaje_id == "fake-1"
        assert envio.proveedor == "CONSOLE"
        campania = db.get(Campania, campania1["id_campania"])
        assert campania.estado == "COMPLETADA"
    detalle = _detalle_envio(nuevo_db, int(envio.id_envio))
    assert detalle["intentos"] == 1
    assert detalle["intentos_detalle"] == [(1, "ACEPTADO", True)]
    api = cliente.get(f"{BASE}/envios/{envio.id_envio}")
    assert api.status_code == 200
    assert len(api.json()["intentos_detalle"]) == 1

    # 2) falla transitoria → reintentar manual → éxito con intentos 2
    campania2 = nueva_campania("Worker timeout")
    fake_timeout = AdaptadorFalso(
        resultado=DeliveryResult(exito=False, codigo="TIMEOUT", reintentable=True,
                                 detalle="proveedor lento")
    )
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake_timeout)
    )
    assert resumen["fallidos"] == 1
    with nuevo_db() as db:
        envio2 = db.execute(select(Envio).order_by(Envio.id_envio.desc())).scalars().first()
        id_envio2 = int(envio2.id_envio)
    detalle = _detalle_envio(nuevo_db, id_envio2)
    assert detalle["estado"] == "FALLIDO"
    assert detalle["reintentable"] is True
    assert detalle["resultado"] == "TIMEOUT"

    reintento = cliente.post(
        f"{BASE}/campanias/{campania2['id_campania']}/reintentar"
    )
    assert reintento.status_code == 200
    assert reintento.json()["total"] == 1

    fake_ok = AdaptadorFalso(resultado=DeliveryResult(
        exito=True, codigo="ACEPTADO", mensaje_id="fake-2"))
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake_ok)
    )
    assert resumen["enviados"] == 1
    detalle = _detalle_envio(nuevo_db, id_envio2)
    assert detalle["estado"] == "ENVIADO"
    assert detalle["intentos"] == 2
    assert len(detalle["intentos_detalle"]) == 2
    with nuevo_db() as db:
        campania = db.get(Campania, campania2["id_campania"])
        assert campania.estado == "COMPLETADA"

    # 3) falla no reintentable → 409 al reintentar
    campania3 = nueva_campania("Worker token invalido")
    fake_token = AdaptadorFalso(resultado=DeliveryResult(
        exito=False, codigo="TOKEN_INVALIDO", reintentable=False,
        detalle="suscripción inválida"))
    worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake_token)
    )
    rechazo = cliente.post(
        f"{BASE}/campanias/{campania3['id_campania']}/reintentar"
    )
    assert rechazo.status_code == 409
    assert rechazo.json()["detail"]["codigo"] == "ENTREGA_NO_REINTENTABLE"


def test_worker_crash_confirmacion_pendiente_y_reconciliacion(env, monkeypatch):
    cliente, login, nuevo_db, SessionLocal = env
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    login(1)
    plantilla = _plantilla(cliente, login)
    segmento = _segmento_estatico(cliente, login, "Crash worker", [1])
    assert _consentimiento(cliente, login, 1, "EMAIL",
                           key="cu38-crash-cons-1").status_code == 200
    campania = _campania(cliente, login, "Crash campaña", segmento["id_segmento"],
                         plantilla["id_plantilla"], ["EMAIL"])
    respuesta = cliente.post(f"{BASE}/campanias/{campania['id_campania']}/enviar")
    assert respuesta.json()["creados"] == 1

    # Caída del proceso durante la entrega: intento abierto, sin confirmación.
    fake = AdaptadorFalso(error=RuntimeError("boom"))
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake)
    )
    assert resumen["enviados"] == 0
    with nuevo_db() as db:
        envio = db.execute(select(Envio)).scalars().first()
        id_envio = int(envio.id_envio)
        assert envio.estado == "EN_PROCESO"
        assert int(envio.intentos) == 1
        intento = db.execute(
            select(EnvioIntento).where(EnvioIntento.id_envio == id_envio)
        ).scalars().first()
        assert intento.finalizado_en is None
        intento.iniciado_en = datetime.now(timezone.utc) - timedelta(minutes=15)
        db.commit()

    # El worker no reprocessa EN_PROCESO: el barrendero interno del ciclo
    # siguiente la mueve a CONFIRMACION_PENDIENTE.
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(AdaptadorFalso())
    )
    assert resumen["enviados"] == 0
    assert resumen["confirmacion_pendiente"] == 1

    with nuevo_db() as db:
        envio = db.get(Envio, id_envio)
        assert envio.estado == "CONFIRMACION_PENDIENTE"
        # El barrendero ya no encuentra más entregas atascadas.
        assert worker_cu38.recuperar_en_proceso(db, minutos=10) == 0

    sin_evidencia = cliente.post(
        f"{BASE}/envios/{id_envio}/reconciliar",
        json={"resultado": "ACEPTADO"},
    )
    assert sin_evidencia.status_code == 422

    reconciliacion = cliente.post(
        f"{BASE}/envios/{id_envio}/reconciliar",
        json={"resultado": "ACEPTADO", "mensaje_id": "m-123",
              "evidencia": "captura del panel del proveedor"},
    )
    assert reconciliacion.status_code == 200
    cuerpo = reconciliacion.json()
    assert cuerpo["estado"] == "ENVIADO"
    assert cuerpo["mensaje_id"] == "m-123"
    assert cuerpo["fecha_envio"]
    with nuevo_db() as db:
        campania_fila = db.get(Campania, campania["id_campania"])
        assert campania_fila.estado == "COMPLETADA"

    de_nuevo = cliente.post(
        f"{BASE}/envios/{id_envio}/reconciliar",
        json={"resultado": "ACEPTADO", "evidencia": "x"},
    )
    assert de_nuevo.status_code == 409
    assert de_nuevo.json()["detail"]["codigo"] == "ENTREGA_NO_RECONCILIABLE"

    # Ruta RECHAZADO: la campaña finaliza COMPLETADA_CON_ERRORES.
    assert _consentimiento(cliente, login, 1, "EMAIL",
                           key="cu38-crash-cons-2").status_code == 200
    campania2 = _campania(cliente, login, "Rechazada", segmento["id_segmento"],
                          plantilla["id_plantilla"], ["EMAIL"])
    respuesta = cliente.post(f"{BASE}/campanias/{campania2['id_campania']}/enviar")
    assert respuesta.json()["creados"] == 1
    fake2 = AdaptadorFalso(error=RuntimeError("boom"))
    worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake2)
    )
    with nuevo_db() as db:
        envio2 = db.execute(select(Envio).order_by(Envio.id_envio.desc())).scalars().first()
        id_envio2 = int(envio2.id_envio)
        intento2 = db.execute(
            select(EnvioIntento).where(EnvioIntento.id_envio == id_envio2)
        ).scalars().first()
        intento2.iniciado_en = datetime.now(timezone.utc) - timedelta(minutes=15)
        db.commit()
        worker_cu38.recuperar_en_proceso(db, minutos=10)

    rechazo = cliente.post(
        f"{BASE}/envios/{id_envio2}/reconciliar",
        json={"resultado": "RECHAZADO", "evidencia": "error 400 del proveedor"},
    )
    assert rechazo.status_code == 200
    assert rechazo.json()["estado"] == "FALLIDO"
    assert rechazo.json()["reintentable"] is False
    with nuevo_db() as db:
        campania_fila = db.get(Campania, campania2["id_campania"])
        assert campania_fila.estado == "COMPLETADA_CON_ERRORES"


def test_worker_cancela_envios_de_campania_cancelada(env, monkeypatch):
    cliente, login, nuevo_db, SessionLocal = env
    monkeypatch.setattr(settings, "EMAIL_ENABLED", False)
    login(1)
    plantilla = _plantilla(cliente, login)
    segmento = _segmento_estatico(cliente, login, "Cancelación worker", [1])
    assert _consentimiento(cliente, login, 1, "EMAIL",
                           key="cu38-cancel-cons-1").status_code == 200
    campania = _campania(cliente, login, "Cancelar antes de enviar",
                         segmento["id_segmento"], plantilla["id_plantilla"], ["EMAIL"])
    respuesta = cliente.post(f"{BASE}/campanias/{campania['id_campania']}/enviar")
    assert respuesta.json()["creados"] == 1
    cancelacion = cliente.post(
        f"{BASE}/campanias/{campania['id_campania']}/cancelar"
    )
    assert cancelacion.status_code == 200

    # La cancelación ya dejó OMITIDO lo pendiente (servicio).
    with nuevo_db() as db:
        envio = db.execute(select(Envio)).scalars().first()
        assert envio.estado == "OMITIDO"
        assert envio.motivo_omision == "CAMPANIA_CANCELADA"

    fake = AdaptadorFalso()
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake)
    )
    assert resumen["procesados"] == 0
    assert fake.llamadas == []

    # Carrera ventana: un envío reclamado antes de la cancelación vuelve a
    # estar PENDIENTE en memoria del worker; el guardia lo omite sin enviar.
    with nuevo_db() as db:
        fila = db.execute(select(Envio)).scalars().first()
        fila.estado = "PENDIENTE"
        fila.motivo_omision = None
        db.commit()
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake)
    )
    assert resumen["omitidos"] == 1
    assert fake.llamadas == []
    with nuevo_db() as db:
        envio = db.execute(select(Envio)).scalars().first()
        assert envio.estado == "OMITIDO"
        assert envio.motivo_omision == "CAMPANIA_CANCELADA"


def test_worker_sms_consentimiento_preferencia_y_destino(env, monkeypatch):
    cliente, login, nuevo_db, SessionLocal = env
    monkeypatch.setattr(settings, "SMS_PROVIDER", "console")
    login(1)
    plantilla = _plantilla(cliente, login)
    segmento = _segmento_estatico(cliente, login, "SMS worker", [1, 3])
    assert _consentimiento(cliente, login, 1, "SMS",
                           key="cu38-sms-cons-1").status_code == 200
    assert _consentimiento(cliente, login, 3, "SMS",
                           key="cu38-sms-cons-3").status_code == 200
    # p1 prefiere SMS; p3 no tiene usuario y su preferencia no existe.
    with nuevo_db() as db:
        usuario = db.get(Usuario, 3)
        usuario.notificaciones_sms = True
        db.commit()

    campania = _campania(cliente, login, "SMS campaña", segmento["id_segmento"],
                         plantilla["id_plantilla"], ["SMS"])
    respuesta = cliente.post(f"{BASE}/campanias/{campania['id_campania']}/enviar")
    assert respuesta.status_code == 200
    assert respuesta.json()["creados"] == 1
    # p3 tiene consentimiento pero sin usuario: sin preferencia y sin envío,
    # no se cuenta como omisión de consentimiento.
    assert respuesta.json()["omitidos_sin_consentimiento"] == 0

    fake = AdaptadorFalso(resultado=DeliveryResult(
        exito=True, codigo="ACEPTADO", mensaje_id="sms-1"))
    resumen = worker_cu38.procesar_ciclo(
        session_factory=SessionLocal, adaptadores=_adaptadores(fake, "SMS")
    )
    assert resumen["enviados"] == 1
    with nuevo_db() as db:
        envio = db.execute(select(Envio)).scalars().first()
        assert envio.estado == "ENVIADO"
        assert envio.modo_entrega == "SIMULADA"
        assert envio.proveedor == "CONSOLE"
    telefono_enviado = fake.llamadas[0][0][0]
    assert telefono_enviado == "777111222"


# --------------------------------------------------------------------------- #
# Paciente 360 y dashboard
# --------------------------------------------------------------------------- #
def test_paciente_360_metricas_y_aislamiento(env):
    cliente, login, nuevo_db, _ = env
    login(1)
    with nuevo_db() as db:
        reciente = HOY - timedelta(days=10)
        db.add_all([
            Cita(id_clinica=1, id_paciente=1, id_medico=1, id_especialidad=1,
                 fecha_cita=reciente, modalidad="VIRTUAL", estado="CONFIRMADA",
                 fecha_hora_inicio=datetime.combine(reciente, time(9, 0))),
            Cita(id_clinica=1, id_paciente=1, id_medico=1, id_especialidad=1,
                 fecha_cita=HOY - timedelta(days=200), modalidad="PRESENCIAL",
                 estado="CONFIRMADA",
                 fecha_hora_inicio=datetime.combine(
                     HOY - timedelta(days=200), time(9, 0))),
        ])
        db.commit()
        cita_reciente = db.execute(
            select(Cita).order_by(Cita.id_cita.asc())
        ).scalars().first()
        db.add(Pago(id_usuario=3, id_cita=int(cita_reciente.id_cita), id_clinica=1,
                    monto=Decimal("50.00"), moneda="BOB", estado="PAGADO",
                    metodo_pago="QR"))
        db.commit()

    respuesta = cliente.get(f"{BASE}/pacientes/1")
    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["citas_6m"] == 1
    assert cuerpo["citas_12m"] == 2
    assert cuerpo["monto_pagado"] == "50.00"
    assert cuerpo["modalidad_preferida"] == "VIRTUAL"
    assert cuerpo["ids_especialidades"] == [1]
    assert cuerpo["ultima_cita"]["estado"] == "CONFIRMADA"
    assert cuerpo["adherencia"]["disponible"] is False
    assert cuerpo["adherencia"]["causa"] == "SIN_DATOS"

    filtro = cliente.get(f"{BASE}/pacientes?recencia_max=5")
    assert filtro.status_code == 200
    assert filtro.json()["items"] == []

    filtro_especialidad = cliente.get(f"{BASE}/pacientes?id_especialidad=1")
    assert filtro_especialidad.json()["total"] == 1

    login(4)
    ajena = cliente.get(f"{BASE}/pacientes/1")
    assert ajena.status_code == 404
    assert ajena.json()["detail"]["codigo"] == "PACIENTE_NO_ENCONTRADO"

    login(3)
    prohibido_ = cliente.get(f"{BASE}/pacientes")
    assert prohibido_.status_code == 403


def test_dashboard_kpis_con_consentimiento_base(env):
    cliente, login, nuevo_db, _ = env
    login(1)
    with nuevo_db() as db:
        cuenta = CuentaPuntos(id_clinica=1, id_paciente=1, saldo=70,
                              total_acumulado=120, nivel="PLATA", estado="ACTIVA")
        db.add(cuenta)
        db.flush()
        ahora = datetime.now(timezone.utc)
        db.add_all([
            MovimientoPuntos(id_clinica=1, id_cuenta=int(cuenta.id_cuenta),
                             tipo="ACUMULACION", puntos=120, motivo="pago cita",
                             idempotency_key="dash-acc-1", fecha=ahora),
            MovimientoPuntos(id_clinica=1, id_cuenta=int(cuenta.id_cuenta),
                             tipo="CANJE", puntos=-50, motivo="canje recompensa",
                             idempotency_key="dash-can-1", fecha=ahora),
        ])
        db.commit()

    respuesta = cliente.get(f"{BASE}/dashboard?meses=6")
    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["periodo"]["meses"] == 6
    assert cuerpo["puntos_emitidos"] == 120
    assert cuerpo["puntos_canjeados"] == 50
    assert cuerpo["redencion"]["disponible"] is True
    assert cuerpo["redencion"]["valor"] == 41.7
    assert cuerpo["retencion"]["disponible"] is False
    assert cuerpo["retencion"]["causa"] == "SIN_BASE_DE_CALCULO"
    assert cuerpo["conversion"]["disponible"] is False
    assert cuerpo["conversion"]["causa"] == "SIN_BASE_DE_CALCULO"

    doce = cliente.get(f"{BASE}/dashboard?meses=12")
    assert doce.status_code == 200
    assert doce.json()["periodo"]["meses"] == 12
