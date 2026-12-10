"""CU38 — consentimiento comercial, plantillas, campañas, entregas y reintento.

Reglas del diseño (openspec design.md §5–§8):
- Outbox persistente con una sola entrega lógica por campaña/paciente/canal;
  el envío materializa filas ``PENDIENTE`` y el worker (opcional) las procesa.
- El intento se registra antes de llamar al proveedor y el resultado se
  confirma en otra transacción: una caída tras aceptación externa deja
  ``CONFIRMACION_PENDIENTE`` y sólo se reconcilia manualmente con evidencia.
- Consola (EMAIL_ENABLED=false o SMS_PROVIDER=console) produce
  ``modo_entrega=SIMULADA`` y nunca se presenta como entrega real.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import registrar_auditoria
from app.core.config import settings
from app.modules.analytics.crm_common.errors import (
    conflicto,
    invalido,
    no_encontrado,
)
from app.modules.analytics.crm_common.schemas import (
    ahora_utc,
    como_utc,
    iso,
    pagina,
)
from app.modules.analytics.loyalty_campaigns.models import (
    Campania,
    Consentimiento,
    ConsentimientoEvento,
    Envio,
    EnvioIntento,
    Plantilla,
)
from app.modules.analytics.patient_segmentation.models import (
    Segmento,
    SegmentoPaciente,
)
from app.modules.analytics.patient_segmentation import service as segmentacion
from app.modules.auth.models import Clinica, Usuario
from app.modules.communications.notificaciones.models import DispositivoAutorizado
from app.modules.medical_records.models import Paciente

from .schemas import (
    CampaniaCreate,
    CampaniaProgramar,
    CampaniaUpdate,
    ConsentimientoPut,
    PlantillaCreate,
    PlantillaUpdate,
    ReconciliarEnvio,
)

VARIABLES_PERMITIDAS = ("nombre", "clinica", "saldo", "nivel", "enlace_institucional")
PATRON_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
PATRON_LLAVE_SUELTA = re.compile(r"\{\{(?!\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\})")
TERMINOS_SENSIBLES = (
    "diagnostico",
    "especialidad",
    "tratamiento",
    "adherencia",
    "receta",
    "sintoma",
    "medicamento",
    "enfermedad",
)
CANALES = ("PUSH", "EMAIL", "SMS")
ESTADOS_TERMINALES_CAMPANIA = ("COMPLETADA", "COMPLETADA_CON_ERRORES", "CANCELADA")
PATRON_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _normalizar_texto(valor: str) -> str:
    return "".join(
        c
        for c in unicodedata.normalize("NFD", valor.strip().lower())
        if not unicodedata.combining(c)
    )


def _hash_request(contenido: dict[str, Any]) -> str:
    serializado = repr(sorted(contenido.items(), key=lambda kv: kv[0]))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _paciente_clinica(db: Session, ctx, id_paciente: int) -> Paciente:
    paciente = db.execute(
        select(Paciente).where(
            Paciente.id_paciente == id_paciente,
            Paciente.id_clinica == ctx.id_clinica,
        )
    ).scalar_one_or_none()
    if paciente is None:
        no_encontrado(
            "PACIENTE_NO_ENCONTRADO",
            "No existe el paciente en la clínica de la sesión",
        )
    return paciente


# --------------------------------------------------------------------------- #
# Consentimiento comercial (proyección + eventos inmutables)
# --------------------------------------------------------------------------- #
def _serializar_consentimiento(consentimiento: Consentimiento) -> dict[str, Any]:
    return {
        "id_paciente": int(consentimiento.id_paciente),
        "canal": consentimiento.canal,
        "otorgado": bool(consentimiento.otorgado),
        "otorgado_en": iso(consentimiento.otorgado_en),
        "revocado_en": iso(consentimiento.revocado_en),
        "origen": consentimiento.origen,
        "version_texto": consentimiento.version_texto,
        "evidencia": consentimiento.evidencia,
    }


def _serializar_evento(evento: ConsentimientoEvento) -> dict[str, Any]:
    return {
        "id_evento": int(evento.id_evento),
        "id_paciente": int(evento.id_paciente),
        "canal": evento.canal,
        "accion": evento.accion,
        "otorgado": bool(evento.otorgado),
        "origen": evento.origen,
        "version_texto": evento.version_texto,
        "evidencia": evento.evidencia,
        "fecha": iso(evento.fecha),
    }


def listar_consentimientos(
    db: Session,
    ctx,
    *,
    id_paciente: Optional[int],
    canal: Optional[str],
    otorgado: Optional[bool],
    page: int,
    page_size: int,
) -> dict:
    consulta = select(Consentimiento).where(
        Consentimiento.id_clinica == ctx.id_clinica
    )
    if id_paciente is not None:
        consulta = consulta.where(Consentimiento.id_paciente == id_paciente)
    if canal:
        consulta = consulta.where(Consentimiento.canal == canal)
    if otorgado is not None:
        consulta = consulta.where(Consentimiento.otorgado == otorgado)
    consulta = consulta.order_by(Consentimiento.id_consentimiento.asc())
    total = int(
        db.execute(select(func.count()).select_from(consulta.subquery())).scalar() or 0
    )
    filas = (
        db.execute(consulta.limit(page_size).offset((page - 1) * page_size))
        .scalars()
        .all()
    )
    return pagina(
        [_serializar_consentimiento(c) for c in filas], total, page, page_size
    )


def obtener_consentimientos(db: Session, ctx, id_paciente: int) -> dict:
    _paciente_clinica(db, ctx, id_paciente)
    proyecciones = (
        db.execute(
            select(Consentimiento)
            .where(
                Consentimiento.id_clinica == ctx.id_clinica,
                Consentimiento.id_paciente == id_paciente,
            )
            .order_by(Consentimiento.canal.asc())
        )
        .scalars()
        .all()
    )
    eventos = (
        db.execute(
            select(ConsentimientoEvento)
            .where(
                ConsentimientoEvento.id_clinica == ctx.id_clinica,
                ConsentimientoEvento.id_paciente == id_paciente,
            )
            .order_by(
                ConsentimientoEvento.fecha.asc(), ConsentimientoEvento.id_evento.asc()
            )
        )
        .scalars()
        .all()
    )
    return {
        "id_paciente": id_paciente,
        "proyecciones": [_serializar_consentimiento(c) for c in proyecciones],
        "eventos": [_serializar_evento(e) for e in eventos],
    }


def registrar_consentimiento(
    db: Session,
    ctx,
    id_paciente: int,
    canal: str,
    datos: ConsentimientoPut,
    idempotency_key: str,
) -> dict:
    canal = (canal or "").strip().upper()
    if canal not in CANALES:
        invalido(f"Canal inválido: {canal!r}; use PUSH, EMAIL o SMS")
    _paciente_clinica(db, ctx, id_paciente)
    if not datos.evidencia or not datos.evidencia.strip():
        invalido(
            "La evidencia del consentimiento es obligatoria",
            "CONSENTIMIENTO_EVIDENCIA_REQUERIDA",
        )
    if not datos.origen.strip() or not datos.version_texto.strip():
        invalido("El origen y la versión del texto son obligatorios")

    contenido = {
        "id_paciente": id_paciente,
        "canal": canal,
        "otorgado": bool(datos.otorgado),
        "origen": datos.origen.strip(),
        "version_texto": datos.version_texto.strip(),
        "evidencia": datos.evidencia.strip(),
    }
    request_hash = _hash_request(contenido)

    previo = db.execute(
        select(ConsentimientoEvento).where(
            ConsentimientoEvento.id_clinica == ctx.id_clinica,
            ConsentimientoEvento.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if previo is not None:
        if previo.request_hash != request_hash:
            conflicto(
                "IDEMPOTENCY_KEY_REUTILIZADA",
                "La clave de idempotencia ya se usó con contenido distinto",
            )
        actual = db.execute(
            select(Consentimiento).where(
                Consentimiento.id_clinica == ctx.id_clinica,
                Consentimiento.id_paciente == id_paciente,
                Consentimiento.canal == canal,
            )
        ).scalar_one_or_none()
        if actual is not None:
            return _serializar_consentimiento(actual)
        return _serializar_evento(previo)

    accion = "OTORGADO" if datos.otorgado else "REVOCADO"
    evento = ConsentimientoEvento(
        id_clinica=ctx.id_clinica,
        id_paciente=id_paciente,
        canal=canal,
        accion=accion,
        otorgado=bool(datos.otorgado),
        origen=contenido["origen"],
        version_texto=contenido["version_texto"],
        evidencia=contenido["evidencia"],
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        actor=ctx.id_usuario,
    )
    db.add(evento)
    db.flush()

    proyeccion = db.execute(
        select(Consentimiento).where(
            Consentimiento.id_clinica == ctx.id_clinica,
            Consentimiento.id_paciente == id_paciente,
            Consentimiento.canal == canal,
        )
    ).scalar_one_or_none()
    ahora = ahora_utc()
    if proyeccion is None:
        proyeccion = Consentimiento(
            id_clinica=ctx.id_clinica,
            id_paciente=id_paciente,
            canal=canal,
            otorgado=bool(datos.otorgado),
            otorgado_en=ahora if datos.otorgado else None,
            revocado_en=None if datos.otorgado else ahora,
            origen=contenido["origen"],
            version_texto=contenido["version_texto"],
            evidencia=contenido["evidencia"],
            actor=ctx.id_usuario,
        )
        db.add(proyeccion)
    else:
        proyeccion.otorgado = bool(datos.otorgado)
        proyeccion.origen = contenido["origen"]
        proyeccion.version_texto = contenido["version_texto"]
        proyeccion.evidencia = contenido["evidencia"]
        proyeccion.actor = ctx.id_usuario
        if datos.otorgado:
            proyeccion.otorgado_en = ahora
            proyeccion.revocado_en = None
        else:
            proyeccion.revocado_en = ahora
    db.flush()

    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_consentimiento",
        registro_id=id_paciente,
        accion=f"CONSENTIMIENTO_{accion}",
        descripcion=f"{canal} para paciente {id_paciente} ({contenido['origen']})",
        datos_nuevos=contenido,
    )
    db.commit()
    db.refresh(proyeccion)
    return _serializar_consentimiento(proyeccion)


def consentimiento_activo(
    db: Session, ctx, id_paciente: int, canal: str
) -> Optional[Consentimiento]:
    return db.execute(
        select(Consentimiento).where(
            Consentimiento.id_clinica == ctx.id_clinica,
            Consentimiento.id_paciente == id_paciente,
            Consentimiento.canal == canal,
            Consentimiento.otorgado.is_(True),
            Consentimiento.revocado_en.is_(None),
        )
    ).scalar_one_or_none()


# --------------------------------------------------------------------------- #
# Plantillas con lista blanca de variables
# --------------------------------------------------------------------------- #
def validar_contenido_plantilla(asunto: str, cuerpo: str) -> list[str]:
    texto = f"{asunto}\n{cuerpo}"
    variables = PATRON_VARIABLE.findall(texto)
    if PATRON_LLAVE_SUELTA.search(texto):
        invalido(
            "Las variables deben usar el formato {{variable}}",
            "PLANTILLA_CONTENIDO_SENSIBLE",
        )
    for variable in variables:
        if variable not in VARIABLES_PERMITIDAS:
            invalido(
                f"Variable no permitida: {variable!r}; use "
                f"{', '.join(VARIABLES_PERMITIDAS)}",
                "PLANTILLA_CONTENIDO_SENSIBLE",
            )
    plano = PATRON_VARIABLE.sub(" ", texto)
    normalizado = _normalizar_texto(plano)
    for termino in TERMINOS_SENSIBLES:
        if re.search(rf"\b{termino}\b", normalizado):
            invalido(
                "El contenido no puede referir datos clínicos "
                f"(término rechazado: {termino!r})",
                "PLANTILLA_CONTENIDO_SENSIBLE",
            )
    ordenadas: list[str] = []
    for variable in variables:
        if variable not in ordenadas:
            ordenadas.append(variable)
    return ordenadas


def _vista_previa(plantilla: Plantilla, nombre_clinica: str) -> dict[str, Any]:
    """Datos sintéticos identificados como tales; nunca datos reales."""
    sinteticos = {
        "nombre": "Paciente Demostrativo",
        "clinica": nombre_clinica,
        "saldo": "120",
        "nivel": "PLATA",
        "enlace_institucional": "https://portal.salud.gob.bo/citas",
    }

    def render(texto: str) -> str:
        return PATRON_VARIABLE.sub(
            lambda m: str(sinteticos.get(m.group(1), "")), texto
        )

    return {
        "sintetico": True,
        "asunto": render(plantilla.asunto),
        "cuerpo": render(plantilla.cuerpo),
    }


def serializar_plantilla(plantilla: Plantilla) -> dict[str, Any]:
    return {
        "id_plantilla": int(plantilla.id_plantilla),
        "nombre": plantilla.nombre,
        "asunto": plantilla.asunto,
        "cuerpo": plantilla.cuerpo,
        "variables": list(plantilla.variables or []),
        "version": int(plantilla.version),
        "estado": plantilla.estado,
    }


def listar_plantillas(
    db: Session,
    ctx,
    *,
    q: Optional[str],
    estado: Optional[str],
    page: int,
    page_size: int,
) -> dict:
    consulta = select(Plantilla).where(Plantilla.id_clinica == ctx.id_clinica)
    if estado:
        consulta = consulta.where(Plantilla.estado == estado)
    if q and q.strip():
        consulta = consulta.where(Plantilla.nombre.ilike(f"%{q.strip()}%"))
    consulta = consulta.order_by(Plantilla.id_plantilla.asc())
    total = int(
        db.execute(select(func.count()).select_from(consulta.subquery())).scalar() or 0
    )
    filas = (
        db.execute(consulta.limit(page_size).offset((page - 1) * page_size))
        .scalars()
        .all()
    )
    return pagina([serializar_plantilla(p) for p in filas], total, page, page_size)


def _plantilla_clinica(db: Session, ctx, id_plantilla: int) -> Plantilla:
    plantilla = db.execute(
        select(Plantilla).where(
            Plantilla.id_plantilla == id_plantilla,
            Plantilla.id_clinica == ctx.id_clinica,
        )
    ).scalar_one_or_none()
    if plantilla is None:
        no_encontrado(
            "PLANTILLA_NO_ENCONTRADA",
            "No existe la plantilla en la clínica de la sesión",
        )
    return plantilla


def obtener_plantilla(db: Session, ctx, id_plantilla: int) -> dict:
    plantilla = _plantilla_clinica(db, ctx, id_plantilla)
    salida = serializar_plantilla(plantilla)
    nombre_clinica = db.execute(
        select(Clinica.nombre).where(Clinica.id_clinica == ctx.id_clinica)
    ).scalar_one_or_none()
    salida["vista_previa"] = _vista_previa(plantilla, nombre_clinica or "Clínica")
    return salida


def crear_plantilla(db: Session, ctx, datos: PlantillaCreate) -> dict:
    variables = validar_contenido_plantilla(datos.asunto, datos.cuerpo)
    nombre = datos.nombre.strip()
    if not nombre:
        invalido("El nombre de la plantilla es obligatorio")
    duplicado = db.execute(
        select(Plantilla.id_plantilla).where(
            Plantilla.id_clinica == ctx.id_clinica, Plantilla.nombre == nombre
        )
    ).scalar_one_or_none()
    if duplicado is not None:
        conflicto(
            "PLANTILLA_NOMBRE_DUPLICADO",
            "Ya existe una plantilla con ese nombre en la clínica",
        )
    plantilla = Plantilla(
        id_clinica=ctx.id_clinica,
        nombre=nombre,
        asunto=datos.asunto,
        cuerpo=datos.cuerpo,
        variables=variables,
        estado="ACTIVA",
        version=1,
    )
    db.add(plantilla)
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_plantilla",
        registro_id=int(plantilla.id_plantilla),
        accion="CREAR_PLANTILLA",
        descripcion=f"Plantilla {nombre!r} con variables {variables}",
        datos_nuevos={"variables": variables},
    )
    db.commit()
    db.refresh(plantilla)
    return serializar_plantilla(plantilla)


def actualizar_plantilla(
    db: Session, ctx, id_plantilla: int, datos: PlantillaUpdate
) -> dict:
    plantilla = _plantilla_clinica(db, ctx, id_plantilla)
    if int(datos.version) != int(plantilla.version):
        conflicto(
            "PLANTILLA_DESACTUALIZADA",
            "La versión de la plantilla no coincide; recargue y reintente",
        )
    cambios: dict[str, Any] = {}
    asunto = datos.asunto if datos.asunto is not None else plantilla.asunto
    cuerpo = datos.cuerpo if datos.cuerpo is not None else plantilla.cuerpo
    variables = validar_contenido_plantilla(asunto, cuerpo)
    if datos.nombre is not None:
        nombre = datos.nombre.strip()
        if not nombre:
            invalido("El nombre de la plantilla es obligatorio")
        if nombre != plantilla.nombre:
            duplicado = db.execute(
                select(Plantilla.id_plantilla).where(
                    Plantilla.id_clinica == ctx.id_clinica,
                    Plantilla.nombre == nombre,
                    Plantilla.id_plantilla != id_plantilla,
                )
            ).scalar_one_or_none()
            if duplicado is not None:
                conflicto(
                    "PLANTILLA_NOMBRE_DUPLICADO",
                    "Ya existe una plantilla con ese nombre en la clínica",
                )
            plantilla.nombre = nombre
            cambios["nombre"] = nombre
    if datos.asunto is not None and datos.asunto != plantilla.asunto:
        plantilla.asunto = datos.asunto
        cambios["asunto"] = datos.asunto
    if datos.cuerpo is not None and datos.cuerpo != plantilla.cuerpo:
        plantilla.cuerpo = datos.cuerpo
        cambios["cuerpo"] = datos.cuerpo
    if datos.estado is not None and datos.estado != plantilla.estado:
        plantilla.estado = datos.estado
        cambios["estado"] = datos.estado
    if list(plantilla.variables or []) != variables:
        plantilla.variables = variables
        cambios["variables"] = variables
    if cambios:
        plantilla.version = int(plantilla.version) + 1
        registrar_auditoria(
            db,
            id_usuario=ctx.id_usuario,
            id_clinica=ctx.id_clinica,
            tabla_afectada="crm_plantilla",
            registro_id=id_plantilla,
            accion="ACTUALIZAR_PLANTILLA",
            descripcion=f"Plantilla {plantilla.nombre!r} versión {plantilla.version}",
            datos_nuevos=cambios,
        )
        db.commit()
    db.refresh(plantilla)
    return serializar_plantilla(plantilla)


# --------------------------------------------------------------------------- #
# Campañas
# --------------------------------------------------------------------------- #
def _validar_canales(canales: list[str]) -> list[str]:
    normalizados = [c.strip().upper() for c in canales]
    if not normalizados or len(set(normalizados)) != len(normalizados):
        invalido("Los canales deben ser únicos y no vacíos")
    for canal in normalizados:
        if canal not in CANALES:
            invalido(f"Canal inválido: {canal!r}; use PUSH, EMAIL o SMS")
    return normalizados


def serializar_campania(campania: Campania) -> dict[str, Any]:
    return {
        "id_campania": int(campania.id_campania),
        "nombre": campania.nombre,
        "id_segmento": int(campania.id_segmento),
        "id_plantilla": int(campania.id_plantilla),
        "canales": list(campania.canales or []),
        "fecha_inicio": iso(campania.fecha_inicio),
        "fecha_fin": iso(campania.fecha_fin),
        "estado": campania.estado,
        "version": int(campania.version),
    }


def listar_campanias(
    db: Session,
    ctx,
    *,
    estado: Optional[str],
    id_segmento: Optional[int],
    page: int,
    page_size: int,
) -> dict:
    consulta = select(Campania).where(Campania.id_clinica == ctx.id_clinica)
    if estado:
        consulta = consulta.where(Campania.estado == estado)
    if id_segmento is not None:
        consulta = consulta.where(Campania.id_segmento == id_segmento)
    consulta = consulta.order_by(Campania.id_campania.asc())
    total = int(
        db.execute(select(func.count()).select_from(consulta.subquery())).scalar() or 0
    )
    filas = (
        db.execute(consulta.limit(page_size).offset((page - 1) * page_size))
        .scalars()
        .all()
    )
    return pagina([serializar_campania(c) for c in filas], total, page, page_size)


def _campania_clinica(db: Session, ctx, id_campania: int) -> Campania:
    campania = db.execute(
        select(Campania).where(
            Campania.id_campania == id_campania,
            Campania.id_clinica == ctx.id_clinica,
        )
    ).scalar_one_or_none()
    if campania is None:
        no_encontrado(
            "CAMPANIA_NO_ENCONTRADA",
            "No existe la campaña en la clínica de la sesión",
        )
    return campania


def obtener_campania(db: Session, ctx, id_campania: int) -> dict:
    return serializar_campania(_campania_clinica(db, ctx, id_campania))


def _segmento_clinica(db: Session, ctx, id_segmento: int) -> Segmento:
    segmento = db.execute(
        select(Segmento).where(
            Segmento.id_segmento == id_segmento,
            Segmento.id_clinica == ctx.id_clinica,
        )
    ).scalar_one_or_none()
    if segmento is None:
        no_encontrado(
            "SEGMENTO_NO_ENCONTRADO",
            "No existe el segmento en la clínica de la sesión",
        )
    return segmento


def _plantilla_activa_de_clinica(db: Session, ctx, id_plantilla: int) -> Plantilla:
    plantilla = _plantilla_clinica(db, ctx, id_plantilla)
    if plantilla.estado != "ACTIVA":
        invalido("La plantilla de la campaña no está activa")
    return plantilla


def crear_campania(db: Session, ctx, datos: CampaniaCreate) -> dict:
    canales = _validar_canales(datos.canales)
    nombre = datos.nombre.strip()
    if not nombre:
        invalido("El nombre de la campaña es obligatorio")
    segmento = _segmento_clinica(db, ctx, datos.id_segmento)
    if segmento.estado != "ACTIVO":
        invalido("El segmento de la campaña no está activo")
    _plantilla_activa_de_clinica(db, ctx, datos.id_plantilla)
    duplicado = db.execute(
        select(Campania.id_campania).where(
            Campania.id_clinica == ctx.id_clinica, Campania.nombre == nombre
        )
    ).scalar_one_or_none()
    if duplicado is not None:
        conflicto(
            "CAMPANIA_NOMBRE_DUPLICADO",
            "Ya existe una campaña con ese nombre en la clínica",
        )
    campania = Campania(
        id_clinica=ctx.id_clinica,
        nombre=nombre,
        id_segmento=datos.id_segmento,
        id_plantilla=datos.id_plantilla,
        canales=canales,
        estado="BORRADOR",
        version=1,
    )
    db.add(campania)
    db.flush()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_campania",
        registro_id=int(campania.id_campania),
        accion="CREAR_CAMPANIA",
        descripcion=f"Campaña {nombre!r} canales {canales}",
        datos_nuevos={"canales": canales},
    )
    db.commit()
    db.refresh(campania)
    return serializar_campania(campania)


def actualizar_campania(
    db: Session, ctx, id_campania: int, datos: CampaniaUpdate
) -> dict:
    campania = _campania_clinica(db, ctx, id_campania)
    if campania.estado != "BORRADOR":
        conflicto(
            "CAMPANIA_NO_EDITABLE",
            "Sólo una campaña BORRADOR admite cambios",
        )
    if int(datos.version) != int(campania.version):
        conflicto(
            "CAMPANIA_DESACTUALIZADA",
            "La versión de la campaña no coincide; recargue y reintente",
        )
    cambios: dict[str, Any] = {}
    if datos.nombre is not None:
        nombre = datos.nombre.strip()
        if not nombre:
            invalido("El nombre de la campaña es obligatorio")
        if nombre != campania.nombre:
            duplicado = db.execute(
                select(Campania.id_campania).where(
                    Campania.id_clinica == ctx.id_clinica,
                    Campania.nombre == nombre,
                    Campania.id_campania != id_campania,
                )
            ).scalar_one_or_none()
            if duplicado is not None:
                conflicto(
                    "CAMPANIA_NOMBRE_DUPLICADO",
                    "Ya existe una campaña con ese nombre en la clínica",
                )
            campania.nombre = nombre
            cambios["nombre"] = nombre
    if datos.id_segmento is not None and int(datos.id_segmento) != int(campania.id_segmento):
        segmento = _segmento_clinica(db, ctx, datos.id_segmento)
        if segmento.estado != "ACTIVO":
            invalido("El segmento de la campaña no está activo")
        campania.id_segmento = datos.id_segmento
        cambios["id_segmento"] = datos.id_segmento
    if datos.id_plantilla is not None and int(datos.id_plantilla) != int(campania.id_plantilla):
        _plantilla_activa_de_clinica(db, ctx, datos.id_plantilla)
        campania.id_plantilla = datos.id_plantilla
        cambios["id_plantilla"] = datos.id_plantilla
    if datos.canales is not None:
        canales = _validar_canales(datos.canales)
        if canales != list(campania.canales or []):
            campania.canales = canales
            cambios["canales"] = canales
    if cambios:
        campania.version = int(campania.version) + 1
        registrar_auditoria(
            db,
            id_usuario=ctx.id_usuario,
            id_clinica=ctx.id_clinica,
            tabla_afectada="crm_campania",
            registro_id=id_campania,
            accion="ACTUALIZAR_CAMPANIA",
            descripcion=f"Campaña {campania.nombre!r} versión {campania.version}",
            datos_nuevos=cambios,
        )
        db.commit()
    db.refresh(campania)
    return serializar_campania(campania)


def programar_campania(
    db: Session, ctx, id_campania: int, datos: CampaniaProgramar
) -> dict:
    campania = _campania_clinica(db, ctx, id_campania)
    if campania.estado != "BORRADOR":
        conflicto(
            "CAMPANIA_NO_EDITABLE",
            "Sólo una campaña BORRADOR puede programarse",
        )
    if int(datos.version) != int(campania.version):
        conflicto(
            "CAMPANIA_DESACTUALIZADA",
            "La versión de la campaña no coincide; recargue y reintente",
        )
    inicio = como_utc(datos.fecha_inicio)
    if inicio is None or inicio <= ahora_utc():
        invalido("La fecha de inicio debe ser futura", "FECHA_INVALIDA")
    fin = como_utc(datos.fecha_fin) if datos.fecha_fin is not None else None
    if fin is not None and fin <= inicio:
        invalido(
            "La fecha de fin debe ser posterior a la de inicio", "FECHA_INVALIDA"
        )
    campania.fecha_inicio = inicio
    campania.fecha_fin = fin
    campania.estado = "PROGRAMADA"
    campania.version = int(campania.version) + 1
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_campania",
        registro_id=id_campania,
        accion="PROGRAMAR_CAMPANIA",
        descripcion=f"Campaña {campania.nombre!r} programada para {inicio.isoformat()}",
        datos_nuevos={"fecha_inicio": inicio.isoformat()},
    )
    db.commit()
    db.refresh(campania)
    return serializar_campania(campania)


def _preferencia_activa(usuario: Optional[Usuario], canal: str) -> bool:
    if usuario is None:
        return False
    if canal == "PUSH":
        return bool(usuario.notificaciones_push)
    if canal == "EMAIL":
        return bool(usuario.notificaciones_email)
    return bool(usuario.notificaciones_sms)


def proveedor_canal(canal: str, canal_dispositivo: Optional[str] = None) -> str:
    if canal == "PUSH":
        if canal_dispositivo == "FLUTTER":
            return "FCM"
        return "WEBPUSH"
    if canal == "EMAIL":
        return "SMTP" if settings.EMAIL_ENABLED else "CONSOLE"
    return "TWILIO" if settings.SMS_PROVIDER != "console" else "CONSOLE"


def modo_entrega_canal(canal: str) -> str:
    """REAL salvo consola local: email sin SMTP o SMS_PROVIDER=console."""
    if canal == "EMAIL":
        return "REAL" if settings.EMAIL_ENABLED else "SIMULADA"
    if canal == "SMS":
        return "REAL" if settings.SMS_PROVIDER != "console" else "SIMULADA"
    return "REAL"


def _destino(db: Session, paciente: Paciente, usuario: Optional[Usuario], canal: str):
    if canal == "PUSH":
        if paciente.id_usuario is None:
            return None
        dispositivo = (
            db.execute(
                select(DispositivoAutorizado)
                .where(
                    DispositivoAutorizado.id_usuario == paciente.id_usuario,
                    DispositivoAutorizado.estado == "ACTIVO",
                    DispositivoAutorizado.push_destino_cifrado.isnot(None),
                )
                .order_by(DispositivoAutorizado.id_dispositivo.desc())
            )
            .scalars()
            .first()
        )
        if dispositivo is None:
            return None
        token = bytes(dispositivo.push_destino_cifrado).decode("utf-8")
        return {
            "token": token,
            "canal_dispositivo": dispositivo.canal,
            "id_dispositivo": int(dispositivo.id_dispositivo),
        }
    if canal == "EMAIL":
        correo = None
        if paciente.correo and PATRON_CORREO.match(paciente.correo.strip()):
            correo = paciente.correo.strip()
        elif usuario is not None and usuario.correo and PATRON_CORREO.match(usuario.correo):
            correo = usuario.correo
        return {"correo": correo} if correo else None
    telefono = None
    if paciente.telefono and len(paciente.telefono.strip()) >= 6:
        telefono = paciente.telefono.strip()
    elif (
        usuario is not None
        and usuario.telefono
        and len(usuario.telefono.strip()) >= 6
    ):
        telefono = usuario.telefono.strip()
    return {"telefono": telefono} if telefono else None


def enviar_campania(db: Session, ctx, id_campania: int) -> dict:
    campania = _campania_clinica(db, ctx, id_campania)
    if campania.estado in ESTADOS_TERMINALES_CAMPANIA:
        conflicto(
            "CAMPANIA_NO_EDITABLE",
            "La campaña finalizó o fue cancelada; no admite envío",
        )
    segmento = _segmento_clinica(db, ctx, campania.id_segmento)
    if segmento.estado != "ACTIVO":
        invalido("El segmento de la campaña no está activo")
    plantilla = _plantilla_activa_de_clinica(db, ctx, campania.id_plantilla)
    if segmento.tipo == "DINAMICO":
        segmentacion.recalcular_segmento(db, ctx, segmento.id_segmento)
        db.refresh(segmento)

    miembros = (
        db.execute(
            select(SegmentoPaciente.id_paciente)
            .where(SegmentoPaciente.id_segmento == segmento.id_segmento)
            .order_by(SegmentoPaciente.id_paciente.asc())
        )
        .scalars()
        .all()
    )
    canales = list(campania.canales or [])
    creados = 0
    existentes = 0
    omitidos = 0
    for id_paciente in miembros:
        paciente = db.execute(
            select(Paciente).where(
                Paciente.id_paciente == id_paciente,
                Paciente.id_clinica == ctx.id_clinica,
            )
        ).scalar_one_or_none()
        if paciente is None:
            continue
        usuario = (
            db.execute(
                select(Usuario).where(Usuario.id_usuario == paciente.id_usuario)
            ).scalar_one_or_none()
            if paciente.id_usuario
            else None
        )
        for canal in canales:
            consentimiento = consentimiento_activo(db, ctx, id_paciente, canal)
            if consentimiento is None:
                omitidos += 1
                continue
            if not _preferencia_activa(usuario, canal):
                continue
            if _destino(db, paciente, usuario, canal) is None:
                continue
            idempotency = f"cu38:{id_campania}:{id_paciente}:{canal}"
            existente = db.execute(
                select(Envio).where(
                    Envio.id_clinica == ctx.id_clinica,
                    Envio.idempotency_key == idempotency,
                )
            ).scalar_one_or_none()
            if existente is not None:
                existentes += 1
                continue
            envio = Envio(
                id_clinica=ctx.id_clinica,
                id_campania=id_campania,
                id_paciente=id_paciente,
                canal=canal,
                estado="PENDIENTE",
                intentos=0,
                proveedor=proveedor_canal(canal),
                resolucion_snapshot={
                    "segmento_version": int(segmento.version),
                    "consentimiento_version": int(consentimiento.id_consentimiento),
                    "plantilla_version": int(plantilla.version),
                },
                idempotency_key=idempotency,
            )
            db.add(envio)
            creados += 1
    if creados:
        campania.estado = "EN_ENVIO"
        db.flush()
    elif creados + existentes == 0:
        campania.estado = "COMPLETADA"
        db.flush()
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_campania",
        registro_id=id_campania,
        accion="ENVIAR_CAMPANIA",
        descripcion=(
            f"Campaña {campania.nombre!r}: {creados} nuevas, "
            f"{existentes} existentes, {omitidos} sin consentimiento"
        ),
        datos_nuevos={
            "creados": creados,
            "existentes": existentes,
            "omitidos_sin_consentimiento": omitidos,
        },
    )
    db.commit()
    estado = "COMPLETADA" if (creados + existentes) == 0 else "EN_ENVIO"
    return {
        "estado": estado,
        "destinatarios": creados + existentes,
        "creados": creados,
        "existentes": existentes,
        "omitidos_sin_consentimiento": omitidos,
    }


def cancelar_campania(db: Session, ctx, id_campania: int) -> dict:
    campania = _campania_clinica(db, ctx, id_campania)
    if campania.estado == "CANCELADA":
        return serializar_campania(campania)
    if campania.estado in ("COMPLETADA", "COMPLETADA_CON_ERRORES"):
        conflicto(
            "CAMPANIA_NO_EDITABLE",
            "La campaña ya finalizó y no puede cancelarse",
        )
    pendientes = (
        db.execute(
            select(Envio).where(
                Envio.id_campania == id_campania, Envio.estado == "PENDIENTE"
            )
        )
        .scalars()
        .all()
    )
    for envio in pendientes:
        envio.estado = "OMITIDO"
        envio.motivo_omision = "CAMPANIA_CANCELADA"
    campania.estado = "CANCELADA"
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_campania",
        registro_id=id_campania,
        accion="CANCELAR_CAMPANIA",
        descripcion=(
            f"Campaña {campania.nombre!r} cancelada; {len(pendientes)} envíos OMITIDO"
        ),
        datos_nuevos={"omits": len(pendientes)},
    )
    db.commit()
    db.refresh(campania)
    return serializar_campania(campania)


def reintentar_envios(db: Session, ctx, id_campania: int) -> dict:
    campania = _campania_clinica(db, ctx, id_campania)
    if campania.estado == "CANCELADA":
        conflicto(
            "CAMPANIA_NO_EDITABLE",
            "La campaña está cancelada; no admite reintentos",
        )
    elegibles = (
        db.execute(
            select(Envio)
            .where(
                Envio.id_campania == id_campania,
                Envio.estado == "FALLIDO",
                Envio.ultimo_reintentable.is_(True),
                Envio.intentos < 3,
            )
            .order_by(Envio.id_envio.asc())
        )
        .scalars()
        .all()
    )
    if not elegibles:
        conflicto(
            "ENTREGA_NO_REINTENTABLE",
            "No hay intentos reintentables (fallas no transitorias o sin "
            "intentos restantes); use reconciliación manual si corresponde",
        )
    ids: list[int] = []
    for envio in elegibles:
        envio.estado = "PENDIENTE"
        envio.ultimo_reintentable = False
        envio.proximo_intento_en = None
        ids.append(int(envio.id_envio))
    if campania.estado in ("COMPLETADA", "COMPLETADA_CON_ERRORES"):
        campania.estado = "EN_ENVIO"
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_envio",
        registro_id=id_campania,
        accion="REINTENTAR_ENVIOS",
        descripcion=f"Campaña {campania.nombre!r}: {len(ids)} envíos a PENDIENTE",
        datos_nuevos={"reintentados": ids},
    )
    db.commit()
    return {"reintentados": ids, "total": len(ids)}


# --------------------------------------------------------------------------- #
# Entregas
# --------------------------------------------------------------------------- #
def _serializar_intento(intento: EnvioIntento) -> dict[str, Any]:
    return {
        "id_intento": int(intento.id_intento),
        "numero": int(intento.numero),
        "iniciado_en": iso(intento.iniciado_en),
        "finalizado_en": iso(intento.finalizado_en),
        "codigo_resultado": intento.codigo_resultado,
        "mensaje_id": intento.mensaje_id,
        "detalle": intento.detalle,
        "modo_entrega": intento.modo_entrega,
    }


def serializar_envio(
    envio: Envio, intentos: Optional[list[EnvioIntento]] = None
) -> dict[str, Any]:
    datos: dict[str, Any] = {
        "id_envio": int(envio.id_envio),
        "id_campania": int(envio.id_campania),
        "id_paciente": int(envio.id_paciente),
        "canal": envio.canal,
        "estado": envio.estado,
        "intentos": int(envio.intentos),
        "fecha_envio": iso(envio.fecha_envio),
        "resultado": envio.resultado,
        "ultimo_error": envio.ultimo_error,
        "reintentable": (
            bool(envio.ultimo_reintentable)
            if envio.ultimo_reintentable is not None
            else None
        ),
        "proveedor": envio.proveedor,
        "modo_entrega": envio.modo_entrega,
        "mensaje_id": envio.mensaje_id,
        "motivo_omision": envio.motivo_omision,
        "resolucion_snapshot": envio.resolucion_snapshot or {},
    }
    if intentos is not None:
        datos["intentos_detalle"] = [_serializar_intento(i) for i in intentos]
    return datos


def listar_envios(
    db: Session,
    ctx,
    *,
    id_campania: Optional[int],
    id_paciente: Optional[int],
    canal: Optional[str],
    estado: Optional[str],
    modo_entrega: Optional[str],
    page: int,
    page_size: int,
) -> dict:
    consulta = select(Envio).where(Envio.id_clinica == ctx.id_clinica)
    if id_campania is not None:
        consulta = consulta.where(Envio.id_campania == id_campania)
    if id_paciente is not None:
        consulta = consulta.where(Envio.id_paciente == id_paciente)
    if canal:
        consulta = consulta.where(Envio.canal == canal)
    if estado:
        consulta = consulta.where(Envio.estado == estado)
    if modo_entrega:
        consulta = consulta.where(Envio.modo_entrega == modo_entrega)
    consulta = consulta.order_by(Envio.id_envio.asc())
    total = int(
        db.execute(select(func.count()).select_from(consulta.subquery())).scalar() or 0
    )
    filas = (
        db.execute(consulta.limit(page_size).offset((page - 1) * page_size))
        .scalars()
        .all()
    )
    return pagina([serializar_envio(e) for e in filas], total, page, page_size)


def obtener_envio(db: Session, ctx, id_envio: int) -> dict:
    envio = db.execute(
        select(Envio).where(
            Envio.id_envio == id_envio, Envio.id_clinica == ctx.id_clinica
        )
    ).scalar_one_or_none()
    if envio is None:
        no_encontrado(
            "ENVIO_NO_ENCONTRADO",
            "No existe la entrega en la clínica de la sesión",
        )
    intentos = (
        db.execute(
            select(EnvioIntento)
            .where(EnvioIntento.id_envio == id_envio)
            .order_by(EnvioIntento.numero.asc())
        )
        .scalars()
        .all()
    )
    return serializar_envio(envio, list(intentos))


def _finalizar_campania_si_corresponde(db: Session, id_campania: int) -> None:
    campania = db.execute(
        select(Campania).where(Campania.id_campania == id_campania)
    ).scalar_one_or_none()
    if campania is None or campania.estado != "EN_ENVIO":
        return
    pendientes = int(
        db.execute(
            select(func.count())
            .select_from(Envio)
            .where(
                Envio.id_campania == id_campania,
                Envio.estado.in_(("PENDIENTE", "EN_PROCESO", "CONFIRMACION_PENDIENTE")),
            )
        ).scalar()
        or 0
    )
    if pendientes:
        return
    fallidos = int(
        db.execute(
            select(func.count())
            .select_from(Envio)
            .where(Envio.id_campania == id_campania, Envio.estado == "FALLIDO")
        ).scalar()
        or 0
    )
    campania.estado = "COMPLETADA_CON_ERRORES" if fallidos else "COMPLETADA"


def reconciliar_envio(
    db: Session, ctx, id_envio: int, datos: ReconciliarEnvio
) -> dict:
    envio = db.execute(
        select(Envio).where(
            Envio.id_envio == id_envio, Envio.id_clinica == ctx.id_clinica
        )
    ).scalar_one_or_none()
    if envio is None:
        no_encontrado(
            "ENVIO_NO_ENCONTRADO",
            "No existe la entrega en la clínica de la sesión",
        )
    if envio.estado != "CONFIRMACION_PENDIENTE":
        conflicto(
            "ENTREGA_NO_RECONCILIABLE",
            "Sólo las entregas CONFIRMACION_PENDIENTE admiten reconciliación",
        )
    evidencia = (datos.evidencia or "").strip()
    if not evidencia:
        invalido("La evidencia de la reconciliación es obligatoria")
    ahora = ahora_utc()
    abierto = (
        db.execute(
            select(EnvioIntento)
            .where(
                EnvioIntento.id_envio == id_envio,
                EnvioIntento.finalizado_en.is_(None),
            )
            .order_by(EnvioIntento.numero.desc())
        )
        .scalars()
        .first()
    )
    if datos.resultado == "ACEPTADO":
        envio.estado = "ENVIADO"
        envio.resultado = "ACEPTADO"
        if datos.mensaje_id:
            envio.mensaje_id = datos.mensaje_id
        envio.fecha_envio = envio.fecha_envio or ahora
        envio.ultimo_error = None
    else:
        envio.estado = "FALLIDO"
        envio.resultado = "RECHAZADO"
        envio.ultimo_error = evidencia
        envio.ultimo_reintentable = False
    if abierto is not None:
        abierto.finalizado_en = ahora
        abierto.codigo_resultado = datos.resultado
        abierto.mensaje_id = datos.mensaje_id
        abierto.detalle = evidencia
        abierto.modo_entrega = abierto.modo_entrega or envio.modo_entrega
    registrar_auditoria(
        db,
        id_usuario=ctx.id_usuario,
        id_clinica=ctx.id_clinica,
        tabla_afectada="crm_envio",
        registro_id=id_envio,
        accion="RECONCILIAR_ENVIO",
        descripcion=(
            f"Envío {id_envio} reconciliado a {datos.resultado} con evidencia"
        ),
        datos_nuevos={
            "resultado": datos.resultado,
            "mensaje_id": datos.mensaje_id,
            "evidencia": evidencia,
        },
    )
    _finalizar_campania_si_corresponde(db, int(envio.id_campania))
    db.commit()
    db.refresh(envio)
    intentos = (
        db.execute(
            select(EnvioIntento)
            .where(EnvioIntento.id_envio == id_envio)
            .order_by(EnvioIntento.numero.asc())
        )
        .scalars()
        .all()
    )
    return serializar_envio(envio, list(intentos))
