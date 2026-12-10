import os
import sys
import uuid
import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Agregar directorio raíz al PYTHONPATH
sys.path.insert(0, os.path.realpath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import func, text
from sqlalchemy.orm import Session
from app.core.database import SessionLocal, engine
from app.core.security import hash_password
from app.modules.auth.models import Clinica, Rol, Usuario, Auditoria, Permiso, RolPermiso
from app.modules.medical_records.models import Paciente
from app.modules.appointments.models import (
    Especialidad,
    Medico,
    MedicoEspecialidad,
    ServicioMedico,
    HorarioMedico,
    BloqueoAgenda,
    Cita,
)
from app.modules.tenants.models import Sede
from app.modules.medical_records.fichas.models import FichaClinica
from app.modules.medical_records.hce.models import HistoriaClinica, Consulta, Diagnostico
from app.modules.medical_records.clinical_documents.models import DocumentoClinico
from app.modules.communications.models import MensajeChatCita
from app.modules.medical_records.prescriptions.models import Medicamento
from scripts.cu29_admin_roles import reparar_roles_admin_demo

# CU37/CU38: modelos CRM del módulo analytics (fidelización y campañas).
from app.modules.analytics.loyalty_points.models import (
    CuentaPuntos,
    MovimientoPuntos,
    ReglaPuntos,
)
from app.modules.analytics.loyalty_rewards.models import Canje, Recompensa
from app.modules.analytics.patient_segmentation.models import (
    Segmento,
    SegmentoPaciente,
    SegmentoRecalculo,
)
from app.modules.analytics.loyalty_campaigns.models import (
    Campania,
    Consentimiento,
    ConsentimientoEvento,
    Envio,
    EnvioIntento,
    Plantilla,
)


def _resync_pk_sequence(db: Session, tabla: str, columna: str) -> None:
    """Alinea la secuencia del PK tras inserts con id explícito (solo PostgreSQL).

    El seed crea clínicas con id_clinica=1 y 2 sin usar la secuencia, por lo que
    queda en 1 y el primer insert posterior (p. ej. aprobar un alta en CU32)
    choca con «clinicas_pkey».
    """
    if db.bind.dialect.name != "postgresql":
        return
    seq = db.execute(
        text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": tabla, "c": columna}
    ).scalar()
    if not seq:
        return
    max_id = db.execute(text(f'SELECT COALESCE(MAX("{columna}"), 0) FROM "{tabla}"')).scalar()
    db.execute(text("SELECT setval(:s, GREATEST(:v, 1))"), {"s": seq, "v": max_id})


def _pdf_placeholder_bytes(titulo: str, lineas: list | None = None) -> bytes:
    """PDF demo con cabecera + datos del documento (no es un clínico real).

    NOTA: documento ilustrativo para demo/seed. El documento formal se genera
    desde la API autenticada cuando el médico lo emite.
    """
    def _esc(texto: str) -> str:
        return texto.replace("\\", "").replace("(", "[").replace(")", "]")

    y = 720
    ops = [f"BT /F1 18 Tf 72 {y} Td ({_esc(titulo)}) Tj ET"]
    y -= 30
    for linea in (lineas or []):
        ops.append(f"BT /F1 11 Tf 72 {y} Td ({_esc(linea)}) Tj ET")
        y -= 18
    stream = "\n".join(ops).encode("latin-1", "replace")
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
        b"4 0 obj<</Length " + str(len(stream)).encode() + b">>stream\n" + stream +
        b"\nendstream\nendobj\n"
        b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
        b"trailer<</Root 1 0 R>>\n%%EOF"
    )


def _ensure_seed_pdf(slug: str, titulo: str, lineas: list | None = None) -> tuple:
    """Crea (si falta) el PDF demo en storage_documents/seed y devuelve (key, sha256)."""
    base = Path(__file__).resolve().parent.parent / "storage_documents" / "seed"
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{slug}.pdf"
    if not path.is_file():
        path.write_bytes(_pdf_placeholder_bytes(titulo, lineas))
    contenido = path.read_bytes()
    return f"seed/{slug}.pdf", hashlib.sha256(contenido).hexdigest()


def seed_all():
    db: Session = SessionLocal()
    print("==================================================================")
    print("  INICIANDO SEMBRADO DE DATOS DEMO (CANÓNICO Y MULTITENANT)      ")
    print("==================================================================")

    try:
        # -------------------------------------------------------------
        # 1. Clínicas (Tenants)
        # -------------------------------------------------------------
        print("\n[1/12] Verificando y Poblando Clínicas (Tenants)...")
        c1 = db.query(Clinica).filter(Clinica.id_clinica == 1).first()
        if not c1:
            c1 = Clinica(
                id_clinica=1,
                nombre="Clínica Central San Juan de Dios",
                razon_social="Clínica Central San Juan de Dios S.R.L.",
                nit="1020304050",
                telefono="+591 33450001",
                correo="contacto@clinicacentral.com",
                direccion="Av. Cañoto esq. México #450, Santa Cruz",
                estado="ACTIVO",
            )
            db.add(c1)
            print("  [+] Creada Clínica Central (id_clinica=1)")
        else:
            c1.nombre = "Clínica Central San Juan de Dios"
            if not c1.razon_social:
                c1.razon_social = "Clínica Central San Juan de Dios S.R.L."
            if not c1.nit:
                c1.nit = "1020304050"
            if not c1.telefono:
                c1.telefono = "+591 33450001"
            if not c1.correo:
                c1.correo = "contacto@clinicacentral.com"
            c1.direccion = "Av. Cañoto esq. México #450, Santa Cruz"
            c1.estado = "ACTIVO"
            print("  [=] Clínica Central actualizada")

        c2 = db.query(Clinica).filter(Clinica.id_clinica == 2).first()
        if not c2:
            c2 = Clinica(
                id_clinica=2,
                nombre="Red Médica del Norte",
                razon_social="Red Médica del Norte S.R.L.",
                nit="1020304060",
                telefono="+591 33450002",
                correo="contacto@redmedicanorte.com",
                direccion="Av. Banzer Km 5.5 #120, Santa Cruz",
                estado="ACTIVO",
            )
            db.add(c2)
            print("  [+] Creada Clínica Norte (id_clinica=2)")
        else:
            c2.nombre = "Red Médica del Norte"
            if not c2.razon_social:
                c2.razon_social = "Red Médica del Norte S.R.L."
            if not c2.nit:
                c2.nit = "1020304060"
            if not c2.telefono:
                c2.telefono = "+591 33450002"
            if not c2.correo:
                c2.correo = "contacto@redmedicanorte.com"
            c2.direccion = "Av. Banzer Km 5.5 #120, Santa Cruz"
            c2.estado = "ACTIVO"
            print("  [=] Clínica Norte verificada")

        db.flush()
        _resync_pk_sequence(db, "clinicas", "id_clinica")

        # -------------------------------------------------------------
        # 1b. Sedes (catálogo institucional, base para asignar sedes en CU29)
        # -------------------------------------------------------------
        print("\n[1b/12] Verificando Sedes por Clínica...")
        sedes_demo = [
            (1, "Sede Central", "Av. Cañoto esq. México #450, Santa Cruz"),
            (1, "Sede Norte", "Av. Banzer Km 5.5 #120, Santa Cruz"),
            (2, "Sede Red Norte", "Av. Cristo Redentor Km 3, Santa Cruz"),
        ]
        for id_clinica, nombre, ubicacion in sedes_demo:
            sede = (
                db.query(Sede)
                .filter(Sede.id_clinica == id_clinica, Sede.nombre == nombre)
                .first()
            )
            if not sede:
                sede = Sede(
                    id_clinica=id_clinica,
                    nombre=nombre,
                    ubicacion=ubicacion,
                    activa=True,
                )
                db.add(sede)
                print(f"  [+] Creada sede '{nombre}' (clínica {id_clinica})")
            else:
                sede.ubicacion = ubicacion
                sede.activa = True
                print(f"  [=] Sede '{nombre}' verificada")
        db.flush()
        _resync_pk_sequence(db, "sedes", "id")

        # -------------------------------------------------------------
        # 2. Roles Canónicos
        # -------------------------------------------------------------
        print("\n[2/12] Verificando Roles del Sistema...")
        roles_data = [
            (1, "ADMIN", "Administrador del Sistema y Tenant"),
            (2, "MEDICO", "Personal Médico y Especialistas"),
            (3, "RECEPCION", "Personal de Admisión y Recepción"),
            (4, "PACIENTE", "Paciente y Usuario de la Plataforma"),
        ]
        for r_id, r_name, r_desc in roles_data:
            rol = db.query(Rol).filter(Rol.id_rol == r_id).first()
            if not rol:
                rol = Rol(id_rol=r_id, nombre=r_name, descripcion=r_desc, estado="ACTIVO")
                db.add(rol)
                print(f"  [+] Creado Rol {r_name} (id={r_id})")
            else:
                rol.nombre = r_name
                rol.descripcion = r_desc
                rol.estado = "ACTIVO"

        db.flush()

        # Rol global Super Administrador (SaaS, id_clinica=None). Upsert por
        # (lower(nombre), id_clinica IS NULL) para no colisionar con la
        # migración 010 ni con roles de tenant. No se toca en el loop de ids.
        rol_super = db.query(Rol).filter(
            func.lower(Rol.nombre) == func.lower("Super Administrador"),
            Rol.id_clinica.is_(None),
        ).first()
        if not rol_super:
            rol_super = Rol(
                id_clinica=None,
                nombre="Super Administrador",
                descripcion="Acceso total y administración de la plataforma SaaS",
                estado="ACTIVO",
            )
            db.add(rol_super)
            print("  [+] Creado Rol Super Administrador (global)")
        else:
            rol_super.descripcion = "Acceso total y administración de la plataforma SaaS"
            rol_super.estado = "ACTIVO"
            print("  [=] Rol Super Administrador verificado")
        db.flush()

        # -------------------------------------------------------------
        # 2b. Permisos y asignación Rol -> Permisos (CU26)
        # -------------------------------------------------------------
        print("\n[2b/12] Verificando Permisos del Sistema...")
        seed_permisos = [
            ("users", "read", "VER_USUARIOS", "Ver usuarios"),
            ("users", "write", "EDITAR_USUARIOS", "Crear y editar usuarios"),
            ("roles", "read", "VER_ROLES", "Ver roles y sus permisos"),
            ("roles", "write", "EDITAR_ROLES", "Crear roles y asignar permisos"),
            ("appointments", "read", "VER_CITAS", "Ver citas"),
            ("appointments", "write", "EDITAR_CITAS", "Crear, reprogramar y cancelar citas"),
            ("medical_records", "read", "VER_HISTORIAS", "Ver historias clínicas"),
            ("medical_records", "write", "EDITAR_HISTORIAS", "Crear y editar historias clínicas"),
            ("patients", "read", "VER_PACIENTES", "Ver pacientes"),
            ("patients", "write", "EDITAR_PACIENTES", "Crear y editar pacientes"),
            ("specialties", "read", "VER_ESPECIALIDADES", "Ver especialidades médicas"),
            ("analytics", "read", "VER_REPORTES", "Ver reportes y analítica"),
        ]
        permiso_map = {}
        for modulo, accion, nombre, desc in seed_permisos:
            perm = db.query(Permiso).filter(
                Permiso.modulo == modulo, Permiso.accion == accion
            ).first()
            if not perm:
                perm = Permiso(
                    nombre=nombre, descripcion=desc,
                    modulo=modulo, accion=accion, estado="ACTIVO",
                )
                db.add(perm)
                db.flush()
            permiso_map[f"{modulo}.{accion}"] = perm

        # Todos los códigos para roles administradores (global y de tenant).
        todos = list(permiso_map.keys())
        seed_rol_permisos = {
            "Super Administrador": todos,
            "ADMIN": todos,
            "MEDICO": [
                "appointments.read", "appointments.write",
                "medical_records.read", "medical_records.write",
                "patients.read", "specialties.read",
            ],
            "RECEPCION": [
                "appointments.read", "appointments.write",
                "patients.read", "patients.write", "users.read",
            ],
            "PACIENTE": ["appointments.read", "medical_records.read"],
        }
        for rol_nombre, codigos in seed_rol_permisos.items():
            rol = db.query(Rol).filter(Rol.nombre == rol_nombre).first()
            # Super Administrador es global; el resto son los canónicos (id 1-4).
            if rol_nombre == "Super Administrador":
                rol = rol_super
            if not rol:
                continue
            for codigo in codigos:
                perm = permiso_map.get(codigo)
                if not perm:
                    continue
                ya = db.query(RolPermiso).filter(
                    RolPermiso.id_rol == rol.id_rol,
                    RolPermiso.id_permiso == perm.id_permiso,
                ).first()
                if not ya:
                    db.add(RolPermiso(id_rol=rol.id_rol, id_permiso=perm.id_permiso))
        db.flush()
        print("  [=] Permisos y asignaciones verificados")

        # -------------------------------------------------------------
        # 3. Usuarios de Prueba
        # -------------------------------------------------------------
        print("\n[3/12] Poblando Usuarios de Acceso...")
        usuarios_seed = [
            {
                "correo": "admin@telemedicina.com",
                "password": "admin123",
                "nombres": "Administrador",
                "apellidos": "Central",
                "id_rol": 1,
                "id_clinica": 1,
                "telefono": "+591 70000001",
            },
            {
                "correo": "doctor@telemedicina.com",
                "password": "medico123",
                "nombres": "Dr. Roberto",
                "apellidos": "Gómez Flores",
                "id_rol": 2,
                "id_clinica": 1,
                "telefono": "+591 71111111",
            },
            {
                "correo": "admin.norte@telemedicina.com",
                "password": "admin123",
                "nombres": "Administrador",
                "apellidos": "Norte",
                "id_rol": 1,
                "id_clinica": 2,
                "telefono": "+591 70000002",
            },
            {
                "correo": "medico.norte@telemedicina.com",
                "password": "medico123",
                "nombres": "Dra. Elena",
                "apellidos": "Ríos Vargas",
                "id_rol": 2,
                "id_clinica": 2,
                "telefono": "+591 71222222",
            },
            # CU29: médicos sin clínica (pool global) que la entidad puede invitar
            {
                "correo": "medico.carlos@telemedicina.com",
                "password": "medico123",
                "nombres": "Dr. Carlos",
                "apellidos": "Mendoza Rojas",
                "id_rol": 2,
                "id_clinica": None,
                "telefono": "+591 71444444",
                "documento_identidad": "8123456",
            },
            {
                "correo": "medico.lucia@telemedicina.com",
                "password": "medico123",
                "nombres": "Dra. Lucía",
                "apellidos": "Fernández Castro",
                "id_rol": 2,
                "id_clinica": None,
                "telefono": "+591 71555555",
                "documento_identidad": "8234567",
            },
            {
                "correo": "medico.jorge@telemedicina.com",
                "password": "medico123",
                "nombres": "Dr. Jorge",
                "apellidos": "Salazar Peña",
                "id_rol": 2,
                "id_clinica": None,
                "telefono": "+591 71666666",
                "documento_identidad": "8345678",
            },
            # CU29: médico ya asociado a otra entidad (caso de invitación cruzada)
            {
                "correo": "medico.andrea@telemedicina.com",
                "password": "medico123",
                "nombres": "Dra. Andrea",
                "apellidos": "Villarroel Soria",
                "id_rol": 2,
                "id_clinica": 2,
                "telefono": "+591 71777777",
                "documento_identidad": "8456789",
            },
            {
                "correo": "recepcion@telemedicina.com",
                "password": "recepcion123",
                "nombres": "Patricia",
                "apellidos": "Morales Sánchez",
                "id_rol": 3,
                "id_clinica": 1,
                "telefono": "+591 72333333",
            },
            # Usuario de Tipo Paciente Solicitado
            {
                "correo": "paciente@telemedicina.com",
                "password": "paciente123",
                "nombres": "Mateo",
                "apellidos": "Valdez Quiroga",
                "id_rol": 4,
                "id_clinica": 1,
                "telefono": "+591 76543210",
            },
            {
                "correo": "paciente.carlos@telemedicina.com",
                "password": "paciente123",
                "nombres": "Carlos",
                "apellidos": "Mamani Choque",
                "id_rol": 4,
                "id_clinica": 1,
                "telefono": "+591 76111222",
            },
            {
                "correo": "paciente.ana@telemedicina.com",
                "password": "paciente123",
                "nombres": "Ana",
                "apellidos": "Pérez Gutiérrez",
                "id_rol": 4,
                "id_clinica": 1,
                "telefono": "+591 76333444",
            },
            {
                "correo": "paciente.luis@telemedicina.com",
                "password": "paciente123",
                "nombres": "Luis",
                "apellidos": "Gómez Ardaya",
                "id_rol": 4,
                "id_clinica": 2,
                "telefono": "+591 76555666",
            },
            # Super Administrador global SaaS (sin clínica)
            {
                "correo": "superadmin@telemedicina.com",
                "password": "superadmin123",
                "nombres": "Super",
                "apellidos": "Admin SaaS",
                "id_rol": None,
                "rol_nombre": "Super Administrador",
                "id_clinica": None,
                "telefono": "+591 70000000",
            },
        ]

        user_map = {}
        for u_data in usuarios_seed:
            # Resolver rol por nombre (caso Super Administrador global).
            id_rol = u_data["id_rol"]
            if id_rol is None and u_data.get("rol_nombre"):
                rol_obj = db.query(Rol).filter(
                    func.lower(Rol.nombre) == func.lower(u_data["rol_nombre"]),
                    Rol.id_clinica.is_(None),
                ).first()
                id_rol = rol_obj.id_rol if rol_obj else None
            user = db.query(Usuario).filter(Usuario.correo == u_data["correo"]).first()
            if not user:
                user = Usuario(
                    correo=u_data["correo"],
                    password_hash=hash_password(u_data["password"]),
                    nombres=u_data["nombres"],
                    apellidos=u_data["apellidos"],
                    id_rol=id_rol,
                    id_clinica=u_data["id_clinica"],
                    telefono=u_data["telefono"],
                    documento_identidad=u_data.get("documento_identidad"),
                    estado="activo",
                )
                db.add(user)
                print(f"  [+] Creado Usuario: {u_data['correo']} (Rol: {id_rol})")
            else:
                user.password_hash = hash_password(u_data["password"])
                user.nombres = u_data["nombres"]
                user.apellidos = u_data["apellidos"]
                user.id_rol = id_rol
                user.id_clinica = u_data["id_clinica"]
                user.telefono = u_data["telefono"]
                if u_data.get("documento_identidad"):
                    user.documento_identidad = u_data["documento_identidad"]
                user.estado = "activo"
                print(f"  [=] Usuario actualizado: {u_data['correo']}")
            db.flush()
            user_map[u_data["correo"]] = user

        # CU29 exige que el rol ADMIN y el usuario pertenezcan a la misma
        # clínica. El seed legacy usaba un único rol ADMIN global para ambos
        # tenants. Reparar después de crear/actualizar las cuentas evita que
        # el administrador reciba 403 al listar vinculaciones.
        resultado_roles_admin = reparar_roles_admin_demo(db)
        print(
            "  [=] Roles ADMIN tenant-scoped verificados para CU29 "
            f"(roles creados: {resultado_roles_admin.roles_creados or 'ninguno'}, "
            f"permisos copiados: {resultado_roles_admin.permisos_copiados})"
        )

        # -------------------------------------------------------------
        # 4. Pacientes Clínicos
        # -------------------------------------------------------------
        print("\n[4/12] Poblando Perfiles de Pacientes...")
        pacientes_seed = [
            {
                "id_usuario": user_map["paciente@telemedicina.com"].id_usuario,
                "nombres": "Mateo",
                "apellidos": "Valdez Quiroga",
                "ci": "8472910",
                "complemento": "",
                "fecha_nacimiento": date(1992, 5, 14),
                "genero": "M",
                "telefono": "+591 76543210",
                "correo": "paciente@telemedicina.com",
                "direccion": "Calle Los Pinos #124, Barrio Las Palmas",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "O+",
                "alergias": "Penicilina, Sulfamidas",
                "antecedentes_patologicos": "Hipertensión arterial leve en seguimiento",
                "contacto_emergencia_nombre": "Lucía Valdez",
                "contacto_emergencia_telefono": "+591 71234567",
                "contacto_emergencia_parentesco": "Hermana",
                "seguro_medico": "Seguro Social Universitario",
                "numero_seguro": "SSU-8472910-A",
                "id_clinica": 1,
            },
            {
                "id_usuario": user_map["paciente.carlos@telemedicina.com"].id_usuario,
                "nombres": "Carlos",
                "apellidos": "Mamani Choque",
                "ci": "1111111",
                "complemento": "",
                "fecha_nacimiento": date(1985, 11, 20),
                "genero": "M",
                "telefono": "+591 76111222",
                "correo": "paciente.carlos@telemedicina.com",
                "direccion": "Av. Grigotá #567",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "A+",
                "alergias": "Ninguna conocida",
                "antecedentes_patologicos": "Diabetes mellitus tipo 2 diagnosticada en 2021",
                "contacto_emergencia_nombre": "Rosa Choque",
                "contacto_emergencia_telefono": "+591 71112233",
                "contacto_emergencia_parentesco": "Esposa",
                "id_clinica": 1,
            },
            {
                "id_usuario": user_map["paciente.ana@telemedicina.com"].id_usuario,
                "nombres": "Ana",
                "apellidos": "Pérez Gutiérrez",
                "ci": "2222222",
                "complemento": "",
                "fecha_nacimiento": date(1998, 3, 8),
                "genero": "F",
                "telefono": "+591 76333444",
                "correo": "paciente.ana@telemedicina.com",
                "direccion": "Av. Santos Dumont #890",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "B+",
                "alergias": "Polvo y ácaros",
                "antecedentes_patologicos": "Asma bronquial intermitente",
                "contacto_emergencia_nombre": "Mario Pérez",
                "contacto_emergencia_telefono": "+591 73334455",
                "contacto_emergencia_parentesco": "Padre",
                "id_clinica": 1,
            },
            {
                "id_usuario": None,
                "nombres": "Sofía",
                "apellidos": "Mendoza Roca",
                "ci": "4444444",
                "complemento": "",
                "fecha_nacimiento": date(2000, 7, 22),
                "genero": "F",
                "telefono": "+591 77444555",
                "correo": "sofia.mendoza@gmail.com",
                "direccion": "Calle Sucre #231",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "O-",
                "id_clinica": 1,
            },
            {
                "id_usuario": None,
                "nombres": "Alejandro",
                "apellidos": "Torrez Vargas",
                "ci": "5555555",
                "complemento": "",
                "fecha_nacimiento": date(1978, 9, 12),
                "genero": "M",
                "telefono": "+591 77555666",
                "correo": "atorrez.vargas@gmail.com",
                "direccion": "Calle Arenales #112",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "A-",
                "id_clinica": 1,
            },
            # --- Tenant 2: Red Médica del Norte (demo de aislamiento) ---
            {
                "id_usuario": user_map["paciente.luis@telemedicina.com"].id_usuario,
                "nombres": "Luis",
                "apellidos": "Gómez Ardaya",
                "ci": "6666666",
                "complemento": "",
                "fecha_nacimiento": date(1990, 12, 3),
                "genero": "M",
                "telefono": "+591 76555666",
                "correo": "paciente.luis@telemedicina.com",
                "direccion": "Av. Banzer Km 6 #210",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "O+",
                "alergias": "Ninguna conocida",
                "antecedentes_patologicos": "Rinitis alérgica estacional",
                "contacto_emergencia_nombre": "Carmen Ardaya",
                "contacto_emergencia_telefono": "+591 76666777",
                "contacto_emergencia_parentesco": "Madre",
                "id_clinica": 2,
            },
            {
                "id_usuario": None,
                "nombres": "Paola",
                "apellidos": "Justiniano Ribera",
                "ci": "7777777",
                "complemento": "",
                "fecha_nacimiento": date(2015, 4, 18),
                "genero": "F",
                "telefono": "+591 77666777",
                "correo": "paola.justiniano@gmail.com",
                "direccion": "Calle Warnes #88",
                "ciudad": "Santa Cruz de la Sierra",
                "tipo_sangre": "A+",
                "id_clinica": 2,
            },
        ]

        paciente_map = {}
        for p_data in pacientes_seed:
            pac = db.query(Paciente).filter(Paciente.ci == p_data["ci"]).first()
            if not pac:
                pac = Paciente(**p_data)
                db.add(pac)
                print(f"  [+] Creado Paciente: {p_data['nombres']} {p_data['apellidos']} (CI: {p_data['ci']})")
            else:
                for k, v in p_data.items():
                    setattr(pac, k, v)
                pac.estado = "ACTIVO"
                print(f"  [=] Paciente actualizado: {p_data['nombres']} {p_data['apellidos']} (CI: {p_data['ci']})")
            db.flush()
            paciente_map[p_data["ci"]] = pac

        # -------------------------------------------------------------
        # 5. Especialidades Médicas
        # -------------------------------------------------------------
        print("\n[5/12] Poblando Especialidades...")
        especialidades_seed = [
            ("Medicina General", "Atención primaria, triaje y medicina preventiva"),
            ("Cardiología", "Salud cardiovascular, hipertensión y electrocardiografía"),
            ("Pediatría", "Atención integral de neonatos, niños y adolescentes"),
            ("Dermatología", "Patologías cutáneas y cuidados dermatológicos"),
            ("Ginecología", "Salud de la mujer y obstetricia"),
            ("Traumatología", "Lesiones musculoesqueléticas y ortopedia"),
            ("Neurología", "Enfermedades del sistema nervioso central y periférico"),
            ("Oftalmología", "Salud visual y optometría clínica"),
            ("Medicina Interna", "Diagnóstico y manejo integral del adulto"),
            ("Endocrinología", "Diabetes, tiroides y trastornos hormonales"),
            ("Psiquiatría", "Salud mental, ansiedad, depresión y seguimiento farmacológico"),
            ("Urología", "Patología renal, vías urinarias y salud prostática"),
            ("Neumología", "Asma, EPOC e infecciones respiratorias"),
            ("Gastroenterología", "Patología digestiva, hepática y endoscopía"),
            ("Reumatología", "Enfermedades autoinmunes y articulares"),
        ]

        esp_map = {}
        for nombre, desc in especialidades_seed:
            esp = db.query(Especialidad).filter(Especialidad.nombre == nombre).first()
            if not esp:
                esp = Especialidad(nombre=nombre, descripcion=desc, estado="activo")
                db.add(esp)
                print(f"  [+] Especialidad creada: {nombre}")
            else:
                esp.descripcion = desc
                esp.estado = "activo"
            db.flush()
            esp_map[nombre] = esp

        # -------------------------------------------------------------
        # 6. Perfiles Médicos y Asignación de Especialidades
        # -------------------------------------------------------------
        print("\n[6/12] Configurando Perfiles Médicos...")
        doc_user = user_map["doctor@telemedicina.com"]
        medico_roberto = db.query(Medico).filter(Medico.id_usuario == doc_user.id_usuario).first()
        if not medico_roberto:
            medico_roberto = Medico(
                id_usuario=doc_user.id_usuario,
                id_clinica=1,
                matricula_profesional="MAT-10492",
                descripcion_profesional="Médico internista y cardiólogo preventivo con 12 años de trayectoria.",
                experiencia="Hospital San Juan de Dios (2014-actualidad), Clínica Central.",
                estado="activo",
            )
            db.add(medico_roberto)
            print("  [+] Creado perfil médico Dr. Roberto Gómez")
        else:
            medico_roberto.id_clinica = 1
            medico_roberto.matricula_profesional = "MAT-10492"
            medico_roberto.descripcion_profesional = "Médico internista y cardiólogo preventivo con 12 años de trayectoria."
            medico_roberto.estado = "activo"
            print("  [=] Perfil médico Dr. Roberto Gómez actualizado")
        db.flush()

        # Asignar Cardiología (principal) y Medicina General
        for idx, esp_name in enumerate(["Cardiología", "Medicina General"]):
            esp = esp_map[esp_name]
            asoc = db.query(MedicoEspecialidad).filter(
                MedicoEspecialidad.id_medico == medico_roberto.id_medico,
                MedicoEspecialidad.id_especialidad == esp.id_especialidad,
            ).first()
            if not asoc:
                db.add(MedicoEspecialidad(
                    id_medico=medico_roberto.id_medico,
                    id_especialidad=esp.id_especialidad,
                    es_principal=(idx == 0)
                ))
            else:
                asoc.es_principal = (idx == 0)

        # Médico Norte (Dra. Elena)
        elena_user = user_map["medico.norte@telemedicina.com"]
        medico_elena = db.query(Medico).filter(Medico.id_usuario == elena_user.id_usuario).first()
        if not medico_elena:
            medico_elena = Medico(
                id_usuario=elena_user.id_usuario,
                id_clinica=2,
                matricula_profesional="MAT-20381",
                descripcion_profesional="Pediatra con especialidad en neonatología y desarrollo infantil.",
                experiencia="Hospital de Niños y Red Norte.",
                estado="activo",
            )
            db.add(medico_elena)
            print("  [+] Creado perfil médico Dra. Elena Ríos")
        else:
            medico_elena.id_clinica = 2
            medico_elena.matricula_profesional = "MAT-20381"
            medico_elena.estado = "activo"
        db.flush()

        # Asignar Pediatría (principal)
        esp_ped = esp_map["Pediatría"]
        asoc_ped = db.query(MedicoEspecialidad).filter(
            MedicoEspecialidad.id_medico == medico_elena.id_medico,
            MedicoEspecialidad.id_especialidad == esp_ped.id_especialidad,
        ).first()
        if not asoc_ped:
            db.add(MedicoEspecialidad(
                id_medico=medico_elena.id_medico,
                id_especialidad=esp_ped.id_especialidad,
                es_principal=True
            ))

        db.flush()

        # Perfiles médicos adicionales para probar CU29 (invitación por
        # correo, asignación de roles/especialidades/sedes y cambio de
        # estado). Los tres primeros no tienen clínica: son candidatos
        # globales que cualquier entidad puede invitar; la Dra. Andrea ya
        # pertenece a la Red Norte, útil para el caso de invitación cruzada.
        medicos_cu29 = [
            {
                "correo": "medico.carlos@telemedicina.com",
                "matricula": "MAT-30512",
                "id_clinica": None,
                "descripcion": "Internista con enfoque en diabetes y obesidad.",
                "experiencia": "Hospital Obrero (2016-actualidad).",
                "especialidades": [("Medicina Interna", True), ("Endocrinología", False)],
            },
            {
                "correo": "medico.lucia@telemedicina.com",
                "matricula": "MAT-30688",
                "id_clinica": None,
                "descripcion": "Psiquiatra con formación en terapia cognitivo-conductual.",
                "experiencia": "Centro de Salud Mental Santa Cruz (2018-actualidad).",
                "especialidades": [("Psiquiatría", True), ("Neurología", False)],
            },
            {
                "correo": "medico.jorge@telemedicina.com",
                "matricula": "MAT-30745",
                "id_clinica": None,
                "descripcion": "Gastroenterólogo con práctica en endoscopía digestiva.",
                "experiencia": "Clínica Los Ángeles (2015-actualidad).",
                "especialidades": [("Gastroenterología", True), ("Medicina Interna", False)],
            },
            {
                "correo": "medico.andrea@telemedicina.com",
                "matricula": "MAT-30891",
                "id_clinica": 2,
                "descripcion": "Pediatra con subespecialidad en neumología infantil.",
                "experiencia": "Red Médica del Norte (2019-actualidad).",
                "especialidades": [("Pediatría", True), ("Neumología", False)],
            },
        ]
        for perfil in medicos_cu29:
            usuario_medico = user_map[perfil["correo"]]
            perfil_medico = (
                db.query(Medico)
                .filter(Medico.id_usuario == usuario_medico.id_usuario)
                .first()
            )
            if not perfil_medico:
                perfil_medico = Medico(
                    id_usuario=usuario_medico.id_usuario,
                    id_clinica=perfil["id_clinica"],
                    matricula_profesional=perfil["matricula"],
                    descripcion_profesional=perfil["descripcion"],
                    experiencia=perfil["experiencia"],
                    estado="activo",
                )
                db.add(perfil_medico)
                print(
                    "  [+] Creado perfil médico: "
                    f"{usuario_medico.nombres} {usuario_medico.apellidos}"
                )
            else:
                perfil_medico.id_clinica = perfil["id_clinica"]
                perfil_medico.matricula_profesional = perfil["matricula"]
                perfil_medico.descripcion_profesional = perfil["descripcion"]
                perfil_medico.experiencia = perfil["experiencia"]
                perfil_medico.estado = "activo"
                print(
                    "  [=] Perfil médico verificado: "
                    f"{usuario_medico.nombres} {usuario_medico.apellidos}"
                )
            db.flush()

            for esp_nombre, es_principal in perfil["especialidades"]:
                esp = esp_map[esp_nombre]
                asoc = db.query(MedicoEspecialidad).filter(
                    MedicoEspecialidad.id_medico == perfil_medico.id_medico,
                    MedicoEspecialidad.id_especialidad == esp.id_especialidad,
                ).first()
                if not asoc:
                    db.add(MedicoEspecialidad(
                        id_medico=perfil_medico.id_medico,
                        id_especialidad=esp.id_especialidad,
                        es_principal=es_principal,
                    ))
                else:
                    asoc.es_principal = es_principal
            db.flush()

        db.flush()

        # -------------------------------------------------------------
        # 7. Servicios Médicos y Horarios de Agenda (CU05)
        # -------------------------------------------------------------
        print("\n[7/12] Verificando Catálogo de Servicios y Horarios Médicos...")
        # Los servicios 1, 2 y 3 están definidos por el constraint fijo de CU05:
        # 1: 08:00-13:00, 30 min
        # 2: 13:00-16:00, 45 min
        # 3: 16:00-18:00, 60 min
        srv1 = db.query(ServicioMedico).filter(ServicioMedico.id_servicio == 1).first()
        if not srv1:
            srv1 = ServicioMedico(
                id_servicio=1,
                id_clinica=1,
                nombre="Consulta general",
                descripcion="Atención médica general y chequeo preventivo.",
                modalidad="PRESENCIAL",
                hora_inicio="08:00:00",
                hora_fin="13:00:00",
                duracion_minutos=30,
                costo=150.00,
                estado="activo",
            )
            db.add(srv1)
        else:
            srv1.id_clinica = srv1.id_clinica or medico_roberto.id_clinica
            srv1.modalidad = "PRESENCIAL"

        srv2 = db.query(ServicioMedico).filter(ServicioMedico.id_servicio == 2).first()
        if not srv2:
            srv2 = ServicioMedico(
                id_servicio=2,
                id_clinica=1,
                nombre="Consulta especializada",
                descripcion="Atención médica especializada y teleconsulta.",
                modalidad="TELECONSULTA",
                hora_inicio="13:00:00",
                hora_fin="16:00:00",
                duracion_minutos=45,
                costo=220.00,
                estado="activo",
            )
            db.add(srv2)
        else:
            srv2.id_clinica = srv2.id_clinica or medico_roberto.id_clinica
            srv2.modalidad = "TELECONSULTA"

        srv3 = db.query(ServicioMedico).filter(ServicioMedico.id_servicio == 3).first()
        if not srv3:
            srv3 = ServicioMedico(
                id_servicio=3,
                id_clinica=1,
                nombre="Evaluación médica",
                descripcion="Evaluación médica integral y control preventivo.",
                modalidad="PRESENCIAL",
                hora_inicio="16:00:00",
                hora_fin="18:00:00",
                duracion_minutos=60,
                costo=180.00,
                estado="activo",
            )
            db.add(srv3)
        else:
            srv3.id_clinica = srv3.id_clinica or medico_roberto.id_clinica
            srv3.modalidad = "PRESENCIAL"

        db.flush()

        # Horarios para el Dr. Roberto Gómez (Lunes a Viernes)
        for dia in range(1, 6):
            hm = db.query(HorarioMedico).filter(
                HorarioMedico.id_medico == medico_roberto.id_medico,
                HorarioMedico.id_servicio == 1,
                HorarioMedico.dia_semana == dia,
            ).first()
            if not hm:
                db.add(HorarioMedico(
                    id_medico=medico_roberto.id_medico,
                    id_servicio=1,
                    dia_semana=dia,
                    estado="activo",
                ))

        # Teleconsulta (Lunes, Miércoles, Viernes)
        for dia in [1, 3, 5]:
            hm_tel = db.query(HorarioMedico).filter(
                HorarioMedico.id_medico == medico_roberto.id_medico,
                HorarioMedico.id_servicio == 2,
                HorarioMedico.dia_semana == dia,
            ).first()
            if not hm_tel:
                db.add(HorarioMedico(
                    id_medico=medico_roberto.id_medico,
                    id_servicio=2,
                    dia_semana=dia,
                    estado="activo",
                ))

        db.flush()

        # -------------------------------------------------------------
        # 8. Citas Médicas (CU25)
        # -------------------------------------------------------------
        print("\n[8/12] Poblando Citas Médicas de Demostración...")
        pac_mateo = paciente_map["8472910"]
        pac_carlos = paciente_map["1111111"]
        pac_ana = paciente_map["2222222"]

        citas_seed = [
            {
                "id_paciente": pac_mateo.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Cardiología"].id_especialidad,
                "id_servicio": 2,
                "id_clinica": 1,
                "fecha_cita": date.today() + timedelta(days=2),
                "hora_inicio": "15:00",
                "hora_fin": "15:45",
                "modalidad": "TELEMEDICINA",
                "motivo": "Control de palpitaciones y fatiga post-esfuerzo moderado",
                "estado": "CONFIRMADA",
                "tipo_consulta": "TELEMEDICINA",
                "notas": "Enviar enlace de sala virtual con 15 minutos de anticipación",
            },
            {
                "id_paciente": pac_mateo.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 1,
                "fecha_cita": date.today() - timedelta(days=10),
                "hora_inicio": "09:00",
                "hora_fin": "09:30",
                "modalidad": "PRESENCIAL",
                "motivo": "Consulta inicial por cefalea recurrente y control de presión",
                "estado": "COMPLETADA",
                "tipo_consulta": "GENERAL",
                "notas": "Atención realizada sin incidencias",
            },
            {
                "id_paciente": pac_carlos.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 1,
                "fecha_cita": date.today() + timedelta(days=1),
                "hora_inicio": "08:30",
                "hora_fin": "09:00",
                "modalidad": "PRESENCIAL",
                "motivo": "Revisión de glucemia basal y ajuste de dosis de metformina",
                "estado": "CONFIRMADA",
                "tipo_consulta": "GENERAL",
            },
            {
                "id_paciente": pac_ana.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 1,
                "fecha_cita": date.today() + timedelta(days=3),
                "hora_inicio": "10:00",
                "hora_fin": "10:30",
                "modalidad": "PRESENCIAL",
                "motivo": "Molestias lumbares agudas tras levantamiento de peso",
                "estado": "PENDIENTE",
                "tipo_consulta": "GENERAL",
            },
            # --- Tenant 2: Dra. Elena + pacientes del Norte ---
            {
                "id_paciente": paciente_map["6666666"].id_paciente,
                "id_medico": medico_elena.id_medico,
                "id_especialidad": esp_map["Pediatría"].id_especialidad,
                "id_servicio": 2,
                "id_clinica": 2,
                "fecha_cita": date.today() + timedelta(days=2),
                "hora_inicio": "14:00",
                "hora_fin": "14:45",
                "modalidad": "TELEMEDICINA",
                "motivo": "Control de rinitis alérgica y revisión de tratamiento",
                "estado": "CONFIRMADA",
                "tipo_consulta": "TELEMEDICINA",
                "notas": "Enviar enlace de sala virtual con 15 minutos de anticipación",
            },
            {
                "id_paciente": paciente_map["7777777"].id_paciente,
                "id_medico": medico_elena.id_medico,
                "id_especialidad": esp_map["Pediatría"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 2,
                "fecha_cita": date.today() + timedelta(days=4),
                "hora_inicio": "09:00",
                "hora_fin": "09:30",
                "modalidad": "PRESENCIAL",
                "motivo": "Control de niño sano y esquema de vacunación",
                "estado": "PENDIENTE",
                "tipo_consulta": "GENERAL",
            },
        ]

        citas_creadas = []
        for c_data in citas_seed:
            existente = db.query(Cita).filter(
                Cita.id_paciente == c_data["id_paciente"],
                Cita.id_medico == c_data["id_medico"],
                Cita.fecha_cita == c_data["fecha_cita"],
                Cita.hora_inicio == c_data["hora_inicio"],
            ).first()
            if not existente:
                cita = Cita(**c_data)
                db.add(cita)
                citas_creadas.append(cita)
                print(f"  [+] Creada Cita para paciente {c_data['id_paciente']} el {c_data['fecha_cita']} {c_data['hora_inicio']}")
            else:
                for k, v in c_data.items():
                    setattr(existente, k, v)
                citas_creadas.append(existente)

        db.flush()

        # -------------------------------------------------------------
        # 9. Fichas Clínicas Dinámicas (CU09)
        # -------------------------------------------------------------
        print("\n[9/12] Generando Fichas Clínicas con Secciones Dinámicas...")
        fichas_seed = [
            {
                "correlativo": "FICH-20260901-0001",
                "id_clinica": 1,
                "id_paciente": pac_mateo.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_servicio": 1,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_cita": citas_creadas[1].id_cita if len(citas_creadas) > 1 else None,
                "fecha_atencion": date.today() - timedelta(days=10),
                "hora_inicio": "09:00",
                "hora_fin": "09:30",
                "motivo_consulta": "Consulta inicial por cefalea recurrente y control de presión arterial",
                "signos_vitales": {
                    "presion_arterial": "135/88",
                    "frecuencia_cardiaca": 76,
                    "frecuencia_respiratoria": 16,
                    "temperatura": 36.5,
                    "saturacion_oxigeno": 98,
                    "peso_kg": 75.0,
                    "talla_cm": 175.0,
                    "imc": 24.49,
                },
                "secciones_dinamicas": {
                    "anamnesis": "Paciente refiere dolor holocraneal de 2 semanas de evolución agravado por jornadas laborales extensas.",
                    "examen_fisico": "Normocéfalo, sin signos meníngeos. Ruidos cardíacos regulares sin soplos.",
                    "plan_terapeutico": "Monitoreo ambulatorio de presión arterial por 7 días y dieta hiposódica.",
                },
                "codigo_cie10": "G44.2",
                "diagnostico_descripcion": "Cefalea tensional primaria",
                "notas_evolucion": "Buena tolerancia al tratamiento inicial. Se programa teleconsulta de seguimiento.",
                "estado": "FINALIZADA",
            },
            {
                "correlativo": "FICH-20260910-0001",
                "id_clinica": 1,
                "id_paciente": pac_mateo.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_servicio": 2,
                "id_especialidad": esp_map["Cardiología"].id_especialidad,
                "id_cita": citas_creadas[0].id_cita if len(citas_creadas) > 0 else None,
                "fecha_atencion": date.today() + timedelta(days=2),
                "hora_inicio": "15:00",
                "hora_fin": "15:45",
                "motivo_consulta": "Teleconsulta de seguimiento por palpitaciones y fatiga post-esfuerzo moderado",
                "signos_vitales": {
                    "presion_arterial": "128/82",
                    "frecuencia_cardiaca": 72,
                    "frecuencia_respiratoria": 16,
                    "temperatura": 36.6,
                    "saturacion_oxigeno": 99,
                },
                "secciones_dinamicas": {
                    "modalidad": "Virtual Telemedicina",
                    "sala_videollamada": "https://meet.telemedicina.com/room-8472910",
                },
                "codigo_cie10": "R00.2",
                "diagnostico_descripcion": "Palpitaciones cardíacas en estudio",
                "estado": "EMITIDA",
            },
            {
                "correlativo": "FICH-20260910-0002",
                "id_clinica": 1,
                "id_paciente": pac_carlos.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_servicio": 1,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_cita": citas_creadas[2].id_cita if len(citas_creadas) > 2 else None,
                "fecha_atencion": date.today() + timedelta(days=1),
                "hora_inicio": "08:30",
                "hora_fin": "09:00",
                "motivo_consulta": "Control periódico de diabetes y evaluación de glucemia",
                "signos_vitales": {
                    "presion_arterial": "130/84",
                    "frecuencia_cardiaca": 70,
                    "peso_kg": 81.0,
                    "talla_cm": 170.0,
                    "imc": 28.02,
                },
                "codigo_cie10": "E11.9",
                "diagnostico_descripcion": "Diabetes mellitus tipo 2 sin mención de complicación",
                "estado": "EMITIDA",
            },
            # --- Tenant 2: ficha de teleconsulta (Dra. Elena / Luis) ---
            {
                "correlativo": "FICH-20260910-0003",
                "id_clinica": 2,
                "id_paciente": paciente_map["6666666"].id_paciente,
                "id_medico": medico_elena.id_medico,
                "id_servicio": 2,
                "id_especialidad": esp_map["Pediatría"].id_especialidad,
                "id_cita": citas_creadas[4].id_cita if len(citas_creadas) > 4 else None,
                "fecha_atencion": date.today() + timedelta(days=2),
                "hora_inicio": "14:00",
                "hora_fin": "14:45",
                "motivo_consulta": "Teleconsulta de seguimiento por rinitis alérgica estacional",
                "signos_vitales": {
                    "presion_arterial": "118/76",
                    "frecuencia_cardiaca": 68,
                    "frecuencia_respiratoria": 15,
                    "temperatura": 36.4,
                    "saturacion_oxigeno": 99,
                },
                "secciones_dinamicas": {
                    "modalidad": "Virtual Telemedicina",
                    "sala_videollamada": "https://meet.telemedicina.com/room-6666666",
                },
                "codigo_cie10": "J30.2",
                "diagnostico_descripcion": "Rinitis alérgica estacional",
                "estado": "EMITIDA",
            },
        ]

        for f_data in fichas_seed:
            f_exist = db.query(FichaClinica).filter(
                FichaClinica.id_clinica == f_data["id_clinica"],
                FichaClinica.correlativo == f_data["correlativo"],
            ).first()
            if not f_exist:
                ficha = FichaClinica(
                    id_ficha=str(uuid.uuid4()),
                    **f_data
                )
                db.add(ficha)
                print(f"  [+] Creada Ficha Clínica {f_data['correlativo']} (Estado: {f_data['estado']})")
            else:
                for k, v in f_data.items():
                    setattr(f_exist, k, v)
                print(f"  [=] Ficha Clínica {f_data['correlativo']} actualizada")

        db.flush()

        # -------------------------------------------------------------
        # 10. HCE, Documentos Clínicos y Auditoría (CU28, CU12, CU21)
        # -------------------------------------------------------------
        print("\n[10/12] Generando Historia Clínica, Documentos Clínicos y Bitácora...")
        # Historia Clínica para Mateo Valdez
        hce_mateo = db.query(HistoriaClinica).filter(
            HistoriaClinica.id_clinica == 1,
            HistoriaClinica.id_paciente == pac_mateo.id_paciente,
        ).first()
        if not hce_mateo:
            hce_mateo = HistoriaClinica(
                id_clinica=1,
                id_paciente=pac_mateo.id_paciente,
                numero_historia="HCE-2026-0001",
                antecedentes_personales="Hipertensión arterial diagnosticada en 2024. Cefalea tensional ocasional.",
                antecedentes_familiares="Padre hipertenso, madre sin patologías relevantes.",
                alergias="Penicilina, Sulfas",
                habitos="No fuma, consumo de alcohol social moderado, caminata 30 min 3 veces por semana.",
                observaciones="Paciente colaborador con excelente adherencia terapéutica.",
            )
            db.add(hce_mateo)
            print("  [+] Creada Historia Clínica Electrónica para Mateo Valdez (HCE-2026-0001)")
            db.flush()

        # Documentos Clínicos (CU12) para Mateo Valdez.
        # archivo_url es CLAVE de storage (storage_documents/<key>), no ruta web.
        _pdf_receta = _ensure_seed_pdf(
            "receta-losartan-8472910", "Receta Medica - Losartan Potasico 50mg", [
                "Paciente: Mateo Valdez Quiroga (CI 8472910)",
                "Medico: Dr. Roberto Gomez Flores - Mat. MAT-10492",
                "Indicacion: 1 tableta cada 24 horas por la manana, 30 dias",
                "Presentacion: Comprimidos 50mg - Cantidad: 30",
            ])
        _pdf_cert = _ensure_seed_pdf(
            "certificado-aptitud-8472910", "Certificado Medico de Aptitud Fisica", [
                "Paciente: Mateo Valdez Quiroga (CI 8472910)",
                "Medico: Dr. Roberto Gomez Flores - Mat. MAT-10492",
                "Vigencia: 6 meses - Deportes recreativos y gimnasio",
                "Observacion: Apto sin restricciones cardiorrespiratorias",
            ])
        _pdf_lab1 = _ensure_seed_pdf(
            "orden-laboratorio-8472910", "Orden de Laboratorio - Perfil Lipidico", [
                "Paciente: Mateo Valdez Quiroga (CI 8472910)",
                "Medico: Dr. Roberto Gomez Flores - Mat. MAT-10492",
                "Examenes: Colesterol Total, HDL, LDL, Trigliceridos, Glucemia, Hemograma",
                "Laboratorio: Laboratorio Clinico Central - Ayuno: 12 horas",
            ])
        _pdf_lab2 = _ensure_seed_pdf(
            "orden-laboratorio-6666666", "Orden de Laboratorio - Hemograma", [
                "Paciente: Luis Gomez Ardaya (CI 6666666)",
                "Medico: Dra. Elena Rios Vargas - Mat. MAT-20381",
                "Examenes: Hemograma completo e IgE total",
                "Laboratorio: Laboratorio Red Norte - Ayuno: 8 horas",
            ])
        docs_seed = [
            {
                "id_clinica": 1,
                "id_paciente": pac_mateo.id_paciente,
                "tipo_documento": "RECETA",
                "titulo": "Receta Médica - Losartán Potásico 50mg",
                "descripcion": "Tratamiento antihipertensivo oral. Tomar 1 tableta cada mañana con agua.",
                "archivo_url": _pdf_receta[0],
                "hash_archivo": _pdf_receta[1],
                "firmado_por": medico_roberto.id_usuario,
                "fecha_documento": date.today() - timedelta(days=10),
                "metadatos": {
                    "medicamento": "Losartán Potásico",
                    "presentacion": "Comprimidos 50mg",
                    "cantidad": "30 comprimidos",
                    "indicaciones": "1 tableta cada 24 horas por la mañana durante 30 días",
                },
                "estado": "ACTIVO",
            },
            {
                "id_clinica": 1,
                "id_paciente": pac_mateo.id_paciente,
                "tipo_documento": "CERTIFICADO",
                "titulo": "Certificado Médico de Aptitud Física Cardiovascular",
                "descripcion": "Certifica aptitud médica para realización de actividades deportivas recreativas.",
                "archivo_url": _pdf_cert[0],
                "hash_archivo": _pdf_cert[1],
                "firmado_por": medico_roberto.id_usuario,
                "fecha_documento": date.today() - timedelta(days=5),
                "metadatos": {
                    "vigencia_meses": 6,
                    "actividad": "Deportes recreativos y gimnasio",
                    "observacion": "Apto sin restricciones cardiorrespiratorias",
                },
                "estado": "ACTIVO",
            },
            {
                "id_clinica": 1,
                "id_paciente": pac_mateo.id_paciente,
                "tipo_documento": "ORDEN_LAB",
                "titulo": "Orden de Laboratorio - Perfil Lipídico y Hemograma",
                "descripcion": "Exámenes de control: Colesterol Total, HDL, LDL, Triglicéridos, Glucemia y Hemograma.",
                "archivo_url": _pdf_lab1[0],
                "hash_archivo": _pdf_lab1[1],
                "firmado_por": medico_roberto.id_usuario,
                "fecha_documento": date.today() - timedelta(days=2),
                "metadatos": {
                    "laboratorio": "Laboratorio Clínico Central",
                    "ayuno_horas": 12,
                },
                "estado": "ACTIVO",
            },
            # --- Tenant 2: orden de laboratorio (Dra. Elena / Luis) ---
            {
                "id_clinica": 2,
                "id_paciente": paciente_map["6666666"].id_paciente,
                "tipo_documento": "ORDEN_LAB",
                "titulo": "Orden de Laboratorio - Hemograma y Pruebas de Alergia",
                "descripcion": "Exámenes de control: Hemograma completo e IgE total.",
                "archivo_url": _pdf_lab2[0],
                "hash_archivo": _pdf_lab2[1],
                "firmado_por": medico_elena.id_usuario,
                "fecha_documento": date.today() - timedelta(days=1),
                "metadatos": {
                    "laboratorio": "Laboratorio Red Norte",
                    "ayuno_horas": 8,
                },
                "estado": "ACTIVO",
            },
        ]

        for doc_data in docs_seed:
            doc_exist = db.query(DocumentoClinico).filter(
                DocumentoClinico.id_clinica == doc_data["id_clinica"],
                DocumentoClinico.id_paciente == doc_data["id_paciente"],
                DocumentoClinico.titulo == doc_data["titulo"],
            ).first()
            if not doc_exist:
                doc = DocumentoClinico(**doc_data)
                db.add(doc)
                print(f"  [+] Creado Documento Clínico: {doc_data['titulo']} ({doc_data['tipo_documento']})")
            else:
                for k, v in doc_data.items():
                    setattr(doc_exist, k, v)
        db.flush()

        # Chat de teleconsulta (CU15): mensajes en la cita virtual de Mateo.
        print("\n[10b/12] Generando mensajes de chat de teleconsulta (CU15)...")
        cita_virtual = citas_creadas[0] if len(citas_creadas) > 0 else None
        if cita_virtual is not None and cita_virtual.id_cita is not None:
            chat_seed = [
                (
                    user_map["paciente@telemedicina.com"].id_usuario,
                    "PACIENTE",
                    "Buenos días doctor, desde ayer siento palpitaciones al subir las gradas.",
                ),
                (
                    doc_user.id_usuario,
                    "MEDICO",
                    "Buenos días Mateo, ¿las palpitaciones vienen con mareo o dolor en el pecho?",
                ),
                (
                    user_map["paciente@telemedicina.com"].id_usuario,
                    "PACIENTE",
                    "Solo fatiga leve, sin dolor. Tomé la presión y estaba en 128/82.",
                ),
            ]
            for id_rem, rol_rem, texto in chat_seed:
                ya = db.query(MensajeChatCita).filter(
                    MensajeChatCita.id_cita == cita_virtual.id_cita,
                    MensajeChatCita.id_remitente == id_rem,
                    MensajeChatCita.contenido == texto,
                ).first()
                if not ya:
                    db.add(MensajeChatCita(
                        id_clinica=1,
                        id_cita=cita_virtual.id_cita,
                        id_remitente=id_rem,
                        rol_remitente=rol_rem,
                        contenido=texto,
                        leido=True,
                    ))
                    print(f"  [+] Mensaje de chat ({rol_rem}): {texto[:45]}...")
        db.flush()

        # Fila virtual de hoy (CU08): citas PENDIENTE/CONFIRMADA con
        # fecha_cita = hoy para probar la cola en vivo. Idempotente por
        # (paciente, médico, fecha, hora): si existen se resetean a su estado
        # demo (las pausas/notificaciones se generan en vivo desde la API).
        print("\n[10c/12] Generando fila virtual de hoy (CU08)...")
        hoy = date.today()
        cola_seed = [
            {
                "id_paciente": pac_ana.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 1,
                "fecha_cita": hoy,
                "hora_inicio": "09:00",
                "hora_fin": "09:30",
                "modalidad": "PRESENCIAL",
                "motivo": "Control de presión arterial en fila virtual demo",
                "estado": "PENDIENTE",
                "tipo_consulta": "GENERAL",
            },
            {
                "id_paciente": pac_mateo.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 1,
                "fecha_cita": hoy,
                "hora_inicio": "09:20",
                "hora_fin": "09:50",
                "modalidad": "PRESENCIAL",
                "motivo": "Seguimiento de hipertensión en fila virtual demo",
                "estado": "PENDIENTE",
                "tipo_consulta": "GENERAL",
            },
            {
                "id_paciente": pac_carlos.id_paciente,
                "id_medico": medico_roberto.id_medico,
                "id_especialidad": esp_map["Medicina General"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 1,
                "fecha_cita": hoy,
                "hora_inicio": "09:40",
                "hora_fin": "10:10",
                "modalidad": "PRESENCIAL",
                "motivo": "Control de glucemia en fila virtual demo",
                "estado": "CONFIRMADA",
                "tipo_consulta": "GENERAL",
            },
            # --- Tenant 2: Dra. Elena + Luis (demo de aislamiento) ---
            {
                "id_paciente": paciente_map["6666666"].id_paciente,
                "id_medico": medico_elena.id_medico,
                "id_especialidad": esp_map["Pediatría"].id_especialidad,
                "id_servicio": 1,
                "id_clinica": 2,
                "fecha_cita": hoy,
                "hora_inicio": "09:15",
                "hora_fin": "09:45",
                "modalidad": "PRESENCIAL",
                "motivo": "Control pediátrico en fila virtual demo",
                "estado": "PENDIENTE",
                "tipo_consulta": "GENERAL",
            },
        ]

        for c_data in cola_seed:
            existente = db.query(Cita).filter(
                Cita.id_paciente == c_data["id_paciente"],
                Cita.id_medico == c_data["id_medico"],
                Cita.fecha_cita == c_data["fecha_cita"],
                Cita.hora_inicio == c_data["hora_inicio"],
            ).first()
            if not existente:
                db.add(Cita(**c_data))
                print(f"  [+] Creada Cita CU08 para paciente {c_data['id_paciente']} hoy {c_data['hora_inicio']}")
            else:
                for k, v in c_data.items():
                    setattr(existente, k, v)
                existente.check_in = None
                print(f"  [=] Cita CU08 reseteada para paciente {c_data['id_paciente']} hoy {c_data['hora_inicio']}")
        db.flush()

        # Catálogo de medicamentos (CU16): global, sin id_clinica por diseño.
        # Idempotente por (lower(nombre), lower(concentracion), lower(forma)),
        # igual que uq_medicamentos_normalizado: si existe se actualiza,
        # si no se crea. Re-ejecutar no duplica.
        print("\n[10d/12] Verificando Catálogo de Medicamentos (CU16)...")
        medicamentos_seed = [
            # Dolor de cabeza / fiebre
            {"nombre": "Paracetamol 500 mg tableta", "principio_activo": "Paracetamol", "concentracion": "500 mg", "forma_farmaceutica": "Tableta", "descripcion": "Analgésico y antipirético para dolor de cabeza y fiebre."},
            {"nombre": "Ibuprofeno 400 mg tableta", "principio_activo": "Ibuprofeno", "concentracion": "400 mg", "forma_farmaceutica": "Tableta", "descripcion": "AINE para dolor, cefalea e inflamación."},
            {"nombre": "Aspirina 100 mg tableta", "principio_activo": "Ácido acetilsalicílico", "concentracion": "100 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antiagregante y analgésico en dosis bajas."},
            {"nombre": "Diclofenaco 50 mg tableta", "principio_activo": "Diclofenaco potásico", "concentracion": "50 mg", "forma_farmaceutica": "Tableta", "descripcion": "AINE para dolor musculoesquelético y cefalea."},
            # Resfriado / alergia / tos
            {"nombre": "Loratadina 10 mg tableta", "principio_activo": "Loratadina", "concentracion": "10 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antihistamínico para resfriado y rinitis alérgica."},
            {"nombre": "Cetirizina 10 mg tableta", "principio_activo": "Cetirizina", "concentracion": "10 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antihistamínico para alergia y estornudos."},
            {"nombre": "Clorfenamina 4 mg tableta", "principio_activo": "Clorfenamina", "concentracion": "4 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antihistamínico clásico para resfriado común."},
            {"nombre": "Ambroxol 30 mg/5 mL jarabe", "principio_activo": "Ambroxol", "concentracion": "30 mg/5 mL", "forma_farmaceutica": "Jarabe", "descripcion": "Mucolítico para tos con flemas."},
            {"nombre": "Oximetazolina 0.05% spray nasal", "principio_activo": "Oximetazolina", "concentracion": "0.05%", "forma_farmaceutica": "Spray nasal", "descripcion": "Descongestivo nasal para resfriado."},
            # Antibióticos usuales
            {"nombre": "Amoxicilina 500 mg cápsula", "principio_activo": "Amoxicilina", "concentracion": "500 mg", "forma_farmaceutica": "Cápsula", "descripcion": "Antibiótico betalactámico de uso frecuente."},
            {"nombre": "Azitromicina 500 mg tableta", "principio_activo": "Azitromicina", "concentracion": "500 mg", "forma_farmaceutica": "Tableta", "descripcion": "Macrólido para infecciones respiratorias."},
            {"nombre": "Ciprofloxacino 500 mg tableta", "principio_activo": "Ciprofloxacino", "concentracion": "500 mg", "forma_farmaceutica": "Tableta", "descripcion": "Quinolona para infecciones urinarias y digestivas."},
            {"nombre": "Metronidazol 500 mg tableta", "principio_activo": "Metronidazol", "concentracion": "500 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antiparasitario y antibiótico anaerobio."},
            {"nombre": "Albendazol 400 mg tableta", "principio_activo": "Albendazol", "concentracion": "400 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antiparasitario intestinal de dosis única."},
            # Crónicos / digestivo / otros usuales en Bolivia
            {"nombre": "Omeprazol 20 mg cápsula", "principio_activo": "Omeprazol", "concentracion": "20 mg", "forma_farmaceutica": "Cápsula", "descripcion": "Inhibidor de bomba de protones para gastritis."},
            {"nombre": "Metformina 850 mg tableta", "principio_activo": "Metformina", "concentracion": "850 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antidiabético oral de primera línea."},
            {"nombre": "Losartán 50 mg tableta", "principio_activo": "Losartán potásico", "concentracion": "50 mg", "forma_farmaceutica": "Tableta", "descripcion": "Antihipertensivo ARA-II."},
            {"nombre": "Enalapril 10 mg tableta", "principio_activo": "Enalapril", "concentracion": "10 mg", "forma_farmaceutica": "Tableta", "descripcion": "IECA para hipertensión."},
            {"nombre": "Atorvastatina 20 mg tableta", "principio_activo": "Atorvastatina", "concentracion": "20 mg", "forma_farmaceutica": "Tableta", "descripcion": "Estatina para colesterol elevado."},
            {"nombre": "Salbutamol 100 mcg inhalador", "principio_activo": "Salbutamol", "concentracion": "100 mcg/dosis", "forma_farmaceutica": "Inhalador", "descripcion": "Broncodilatador para asma."},
            {"nombre": "Sales de rehidratación oral sobre", "principio_activo": "Sales de rehidratación", "concentracion": "27.9 g", "forma_farmaceutica": "Polvo para solución", "descripcion": "Rehidratación oral para diarrea y deshidratación."},
        ]
        for m_data in medicamentos_seed:
            existente = db.query(Medicamento).filter(
                func.lower(Medicamento.nombre) == m_data["nombre"].lower(),
                func.lower(func.coalesce(Medicamento.concentracion, "")) == (m_data["concentracion"] or "").lower(),
                func.lower(func.coalesce(Medicamento.forma_farmaceutica, "")) == (m_data["forma_farmaceutica"] or "").lower(),
            ).first()
            if not existente:
                db.add(Medicamento(estado="ACTIVO", **m_data))
                print(f"  [+] Medicamento creado: {m_data['nombre']}")
            else:
                existente.principio_activo = m_data["principio_activo"]
                existente.concentracion = m_data["concentracion"]
                existente.forma_farmaceutica = m_data["forma_farmaceutica"]
                existente.descripcion = m_data["descripcion"]
                existente.estado = "ACTIVO"
                print(f"  [=] Medicamento verificado: {m_data['nombre']}")
        db.flush()

        # NOTA CU16: no se siembran recetas firmadas. Receta exige
        # id_consulta FK + firma Ed25519 válida (firma_digital/key_id/hash_pdf
        # NOT NULL verificables contra PRESCRIPTION_* del .env). Sembrar firmas
        # dummy rompería la verificación pública; generarlas aquí acoplaría el
        # seed al anillo de claves. Crear recetas demo desde la API autenticada.

        # Bitácora de Auditoría (CU21)
        # NOTA: auditoria.id_clinica es NOT NULL en este backend, por eso no
        # hay eventos globales (id_clinica=None) como en Sprint 1. El evento
        # del superadmin se registra bajo la clínica 1 (plataforma).
        audit_events = [
            ("LOGIN", "usuarios", user_map["admin@telemedicina.com"].id_usuario, "Inicio de sesión administrativo exitoso"),
            ("CREATE", "fichas_clinicas", user_map["recepcion@telemedicina.com"].id_usuario, "Emisión de Ficha Clínica FICH-20260910-0001"),
            ("CREATE", "citas", user_map["paciente@telemedicina.com"].id_usuario, "Reserva de cita médica virtual"),
            ("UPDATE", "historias_clinicas", user_map["doctor@telemedicina.com"].id_usuario, "Actualización de antecedentes en HCE-2026-0001"),
            ("CREATE", "clinicas", user_map["superadmin@telemedicina.com"].id_usuario, "Alta de la Red Médica del Norte como tenant SaaS"),
        ]

        for accion, tabla, uid, desc in audit_events:
            db.add(Auditoria(
                id_clinica=1,
                id_usuario=uid,
                tabla_afectada=tabla,
                registro_id=1,
                accion=accion,
                descripcion=desc,
                datos_anteriores={},
                datos_nuevos={},
                direccion_ip="190.186.20.45",
                fecha_hora=datetime.now(timezone.utc),
            ))

        # -------------------------------------------------------------
        # 11. Fidelización: puntos y recompensas (CU37)
        # -------------------------------------------------------------
        print("\n[11/12] Sembrando Fidelización CU37 (reglas, puntos, recompensas y cupones)...")
        hoy_crm = datetime.now(timezone.utc)
        admin_user = user_map["admin@telemedicina.com"]

        reglas_seed = [
            ("PAGO_CONFIRMADO", 20),
            ("CITA_COMPLETADA", 10),
            ("ADHERENCIA_MENSUAL", 50),
            ("REFERIDO", 100),
        ]
        regla_map = {}
        for evento, puntos in reglas_seed:
            regla = (
                db.query(ReglaPuntos)
                .filter(
                    ReglaPuntos.id_clinica == 1,
                    ReglaPuntos.evento == evento,
                    ReglaPuntos.vigencia_inicio == date(2026, 1, 1),
                )
                .first()
            )
            if not regla:
                regla = ReglaPuntos(
                    id_clinica=1,
                    evento=evento,
                    puntos=puntos,
                    condicion={},
                    vigencia_inicio=date(2026, 1, 1),
                    vigencia_fin=date(2026, 12, 31),
                    estado="ACTIVA",
                )
                db.add(regla)
                print(f"  [+] Regla {evento} ({puntos} pts por evento) creada")
            else:
                regla.puntos = puntos
                regla.condicion = {}
                regla.vigencia_fin = date(2026, 12, 31)
                regla.estado = "ACTIVA"
                print(f"  [=] Regla {evento} verificada")
            db.flush()
            regla_map[evento] = regla

        recompensas_seed = [
            ("DESC-LAB-20", "Descuento en laboratorio 20%", "Aplicable a cualquier perfil de laboratorio clínico.", 200, "DESCUENTO", 20.00, 50),
            ("CONS-GRATIS", "Consulta general sin costo", "Una consulta de medicina general sin cargo.", 500, "SERVICIO", 150.00, None),
            ("FARM-15", "Voucher de farmacia 15 BOB", "Descuento fijo en compras de farmacia.", 100, "DESCUENTO", 15.00, 20),
        ]
        recompensa_map = {}
        for codigo, nombre, desc, costo, tipo, valor, stock in recompensas_seed:
            rec = (
                db.query(Recompensa)
                .filter(Recompensa.id_clinica == 1, Recompensa.codigo == codigo)
                .first()
            )
            if not rec:
                rec = Recompensa(
                    id_clinica=1,
                    codigo=codigo,
                    nombre=nombre,
                    descripcion=desc,
                    costo_puntos=costo,
                    tipo=tipo,
                    valor=valor,
                    stock=stock,
                    vigencia_inicio=date(2026, 1, 1),
                    vigencia_fin=date(2026, 12, 31),
                    estado="ACTIVA",
                )
                db.add(rec)
                print(f"  [+] Recompensa {codigo} creada (costo {costo} pts)")
            else:
                rec.nombre = nombre
                rec.descripcion = desc
                rec.costo_puntos = costo
                rec.tipo = tipo
                rec.valor = valor
                rec.estado = "ACTIVA"
                print(f"  [=] Recompensa {codigo} verificada")
            db.flush()
            recompensa_map[codigo] = rec

        cuentas_seed = [
            ("8472910", 1),  # Mateo Valdez - clínica 1
            ("1111111", 1),  # Carlos Mendoza - clínica 1
            ("2222222", 1),  # Ana Rojas - clínica 1
            ("6666666", 2),  # Luis Torrez - clínica 2 (aislamiento multitenant)
        ]
        cuenta_map = {}
        for ci, id_clinica in cuentas_seed:
            pac = paciente_map[ci]
            cuenta = (
                db.query(CuentaPuntos)
                .filter(
                    CuentaPuntos.id_clinica == id_clinica,
                    CuentaPuntos.id_paciente == pac.id_paciente,
                )
                .first()
            )
            if not cuenta:
                cuenta = CuentaPuntos(id_clinica=id_clinica, id_paciente=pac.id_paciente)
                db.add(cuenta)
                db.flush()
                print(f"  [+] Cuenta de puntos creada para {pac.nombres} (clínica {id_clinica})")
            cuenta_map[ci] = cuenta

        def _seed_movimiento(cuenta, tipo, puntos, motivo, clave, hace_dias,
                             evento=None, id_evento=None, regla=None,
                             original=None, datos=None):
            mov = (
                db.query(MovimientoPuntos)
                .filter(
                    MovimientoPuntos.id_clinica == cuenta.id_clinica,
                    MovimientoPuntos.idempotency_key == clave,
                )
                .first()
            )
            if mov:
                return mov
            mov = MovimientoPuntos(
                id_clinica=cuenta.id_clinica,
                id_cuenta=cuenta.id_cuenta,
                tipo=tipo,
                puntos=puntos,
                motivo=motivo,
                evento_origen=evento,
                id_evento=id_evento,
                id_regla=regla.id_regla if regla else None,
                version_regla=regla.version if regla else None,
                id_movimiento_original=original.id_movimiento if original else None,
                datos_origen=datos,
                idempotency_key=clave,
                fecha=hoy_crm - timedelta(days=hace_dias),
            )
            db.add(mov)
            db.flush()
            return mov

        # Mateo: 2 pagos + cita + adherencia - canje => saldo 40, nivel BRONCE.
        _seed_movimiento(
            cuenta_map["8472910"], "ACUMULACION", 40,
            "Pago confirmado de 200,00 BOB (2 bloques de 100 BOB)",
            "seed-mov-mateo-pago-1", 30,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-mateo-1",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 200.0, "moneda": "BOB", "bloques": 2},
        )
        _seed_movimiento(
            cuenta_map["8472910"], "ACUMULACION", 40,
            "Pago confirmado de 200,00 BOB (2 bloques de 100 BOB)",
            "seed-mov-mateo-pago-2", 12,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-mateo-2",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 200.0, "moneda": "BOB", "bloques": 2},
        )
        _seed_movimiento(
            cuenta_map["8472910"], "ACUMULACION", 10,
            "Asistencia a cita completada",
            "seed-mov-mateo-cita-1", 12,
            evento="CITA_COMPLETADA", id_evento="cita:seed-mateo-1",
            regla=regla_map["CITA_COMPLETADA"],
        )
        _seed_movimiento(
            cuenta_map["8472910"], "ACUMULACION", 50,
            "Adherencia mensual noviembre 2026 (cumplimiento 90%)",
            "seed-mov-mateo-adh-2026-11", 9,
            evento="ADHERENCIA_MENSUAL", id_evento="adherencia:2026-11",
            regla=regla_map["ADHERENCIA_MENSUAL"],
            datos={"mes": "2026-11", "cumplimiento": 90},
        )
        mov_canje_mateo = _seed_movimiento(
            cuenta_map["8472910"], "CANJE", -100,
            "Canje: Voucher de farmacia 15 BOB (cupon CPN-7K4Q9M2X8T6R5N1P)",
            "seed-mov-mateo-canje-1", 5,
        )

        # Carlos: 4 pagos + cita + 2 adherencias - canje => nivel PLATA, saldo 310.
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 120,
            "Pago confirmado de 600,00 BOB (6 bloques de 100 BOB)",
            "seed-mov-carlos-pago-1", 30,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-carlos-1",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 600.0, "moneda": "BOB", "bloques": 6},
        )
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 60,
            "Pago confirmado de 300,00 BOB (3 bloques de 100 BOB)",
            "seed-mov-carlos-pago-2", 20,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-carlos-2",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 300.0, "moneda": "BOB", "bloques": 3},
        )
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 200,
            "Pago confirmado de 1000,00 BOB (10 bloques de 100 BOB)",
            "seed-mov-carlos-pago-3", 10,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-carlos-3",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 1000.0, "moneda": "BOB", "bloques": 10},
        )
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 20,
            "Pago confirmado de 100,00 BOB (1 bloque de 100 BOB)",
            "seed-mov-carlos-pago-4", 4,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-carlos-4",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 100.0, "moneda": "BOB", "bloques": 1},
        )
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 10,
            "Asistencia a cita completada",
            "seed-mov-carlos-cita-1", 10,
            evento="CITA_COMPLETADA", id_evento="cita:seed-carlos-1",
            regla=regla_map["CITA_COMPLETADA"],
        )
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 50,
            "Adherencia mensual noviembre 2026 (cumplimiento 88%)",
            "seed-mov-carlos-adh-2026-11", 9,
            evento="ADHERENCIA_MENSUAL", id_evento="adherencia:2026-11",
            regla=regla_map["ADHERENCIA_MENSUAL"],
            datos={"mes": "2026-11", "cumplimiento": 88},
        )
        _seed_movimiento(
            cuenta_map["1111111"], "ACUMULACION", 50,
            "Adherencia mensual diciembre 2026 (cumplimiento 85%)",
            "seed-mov-carlos-adh-2026-12", 3,
            evento="ADHERENCIA_MENSUAL", id_evento="adherencia:2026-12",
            regla=regla_map["ADHERENCIA_MENSUAL"],
            datos={"mes": "2026-12", "cumplimiento": 85},
        )
        mov_canje_carlos = _seed_movimiento(
            cuenta_map["1111111"], "CANJE", -200,
            "Canje: Descuento en laboratorio 20% (cupon CPN-4B8D2F6H9J1K3L5M)",
            "seed-mov-carlos-canje-1", 8,
        )

        # Ana: pago + reverso compensatorio + nuevo pago + cita => saldo 70.
        mov_pago_ana_1 = _seed_movimiento(
            cuenta_map["2222222"], "ACUMULACION", 40,
            "Pago confirmado de 200,00 BOB (2 bloques de 100 BOB)",
            "seed-mov-ana-pago-1", 20,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-ana-1",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 200.0, "moneda": "BOB", "bloques": 2},
        )
        _seed_movimiento(
            cuenta_map["2222222"], "AJUSTE", -40,
            "Ajuste compensatorio: reverso del pago seed-ana-1",
            "seed-mov-ana-ajuste-1", 19,
            evento="PAGO_CONFIRMADO", id_evento="reverso:pago:seed-ana-1",
            original=mov_pago_ana_1,
            datos={"motivo": "PAGO_ANULADO", "original": "seed-mov-ana-pago-1"},
        )
        _seed_movimiento(
            cuenta_map["2222222"], "ACUMULACION", 60,
            "Pago confirmado de 300,00 BOB (3 bloques de 100 BOB)",
            "seed-mov-ana-pago-2", 8,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-ana-2",
            regla=regla_map["PAGO_CONFIRMADO"],
            datos={"monto": 300.0, "moneda": "BOB", "bloques": 3},
        )
        _seed_movimiento(
            cuenta_map["2222222"], "ACUMULACION", 10,
            "Asistencia a cita completada",
            "seed-mov-ana-cita-1", 8,
            evento="CITA_COMPLETADA", id_evento="cita:seed-ana-1",
            regla=regla_map["CITA_COMPLETADA"],
        )

        # Luis (clínica 2): acumulación aislada en su tenant.
        _seed_movimiento(
            cuenta_map["6666666"], "ACUMULACION", 40,
            "Pago confirmado de 200,00 BOB (2 bloques de 100 BOB)",
            "seed-mov-luis-pago-1", 14,
            evento="PAGO_CONFIRMADO", id_evento="pago:seed-luis-1",
            datos={"monto": 200.0, "moneda": "BOB", "bloques": 2},
        )

        def _seed_canje(paciente, cuenta, recompensa, cupon, clave, estado,
                        mov_canje, hace_dias, usado_hace_dias=None):
            canje = (
                db.query(Canje)
                .filter(
                    Canje.id_clinica == cuenta.id_clinica,
                    Canje.id_paciente == paciente.id_paciente,
                    Canje.idempotency_key == clave,
                )
                .first()
            )
            if canje:
                return canje
            canje = Canje(
                id_clinica=cuenta.id_clinica,
                id_paciente=paciente.id_paciente,
                id_cuenta=cuenta.id_cuenta,
                id_recompensa=recompensa.id_recompensa,
                codigo_cupon=cupon,
                puntos=recompensa.costo_puntos,
                recompensa_snapshot={
                    "codigo": recompensa.codigo,
                    "nombre": recompensa.nombre,
                    "costo_puntos": recompensa.costo_puntos,
                },
                estado=estado,
                fecha=hoy_crm - timedelta(days=hace_dias),
                vence_en=hoy_crm + timedelta(days=30),
                idempotency_key=clave,
                request_hash=hashlib.sha256(
                    f"seed:{cuenta.id_cuenta}:{recompensa.codigo}".encode()
                ).hexdigest(),
                id_movimiento_canje=mov_canje.id_movimiento,
                usado_en=hoy_crm - timedelta(days=usado_hace_dias) if usado_hace_dias is not None else None,
            )
            db.add(canje)
            if recompensa.stock is not None:
                recompensa.stock = max(0, recompensa.stock - 1)
            db.flush()
            return canje

        _seed_canje(
            paciente_map["8472910"], cuenta_map["8472910"],
            recompensa_map["FARM-15"], "CPN-7K4Q9M2X8T6R5N1P",
            "seed-canje-mateo-1", "ACTIVO", mov_canje_mateo, 5,
        )
        _seed_canje(
            paciente_map["1111111"], cuenta_map["1111111"],
            recompensa_map["DESC-LAB-20"], "CPN-4B8D2F6H9J1K3L5M",
            "seed-canje-carlos-1", "USADO", mov_canje_carlos, 8, usado_hace_dias=2,
        )

        def _recalcular_cuenta(cuenta):
            filas = (
                db.query(MovimientoPuntos.tipo, func.sum(MovimientoPuntos.puntos))
                .filter(MovimientoPuntos.id_cuenta == cuenta.id_cuenta)
                .group_by(MovimientoPuntos.tipo)
                .all()
            )
            por_tipo = {tipo: int(total or 0) for tipo, total in filas}
            saldo = sum(por_tipo.values())
            total = por_tipo.get("ACUMULACION", 0) + por_tipo.get("AJUSTE", 0)
            nivel = "ORO" if total >= 1500 else ("PLATA" if total >= 500 else "BRONCE")
            cambio = (
                cuenta.saldo != saldo
                or cuenta.total_acumulado != total
                or cuenta.nivel != nivel
            )
            cuenta.saldo = saldo
            cuenta.total_acumulado = total
            cuenta.nivel = nivel
            cuenta.fecha_actualizacion = hoy_crm
            return cambio

        for ci, cuenta in cuenta_map.items():
            if _recalcular_cuenta(cuenta):
                print(
                    f"  [=] Cuenta {ci}: saldo {cuenta.saldo} pts, "
                    f"total acumulado {cuenta.total_acumulado}, nivel {cuenta.nivel}"
                )

        db.add(Auditoria(
            id_clinica=1,
            id_usuario=admin_user.id_usuario,
            tabla_afectada="crm_recompensa",
            registro_id=recompensa_map["DESC-LAB-20"].id_recompensa,
            accion="CREATE",
            descripcion="Seed demo CU37: alta del catalogo de recompensas y cuentas de puntos",
            datos_anteriores={},
            datos_nuevos={},
            direccion_ip="190.186.20.45",
            fecha_hora=hoy_crm,
        ))
        db.flush()

        # -------------------------------------------------------------
        # 12. Segmentación y Campañas CRM (CU38)
        # -------------------------------------------------------------
        print("\n[12/12] Sembrando Segmentación y Campañas CRM (CU38)...")

        seg_vip = (
            db.query(Segmento)
            .filter(Segmento.id_clinica == 1, Segmento.nombre == "Pacientes VIP Cardiologia")
            .first()
        )
        if not seg_vip:
            seg_vip = Segmento(
                id_clinica=1,
                nombre="Pacientes VIP Cardiologia",
                tipo="ESTATICO",
                reglas={},
                estado="ACTIVO",
            )
            db.add(seg_vip)
            db.flush()
            print("  [+] Segmento estático 'Pacientes VIP Cardiologia' creado")
        else:
            seg_vip.tipo = "ESTATICO"
            seg_vip.estado = "ACTIVO"
            print("  [=] Segmento estático 'Pacientes VIP Cardiologia' verificado")

        reglas_dinamicas = {
            "condiciones": [
                {"campo": "frecuencia_12m", "operador": "gte", "valor": 2},
            ]
        }
        seg_din = (
            db.query(Segmento)
            .filter(Segmento.id_clinica == 1, Segmento.nombre == "Adherentes con 2 controles o mas")
            .first()
        )
        if not seg_din:
            seg_din = Segmento(
                id_clinica=1,
                nombre="Adherentes con 2 controles o mas",
                tipo="DINAMICO",
                reglas=reglas_dinamicas,
                estado="ACTIVO",
            )
            db.add(seg_din)
            db.flush()
            print("  [+] Segmento dinámico 'Adherentes con 2 controles o mas' creado")
        else:
            seg_din.tipo = "DINAMICO"
            seg_din.reglas = reglas_dinamicas
            seg_din.estado = "ACTIVO"
            print("  [=] Segmento dinámico 'Adherentes con 2 controles o mas' verificado")

        for seg, origen in ((seg_vip, "MANUAL"), (seg_din, "DINAMICO")):
            for ci in ("1111111", "8472910"):
                pac = paciente_map[ci]
                miembro = (
                    db.query(SegmentoPaciente)
                    .filter(
                        SegmentoPaciente.id_segmento == seg.id_segmento,
                        SegmentoPaciente.id_paciente == pac.id_paciente,
                    )
                    .first()
                )
                if not miembro:
                    db.add(SegmentoPaciente(
                        id_segmento=seg.id_segmento,
                        id_paciente=pac.id_paciente,
                        id_clinica=1,
                        origen=origen,
                        asignado_por=admin_user.id_usuario,
                    ))
        db.flush()
        print("  [=] Membresías: Carlos y Mateo en ambos segmentos (VIP manual, adherentes dinámico)")

        recalc = (
            db.query(SegmentoRecalculo)
            .filter(
                SegmentoRecalculo.id_segmento == seg_din.id_segmento,
                SegmentoRecalculo.generacion == 1,
            )
            .first()
        )
        if not recalc:
            db.add(SegmentoRecalculo(
                id_segmento=seg_din.id_segmento,
                id_clinica=1,
                generacion=1,
                reglas_snapshot=reglas_dinamicas,
                fecha_referencia=date.today(),
                estado="COMPLETADO",
                total=2,
                iniciado_en=hoy_crm - timedelta(hours=2),
                finalizado_en=hoy_crm - timedelta(hours=2) + timedelta(minutes=4),
            ))
            print("  [+] Recálculo generación 1 del segmento dinámico (COMPLETADO, 2 pacientes)")

        consents_seed = [
            ("1111111", "PUSH", True, None, None),
            ("1111111", "EMAIL", True, None, None),
            ("8472910", "PUSH", True, None, None),
            ("2222222", "PUSH", True, None, None),
            ("2222222", "SMS", False, 7, 2),  # otorgado hace 7d, revocado hace 2d
        ]
        cons_map = {}
        for ci, canal, otorgado, hace_otorg, hace_revo in consents_seed:
            pac = paciente_map[ci]
            cons = (
                db.query(Consentimiento)
                .filter(
                    Consentimiento.id_clinica == 1,
                    Consentimiento.id_paciente == pac.id_paciente,
                    Consentimiento.canal == canal,
                )
                .first()
            )
            if not cons:
                cons = Consentimiento(
                    id_clinica=1,
                    id_paciente=pac.id_paciente,
                    canal=canal,
                    origen="PANEL_ADMIN",
                    version_texto="v1.0-2026",
                    evidencia=f"seed:consentimiento:{ci}:{canal.lower()}",
                    actor=admin_user.id_usuario,
                )
                db.add(cons)
            cons.otorgado = otorgado
            cons.otorgado_en = hoy_crm - timedelta(days=hace_otorg or 30)
            cons.revocado_en = hoy_crm - timedelta(days=hace_revo) if hace_revo else None
            db.flush()
            cons_map[(ci, canal)] = cons
        print("  [=] Consentimientos: Carlos PUSH+EMAIL, Mateo PUSH, Ana PUSH, Ana SMS revocado")

        eventos_consent = [
            ("1111111", "PUSH", "OTORGADO", True, "seed-consent-carlos-push-otorgado", 40),
            ("1111111", "EMAIL", "OTORGADO", True, "seed-consent-carlos-email-otorgado", 40),
            ("8472910", "PUSH", "OTORGADO", True, "seed-consent-mateo-push-otorgado", 35),
            ("2222222", "PUSH", "OTORGADO", True, "seed-consent-ana-push-otorgado", 30),
            ("2222222", "SMS", "OTORGADO", True, "seed-consent-ana-sms-otorgado", 7),
            ("2222222", "SMS", "REVOCADO", False, "seed-consent-ana-sms-revocado", 2),
        ]
        nuevos_eventos = 0
        for ci, canal, accion, valor, clave, hace_dias in eventos_consent:
            existe = (
                db.query(ConsentimientoEvento)
                .filter(
                    ConsentimientoEvento.id_clinica == 1,
                    ConsentimientoEvento.idempotency_key == clave,
                )
                .first()
            )
            if existe:
                continue
            db.add(ConsentimientoEvento(
                id_clinica=1,
                id_paciente=paciente_map[ci].id_paciente,
                canal=canal,
                accion=accion,
                otorgado=valor,
                origen="PANEL_ADMIN",
                version_texto="v1.0-2026",
                evidencia=f"seed:{clave}",
                idempotency_key=clave,
                request_hash=hashlib.sha256(f"seed:{ci}:{canal}:{accion}".encode()).hexdigest(),
                fecha=hoy_crm - timedelta(days=hace_dias),
            ))
            nuevos_eventos += 1
        db.flush()
        if nuevos_eventos:
            print(f"  [+] {nuevos_eventos} eventos de consentimiento agregados al ledger")

        plantilla_puntos = (
            db.query(Plantilla)
            .filter(Plantilla.id_clinica == 1, Plantilla.nombre == "Beneficios por puntos")
            .first()
        )
        if not plantilla_puntos:
            plantilla_puntos = Plantilla(
                id_clinica=1,
                nombre="Beneficios por puntos",
                asunto="Tus puntos disponibles en {{clinica}}",
                cuerpo=(
                    "Hola {{nombre}}, tienes puntos disponibles en el programa de "
                    "fidelizacion de {{clinica}}. Tu nivel actual es {{nivel}} y puedes "
                    "canjear recompensas en {{enlace_institucional}}."
                ),
                variables=["nombre", "clinica", "nivel", "enlace_institucional"],
                estado="ACTIVA",
            )
            db.add(plantilla_puntos)
            db.flush()
            print("  [+] Plantilla 'Beneficios por puntos' creada")
        else:
            plantilla_puntos.asunto = "Tus puntos disponibles en {{clinica}}"
            plantilla_puntos.cuerpo = (
                "Hola {{nombre}}, tienes puntos disponibles en el programa de "
                "fidelizacion de {{clinica}}. Tu nivel actual es {{nivel}} y puedes "
                "canjear recompensas en {{enlace_institucional}}."
            )
            plantilla_puntos.variables = ["nombre", "clinica", "nivel", "enlace_institucional"]
            plantilla_puntos.estado = "ACTIVA"
            print("  [=] Plantilla 'Beneficios por puntos' verificada")

        plantilla_recordatorio = (
            db.query(Plantilla)
            .filter(Plantilla.id_clinica == 1, Plantilla.nombre == "Recordatorio de control preventivo")
            .first()
        )
        if not plantilla_recordatorio:
            plantilla_recordatorio = Plantilla(
                id_clinica=1,
                nombre="Recordatorio de control preventivo",
                asunto="Tu control en {{clinica}}",
                cuerpo=(
                    "Hola {{nombre}}, te esperamos en tu proximo control preventivo. "
                    "Puedes reprogramar tu cita en {{enlace_institucional}}."
                ),
                variables=["nombre", "clinica", "enlace_institucional"],
                estado="ACTIVA",
            )
            db.add(plantilla_recordatorio)
            db.flush()
            print("  [+] Plantilla 'Recordatorio de control preventivo' creada")
        else:
            plantilla_recordatorio.asunto = "Tu control en {{clinica}}"
            plantilla_recordatorio.cuerpo = (
                "Hola {{nombre}}, te esperamos en tu proximo control preventivo. "
                "Puedes reprogramar tu cita en {{enlace_institucional}}."
            )
            plantilla_recordatorio.variables = ["nombre", "clinica", "enlace_institucional"]
            plantilla_recordatorio.estado = "ACTIVA"
            print("  [=] Plantilla 'Recordatorio de control preventivo' verificada")

        campanias_seed = [
            ("Bienvenida al programa de puntos", seg_vip, plantilla_puntos, ["PUSH", "EMAIL"], "BORRADOR", None, None),
            ("Recordatorio de control preventivo diciembre", seg_din, plantilla_recordatorio, ["EMAIL"], "PROGRAMADA", 2, 9),
            ("Beneficios de diciembre", seg_vip, plantilla_puntos, ["PUSH"], "COMPLETADA_CON_ERRORES", -12, -2),
            ("Promocion de farmacia cancelada", seg_din, plantilla_recordatorio, ["EMAIL"], "CANCELADA", -20, -13),
        ]
        campania_map = {}
        for nombre, seg, plantilla, canales, estado, ini_d, fin_d in campanias_seed:
            camp = (
                db.query(Campania)
                .filter(Campania.id_clinica == 1, Campania.nombre == nombre)
                .first()
            )
            if not camp:
                camp = Campania(
                    id_clinica=1,
                    id_segmento=seg.id_segmento,
                    id_plantilla=plantilla.id_plantilla,
                    nombre=nombre,
                )
                db.add(camp)
            camp.canales = canales
            camp.estado = estado
            if ini_d is not None:
                camp.fecha_inicio = hoy_crm + timedelta(days=ini_d)
                camp.fecha_fin = hoy_crm + timedelta(days=fin_d)
            db.flush()
            campania_map[nombre] = camp
            print(f"  [+] Campaña '{nombre}' ({estado}) verificada")

        def _seed_envio(camp, seg, plantilla, ci, canal, clave, estado, intentos,
                        modo=None, proveedor=None, mensaje_id=None, resultado=None,
                        omitido=None, error=None, hace_dias_envio=None):
            existe = (
                db.query(Envio)
                .filter(Envio.id_clinica == 1, Envio.idempotency_key == clave)
                .first()
            )
            if existe:
                return existe
            cons = cons_map.get((ci, canal))
            envio = Envio(
                id_clinica=1,
                id_campania=camp.id_campania,
                id_paciente=paciente_map[ci].id_paciente,
                canal=canal,
                estado=estado,
                intentos=intentos,
                fecha_envio=hoy_crm - timedelta(days=hace_dias_envio) if hace_dias_envio is not None else None,
                resultado=resultado,
                ultimo_error=error,
                ultimo_reintentable=False,
                proximo_intento_en=None,
                proveedor=proveedor,
                modo_entrega=modo,
                mensaje_id=mensaje_id,
                motivo_omision=omitido,
                resolucion_snapshot={
                    "segmento_version": seg.version,
                    "consentimiento_version": cons.id_consentimiento if cons else None,
                    "plantilla_version": plantilla.version,
                },
                idempotency_key=clave,
            )
            db.add(envio)
            db.flush()
            return envio

        def _seed_intento(envio, numero, hace_horas, codigo, detalle=None,
                          mensaje_id=None, modo="SIMULADA", duracion_min=3):
            existe = (
                db.query(EnvioIntento)
                .filter(
                    EnvioIntento.id_envio == envio.id_envio,
                    EnvioIntento.numero == numero,
                )
                .first()
            )
            if existe:
                return existe
            db.add(EnvioIntento(
                id_envio=envio.id_envio,
                numero=numero,
                iniciado_en=hoy_crm - timedelta(hours=hace_horas),
                finalizado_en=hoy_crm - timedelta(hours=hace_horas) + timedelta(minutes=duracion_min),
                codigo_resultado=codigo,
                mensaje_id=mensaje_id,
                detalle=detalle,
                modo_entrega=modo,
            ))
            return None

        camp_beneficios = campania_map["Beneficios de diciembre"]
        envio_carlos = _seed_envio(
            camp_beneficios, seg_vip, plantilla_puntos, "1111111", "PUSH",
            "seed-envio-beneficios-carlos-push", "ENVIADO", 1,
            modo="REAL", proveedor="FCM", mensaje_id="seed-fcm-0001",
            resultado="ENTREGADO", hace_dias_envio=10,
        )
        _seed_intento(envio_carlos, 1, 240, "ENTREGADO",
                      mensaje_id="seed-fcm-0001", modo="REAL", duracion_min=1)
        envio_mateo = _seed_envio(
            camp_beneficios, seg_vip, plantilla_puntos, "8472910", "PUSH",
            "seed-envio-beneficios-mateo-push", "ENVIADO", 1,
            modo="SIMULADA", proveedor="WEBPUSH",
            resultado="SIMULADO_EN_CONSOLA", hace_dias_envio=10,
        )
        _seed_intento(envio_mateo, 1, 240, "SIMULADO_EN_CONSOLA",
                      detalle="Envio simulado en consola (proveedor WEBPUSH)", duracion_min=1)
        envio_ana = _seed_envio(
            camp_beneficios, seg_vip, plantilla_puntos, "2222222", "PUSH",
            "seed-envio-beneficios-ana-push", "FALLIDO", 2,
            modo="SIMULADA", proveedor="WEBPUSH", error="Timeout del proveedor de push",
            hace_dias_envio=10,
        )
        _seed_intento(envio_ana, 1, 239, "TIMEOUT_PROVEEDOR",
                      detalle="El proveedor no respondio dentro del tiempo limite", duracion_min=30)
        _seed_intento(envio_ana, 2, 238, "TIMEOUT_PROVEEDOR",
                      detalle="El proveedor no respondio dentro del tiempo limite", duracion_min=30)
        print("  [=] Envíos de 'Beneficios de diciembre': Carlos ENVIADO (REAL), Mateo ENVIADO (SIMULADA), Ana FALLIDO")

        camp_promo = campania_map["Promocion de farmacia cancelada"]
        envio_promo_carlos = _seed_envio(
            camp_promo, seg_din, plantilla_recordatorio, "1111111", "EMAIL",
            "seed-envio-promo-carlos-email", "OMITIDO", 0,
            omitido="CAMPANIA_CANCELADA",
        )
        print("  [=] Envío de 'Promocion de farmacia cancelada': Carlos OMITIDO por cancelación")

        db.add(Auditoria(
            id_clinica=1,
            id_usuario=admin_user.id_usuario,
            tabla_afectada="crm_campania",
            registro_id=camp_beneficios.id_campania,
            accion="CREATE",
            descripcion="Seed demo CU38: segmentos, consentimientos, plantillas y campanas con envios demo",
            datos_anteriores={},
            datos_nuevos={},
            direccion_ip="190.186.20.45",
            fecha_hora=hoy_crm,
        ))
        db.flush()

        db.commit()
        print("\n==================================================================")
        print("  SEMBRADO DE DATOS DEMO FINALIZADO CON ÉXITO                    ")
        print("==================================================================")

    except Exception as e:
        db.rollback()
        print(f"\n[!] ERROR EN EL SEMBRADO: {e}")
        raise e
    finally:
        db.close()


if __name__ == "__main__":
    seed_all()
