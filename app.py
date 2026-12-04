"""GymFlow - SaaS multi-tenant para la gestion de gimnasios.

Cada gimnasio (tenant) tiene sus propios usuarios, socios, planes, clases y
registros. Toda consulta SQL filtra por gym_id para garantizar el aislamiento.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from collections import OrderedDict
from contextlib import closing
from threading import Lock

import click
from datetime import datetime, timedelta
from functools import wraps

from database import (
    INTEGRITY_ERRORS,
    connect_postgres,
    connect_sqlite,
    validate_test_database_url,
)
from flask import (Flask, abort, current_app, flash, g, redirect,
                   jsonify, render_template, request, session, url_for)
from migrations import LATEST_VERSION, run_migrations
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/Santiago")
except Exception:  # pragma: no cover
    TZ = None

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,120}\.[^@\s]{2,}$")
PHONE_RE = re.compile(r"^[0-9+\- ]{0,20}$")
MAX_ATTEMPTS = 5
LOCK_SECONDS = 600
DUMMY_HASH = generate_password_hash(secrets.token_hex(8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS gyms(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
  contact_email TEXT NOT NULL DEFAULT '', opening_hours TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,
  email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','staff','member')),
  member_id INTEGER REFERENCES members(id) ON DELETE CASCADE,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plans(
  id INTEGER PRIMARY KEY,
  gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,
  name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price >= 0),
  duration_days INTEGER NOT NULL CHECK(duration_days > 0),
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  benefits TEXT NOT NULL DEFAULT '', services TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS members(
  id INTEGER PRIMARY KEY,
  gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,
  name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  plan_id INTEGER NOT NULL REFERENCES plans(id),
  start_date TEXT NOT NULL, end_date TEXT NOT NULL,
  consent_at TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS classes(
  id INTEGER PRIMARY KEY,
  gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,
  name TEXT NOT NULL, trainer TEXT NOT NULL, starts_at TEXT NOT NULL,
  capacity INTEGER NOT NULL CHECK(capacity BETWEEN 1 AND 200));
CREATE TABLE IF NOT EXISTS bookings(
  id INTEGER PRIMARY KEY,
  gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,
  class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  UNIQUE(class_id, member_id));
CREATE TABLE IF NOT EXISTS checkins(
  id INTEGER PRIMARY KEY,
  gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,
  member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  day TEXT NOT NULL, ts TEXT NOT NULL, UNIQUE(member_id, day));
CREATE INDEX IF NOT EXISTS ix_members_gym_name ON members(gym_id,name,id);
CREATE INDEX IF NOT EXISTS ix_checkins_gym_day_time ON checkins(gym_id,day,ts,id);
CREATE TABLE IF NOT EXISTS chatbot_catalogs(
  gym_id INTEGER PRIMARY KEY REFERENCES gyms(id) ON DELETE CASCADE,
  catalog TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, gym_id INTEGER, user_id INTEGER,
  action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL);
"""

# ---------------------------------------------------------------- utilidades
def now():
    return datetime.now(TZ) if TZ else datetime.utcnow()


def today():
    return now().date()


def clean(value, limit):
    """Normaliza texto de entrada: recorta espacios y limita el largo."""
    return " ".join((value or "").split())[:limit]


def read_legacy_faqs(path):
    with open(path, encoding="utf-8") as faq_file:
        content = faq_file.read()
    try:
        faqs = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RuntimeError("El archivo de preguntas del chatbot no contiene JSON válido.") from exc
    if not isinstance(faqs, list) or not faqs or len(faqs) > 40:
        raise RuntimeError("El archivo de preguntas del chatbot debe contener entre 1 y 40 elementos.")
    faq_ids = []
    for item in faqs:
        if (not isinstance(item, dict) or set(item) != {"id", "question", "answer"}
                or not all(isinstance(item[key], str) and item[key].strip()
                           for key in ("id", "question", "answer"))
                or len(item["id"]) > 50 or len(item["question"]) > 160
                or len(item["answer"]) > 1200):
            raise RuntimeError("El archivo de preguntas del chatbot tiene una estructura inválida.")
        faq_ids.append(item["id"])
    if len(set(faq_ids)) != len(faq_ids):
        raise RuntimeError("El archivo de preguntas del chatbot contiene identificadores duplicados.")
    return faqs


GENERAL_FAQS = (
    ("register-gym", "¿Cómo registro mi gimnasio en GymFlow?",
     "Selecciona Crear cuenta y completa los datos del gimnasio y del administrador."),
    ("find-gym", "¿Dónde consulto los datos de un gimnasio?",
     "Abre su perfil en el listado de gimnasios para consultar sus planes y datos públicos."),
)
GYM_FAQS = (
    ("plans", "¿Qué planes ofrecen y cuánto cuestan?", "Consulta los planes en el perfil público."),
    ("enrollment", "¿Cuánto cuesta la inscripción?", "Confirma el valor con el gimnasio."),
    ("hours", "¿Cuál es el horario de atención?", "Consulta el horario en el perfil del gimnasio."),
    ("personal-training", "¿Hay entrenamiento personalizado?", "Consulta la disponibilidad con el gimnasio."),
    ("location", "¿Dónde está ubicado el gimnasio?", "Consulta la dirección en su perfil público."),
    ("members", "¿Cómo registro o renuevo una membresía?", "Consulta las opciones con el gimnasio."),
    ("checkin", "¿Cómo funciona el check-in?", "El personal registra la asistencia de socios con membresía vigente."),
    ("classes", "¿Cómo reservo una clase?", "Consulta las clases del gimnasio y solicita una reserva al personal."),
    ("privacy", "¿Cómo se protegen mis datos?", "El acceso privado se restringe al gimnasio y según el rol."),
)


def read_chatbot_faqs(gym_id=None):
    if gym_id is not None:
        row = one("SELECT catalog FROM chatbot_catalogs WHERE gym_id=?", (gym_id,))
        if row is not None:
            return json.loads(row["catalog"])
    defaults = GENERAL_FAQS if gym_id is None else GYM_FAQS
    return [dict(id=key, question=question, answer=answer) for key, question, answer in defaults]


def write_chatbot_faqs(gym_id, faqs):
    db().execute(
        "INSERT INTO chatbot_catalogs(gym_id,catalog) VALUES(?,?) "
        "ON CONFLICT(gym_id) DO UPDATE SET catalog=excluded.catalog",
        (gym_id, json.dumps(faqs, ensure_ascii=False)))


def public_plans(gym_id):
    return many("SELECT id,name,price,duration_days,benefits,services FROM plans "
                "WHERE gym_id=? AND active=1 ORDER BY duration_days,id", (gym_id,))


def describe_plan(plan):
    price = f'{plan["price"]:,}'.replace(",", ".")
    return f'{plan["name"]}: ${price} CLP ({plan["duration_days"]} días)'


def public_chatbot_faqs(gym_id):
    faqs = read_chatbot_faqs(gym_id)
    if gym_id is None:
        return faqs
    plans = public_plans(gym_id)
    gym = one("SELECT opening_hours FROM gyms WHERE id=?", (gym_id,))
    catalog = "\n".join(describe_plan(plan) for plan in plans)
    unavailable = "Actualmente no hay planes disponibles."
    details = "\n".join(
        f'{describe_plan(plan)}. Beneficios: {plan["benefits"] or "Sin publicar"}. '
        f'Servicios: {plan["services"] or "Sin publicar"}.'
        for plan in plans)
    recommendations = (
        f'Menor precio: {describe_plan(min(plans, key=lambda plan: plan["price"]))}.\n'
        f'Menor duración: {describe_plan(plans[0])}.\n'
        f'Mayor duración: {describe_plan(plans[-1])}.'
        if plans else unavailable
    )
    answers = {
        "plans": ("¿Qué planes ofrecen y cuánto cuestan?", catalog or unavailable),
        "hours": ("¿Cuál es el horario de atención?",
                  gym["opening_hours"] or "El gimnasio aún no publica su horario de atención."),
        "plan-details": ("¿Qué beneficios y servicios incluye cada plan?", details or unavailable),
        "plan-recommendations": ("¿Qué plan me conviene por precio o duración?", recommendations),
    }
    updated = []
    for faq in faqs:
        if faq["id"] in answers:
            question, answer = answers.pop(faq["id"])
            updated.append(dict(id=faq["id"], question=question, answer=answer))
        else:
            updated.append(faq)
    updated.extend(dict(id=key, question=question, answer=answer)
                   for key, (question, answer) in answers.items())
    return updated


def password_error(pw):
    if len(pw) < 10:
        return "La contraseña debe tener al menos 10 caracteres."
    if not (re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)):
        return "La contraseña debe combinar letras y números."
    return None


def db():
    if "db" not in g:
        if current_app.config.get("DATABASE_URL"):
            g.db = connect_postgres(current_app.config["DATABASE_URL"])
        else:
            g.db = connect_sqlite(current_app.config["DATABASE"])
    return g.db


def atomic():
    return db().transaction()


def insert_id(statement, args=()):
    cursor = db().execute(statement.rstrip().rstrip(";") + " RETURNING id", args)
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("La inserción no devolvió un identificador.")
    return row["id"]


def one(sql, args=()):
    return db().execute(sql, args).fetchone()


def many(sql, args=()):
    return db().execute(sql, args).fetchall()


def run(sql, args=()):
    cur = db().execute(sql, args)
    db().commit()
    return cur


def audit(action, detail="", gym_id=None, user_id=None, *, commit=True):
    if g.get("user") is not None:
        gym_id = gym_id or g.user["gym_id"]
        user_id = user_id or g.user["id"]
    execute = run if commit else db().execute
    execute("INSERT INTO audit_log(gym_id,user_id,action,detail,ip,ts) VALUES(?,?,?,?,?,?)",
        (gym_id, user_id, action, detail[:200], request.remote_addr or "",
         now().strftime("%Y-%m-%d %H:%M:%S")))


def login_required(f):
    @wraps(f)
    def wrapper(*a, **k):
        if g.user is None:
            return redirect(url_for("login"))
        if g.user["role"] == "member":
            return redirect(url_for("member_portal"))
        return f(*a, **k)
    return wrapper


def member_required(f):
    @wraps(f)
    def wrapper(*a, **k):
        if g.user is None:
            return redirect(url_for("login"))
        if g.user["role"] != "member":
            abort(403)
        return f(*a, **k)
    return wrapper


def admin_required(f):
    @wraps(f)
    def wrapper(*a, **k):
        if g.user is None:
            return redirect(url_for("login"))
        if g.user["role"] != "admin":
            abort(403)
        return f(*a, **k)
    return wrapper


def get_member(member_id):
    """Busca un socio SOLO dentro del gimnasio del usuario (aislamiento)."""
    m = one("SELECT * FROM members WHERE id=? AND gym_id=?", (member_id, g.user["gym_id"]))
    if m is None:
        abort(404)
    return m


def get_plan(plan_id):
    return one("SELECT * FROM plans WHERE id=? AND gym_id=?", (plan_id, g.user["gym_id"]))


def login_user(user):
    session.clear()
    session["uid"] = user["id"]
    session["account"] = hashlib.sha256(user["password_hash"].encode()).hexdigest()
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = True


# ------------------------------------------------------------------ fabrica
def create_app(config=None):
    app = Flask(__name__)
    secret = os.environ.get("SECRET_KEY")
    if not secret and os.environ.get("FORCE_HTTPS") == "1":
        # En produccion una clave aleatoria por proceso rompe las sesiones
        # (cada worker de gunicorn tendria una distinta): se exige definirla.
        raise RuntimeError("Define la variable de entorno SECRET_KEY en produccion.")
    app.config.update(
        SECRET_KEY=secret or secrets.token_hex(32),
        DATABASE_URL=os.environ.get("DATABASE_URL"),
        MIGRATION_DATABASE_URL=os.environ.get("MIGRATION_DATABASE_URL"),
        DATABASE=os.environ.get("DATABASE_PATH",
                                os.path.join(app.instance_path, "gymflow.db")),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("FORCE_HTTPS", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if config:
        app.config.update(config)
    if app.config["TESTING"]:
        test_url = os.environ.get("TEST_DATABASE_URL")
        if config and config.get("DATABASE_URL") not in (None, test_url):
            raise RuntimeError("Las pruebas solo pueden usar TEST_DATABASE_URL.")
        if config and "DATABASE" in config:
            app.config["DATABASE_URL"] = None
        else:
            if not test_url:
                raise RuntimeError(
                    "Las pruebas requieren DATABASE aislada o TEST_DATABASE_URL.")
            validate_test_database_url(test_url, os.environ.get("DATABASE_URL"))
            app.config["DATABASE_URL"] = test_url
    if app.config["DATABASE_URL"] is not None and not app.config["DATABASE_URL"].strip():
        raise RuntimeError("DATABASE_URL está definida pero vacía.")
    if os.environ.get("TRUST_PROXY") == "1":
        # Detras del proxy del proveedor (Render) la IP real del cliente viene en
        # X-Forwarded-For; solo se confia en ella cuando se activa explicitamente.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    if not app.config["DATABASE_URL"]:
        os.makedirs(os.path.dirname(app.config["DATABASE"]) or ".", exist_ok=True)
        with closing(sqlite3.connect(app.config["DATABASE"])) as con:
            with con:
                con.executescript(SCHEMA)
                con.execute("BEGIN IMMEDIATE")
                gym_columns = {row[1] for row in con.execute("PRAGMA table_info(gyms)")}
                for name in ("description", "address", "phone", "contact_email", "opening_hours"):
                    if name not in gym_columns:
                        con.execute(f"ALTER TABLE gyms ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
                plan_columns = {row[1] for row in con.execute("PRAGMA table_info(plans)")}
                for name, definition in (
                    ("active", "INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))"),
                    ("benefits", "TEXT NOT NULL DEFAULT ''"),
                    ("services", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in plan_columns:
                        con.execute(f"ALTER TABLE plans ADD COLUMN {name} {definition}")
                user_schema = con.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
                user_columns = {row[1] for row in con.execute("PRAGMA table_info(users)")}
                if "'member'" not in user_schema or "member_id" not in user_columns:
                    con.execute(
                        "CREATE TABLE users_new("
                        "id INTEGER PRIMARY KEY,"
                        "gym_id INTEGER NOT NULL REFERENCES gyms(id) ON DELETE CASCADE,"
                        "email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,"
                        "role TEXT NOT NULL CHECK(role IN ('admin','staff','member')),"
                        "member_id INTEGER REFERENCES members(id) ON DELETE CASCADE,"
                        "failed_attempts INTEGER NOT NULL DEFAULT 0,"
                        "locked_until REAL NOT NULL DEFAULT 0,created_at TEXT NOT NULL)")
                    con.execute(
                        "INSERT INTO users_new(id,gym_id,email,password_hash,role,failed_attempts,"
                        "locked_until,created_at) "
                        "SELECT id,gym_id,email,password_hash,role,failed_attempts,locked_until,created_at "
                        "FROM users")
                    con.execute("DROP TABLE users")
                    con.execute("ALTER TABLE users_new RENAME TO users")

    @app.cli.command("db-upgrade")
    @click.option("--allow-remote", is_flag=True)
    def db_upgrade(allow_remote):
        database_url = app.config["MIGRATION_DATABASE_URL"] or app.config["DATABASE_URL"]
        if not database_url:
            raise click.ClickException(
                "Define MIGRATION_DATABASE_URL con un usuario de migraciones autorizado.")
        try:
            versions = run_migrations(database_url, allow_remote=allow_remote)
        except (RuntimeError, OSError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Migraciones aplicadas: {', '.join(map(str, versions)) or 'sin cambios'}.")

    @app.before_request
    def load_user_and_check_csrf():
        g.user = None
        uid = session.get("uid")
        if uid:
            db().set_context(user_id=uid)
            user = one("SELECT id,gym_id,email,role,member_id,password_hash FROM users WHERE id=?", (uid,))
            if user and secrets.compare_digest(
                    session.get("account", ""), hashlib.sha256(user["password_hash"].encode()).hexdigest()):
                g.user = dict(user)
                del g.user["password_hash"]
                db().set_context(gym_id=user["gym_id"], user_id=user["id"])
            else:
                session.clear()
                db().set_context()
        if request.method == "POST":
            expected = session.get("csrf", "")
            sent = request.form.get("csrf_token", "")
            if not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
                abort(400)

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @app.context_processor
    def inject():
        def csrf_token():
            if "csrf" not in session:
                session["csrf"] = secrets.token_urlsafe(32)
            return session["csrf"]
        return dict(csrf_token=csrf_token, today=today().isoformat())

    @app.after_request
    def security_headers(resp):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if g.get("user") is not None or request.endpoint in {"index", "public_gym", "register", "chatbot_faq_api"}:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    for code, msg in ((400, "Solicitud inválida o sesión expirada. Vuelve a intentarlo."),
                      (403, "No tienes permiso para acceder a esta sección."),
                      (404, "No encontramos lo que buscas."),
                      (413, "La solicitud es demasiado grande."),
                      (500, "Ocurrió un error interno. Intenta nuevamente.")):
        app.register_error_handler(
            code, lambda e, c=code, m=msg: (render_template("error.html", code=c, message=m), c))

    # --------------------------------------------------------- autenticacion
    @app.get("/")
    def index():
        if g.user:
            return redirect(url_for("member_portal" if g.user["role"] == "member" else "dashboard"))
        gyms = many("SELECT id,name,description,address FROM gyms ORDER BY name,id")
        selected_id = request.args.get("gym_id", type=int)
        gym = next((gym for gym in gyms if gym["id"] == selected_id), None)
        if selected_id is not None and gym is None:
            abort(404)
        gym = gym or (gyms[0] if gyms else None)
        return render_template("guest_home.html", gyms=gyms, gym=gym,
                               plans=public_plans(gym["id"]) if gym else [])

    @app.get("/gyms/<int:gym_id>")
    def public_gym(gym_id):
        gym = one("SELECT id,name,description,address,phone,contact_email,opening_hours "
                  "FROM gyms WHERE id=?", (gym_id,))
        if gym is None:
            abort(404)
        plans = public_plans(gym_id)
        classes = many(
            "SELECT name,trainer,starts_at,capacity FROM classes "
            "WHERE gym_id=? AND starts_at>=? ORDER BY starts_at LIMIT 20",
            (gym_id, now().strftime("%Y-%m-%d %H:%M")))
        return render_template("public_gym.html", gym=gym, plans=plans, classes=classes)

    @app.get("/health")
    def health():
        if app.config["DATABASE_URL"]:
            version = one("SELECT MAX(version) AS version FROM schema_migrations")
            if version is None or version["version"] != LATEST_VERSION:
                return {"status": "error", "reason": "migration_required"}, 503
        else:
            one("SELECT 1")
        return {"status": "ok"}

    @app.cli.command("import-chatbot-faqs")
    @click.argument("source", type=click.Path(exists=True, dir_okay=False))
    @click.option("--gym-id", required=True, type=int)
    def import_chatbot_faqs(source, gym_id):
        """Importa un catálogo revisado a un gimnasio identificado."""
        try:
            faqs = read_legacy_faqs(source)
        except (RuntimeError, OSError, UnicodeError) as exc:
            raise click.ClickException(str(exc)) from exc
        db().set_context(gym_id=gym_id)
        with atomic():
            db().lock_row("gyms", gym_id, gym_id)
            if one("SELECT 1 FROM gyms WHERE id=?", (gym_id,)) is None:
                raise click.ClickException("El gimnasio no existe.")
            if one("SELECT 1 FROM chatbot_catalogs WHERE gym_id=?", (gym_id,)):
                raise click.ClickException("El gimnasio ya tiene un catálogo guardado.")
            write_chatbot_faqs(gym_id, faqs)
        click.echo(f"Se importaron {len(faqs)} preguntas para el gimnasio {gym_id}.")

    chat_requests = OrderedDict()
    chat_requests_lock = Lock()

    @app.get("/api/chatbot/faqs", defaults={"gym_id": None})
    @app.get("/gyms/<int:gym_id>/api/chatbot/faqs")
    def chatbot_faq_api(gym_id):
        if not g.user:
            address = request.remote_addr
            with chat_requests_lock:
                timestamp = time.monotonic()
                while chat_requests and next(iter(chat_requests.values()))[0] <= timestamp - 60:
                    chat_requests.popitem(last=False)
                started, count = chat_requests.get(address, (timestamp, 0))
                if count >= 30:
                    return jsonify(error="Espera un momento antes de volver a consultar."), 429, {
                        "Retry-After": str(max(1, 60 - int(timestamp - started)))}
                chat_requests[address] = (started, count + 1)
                if len(chat_requests) > 4096:
                    chat_requests.popitem(last=False)
        if gym_id is None and g.user:
            gym_id = g.user["gym_id"]
        elif gym_id is not None and one("SELECT 1 FROM gyms WHERE id=?", (gym_id,)) is None:
            abort(404)
        directory = request.args.get("directory") == "1"
        gyms = many("SELECT id,name FROM gyms ORDER BY name,id") if directory else []
        if gym_id is None and gyms:
            gym_id = gyms[0]["id"]
        faqs = public_chatbot_faqs(gym_id)
        version = hashlib.sha256(json.dumps(faqs, ensure_ascii=False).encode("utf-8")).hexdigest()
        payload = dict(faqs=faqs, version=version)
        if directory:
            payload["gyms"] = [
                dict(id=gym["id"], name=gym["name"],
                     faq_url=url_for("chatbot_faq_api", gym_id=gym["id"]))
                for gym in gyms
            ]
            payload["gym_id"] = gym_id
        return jsonify(payload)

    @app.get("/chatbot/faqs")
    @admin_required
    def chatbot_faqs():
        return render_template("chatbot_faqs.html", faqs=read_chatbot_faqs(g.user["gym_id"]))

    def save_faq(action, faq_id=None):
        if action != "delete":
            question = " ".join(request.form.get("question", "").split())
            answer = " ".join(request.form.get("answer", "").split())
            if not question or len(question) > 160 or not answer or len(answer) > 1200:
                flash("Ingresa una pregunta (máx. 160 caracteres) y una respuesta (máx. 1200).", "error")
                return redirect(url_for("chatbot_faqs"))
        gym_id = g.user["gym_id"]
        with atomic():
            db().lock_row("gyms", gym_id, gym_id)
            faqs = read_chatbot_faqs(gym_id)
            faq = next((item for item in faqs if item["id"] == faq_id), None)
            if action == "add":
                if len(faqs) >= 40:
                    flash("El catálogo admite hasta 40 preguntas.", "error")
                    return redirect(url_for("chatbot_faqs"))
                faq = dict(id=secrets.token_urlsafe(9), question=question, answer=answer)
                faqs.append(faq)
            elif faq is None:
                abort(404)
            elif action == "delete":
                if len(faqs) == 1:
                    flash("El catálogo debe conservar al menos una pregunta.", "error")
                    return redirect(url_for("chatbot_faqs"))
                faqs.remove(faq)
            else:
                faq.update(question=question, answer=answer)
            write_chatbot_faqs(gym_id, faqs)
            audit(f"chatbot_faq_{action}", f"pregunta pública: {faq['id']}", commit=False)
        flash("Catálogo público actualizado.", "ok")
        return redirect(url_for("chatbot_faqs"))

    @app.post("/chatbot/faqs/add")
    @admin_required
    def chatbot_faq_add():
        return save_faq("add")

    @app.post("/chatbot/faqs/<faq_id>/update")
    @admin_required
    def chatbot_faq_update(faq_id):
        return save_faq("update", faq_id)

    @app.post("/chatbot/faqs/<faq_id>/delete")
    @admin_required
    def chatbot_faq_delete(faq_id):
        return save_faq("delete", faq_id)

    @app.route("/gym/profile", methods=["GET", "POST"])
    @admin_required
    def gym_profile():
        gid = g.user["gym_id"]
        if request.method == "POST":
            description = clean(request.form.get("description"), 1200)
            address = clean(request.form.get("address"), 160)
            phone = clean(request.form.get("phone"), 20)
            contact_email = clean(request.form.get("contact_email"), 120).lower()
            opening_hours = clean(request.form.get("opening_hours"), 200)
            error = None
            if not PHONE_RE.match(phone):
                error = "El teléfono solo puede tener números, +, - y espacios."
            elif contact_email and not EMAIL_RE.match(contact_email):
                error = "Ingresa un correo de contacto válido."
            if error:
                flash(error, "error")
            else:
                run("UPDATE gyms SET description=?,address=?,phone=?,contact_email=?,opening_hours=? "
                    "WHERE id=?",
                    (description, address, phone, contact_email, opening_hours, gid))
                audit("gym_profile_update", "perfil público actualizado")
                flash("Datos públicos del gimnasio actualizados.", "ok")
                return redirect(url_for("gym_profile"))
        gym = one("SELECT name,description,address,phone,contact_email,opening_hours "
                  "FROM gyms WHERE id=?", (gid,))
        return render_template("gym_profile.html", gym=gym)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        account_type = request.form.get("account_type", request.args.get("role", "owner"))
        if request.method == "GET" and account_type not in ("owner", "member"):
            account_type = "owner"
        gyms = many(
            "SELECT g.id,g.name,p.id AS plan_id,p.name AS plan_name,p.price,p.duration_days "
            "FROM gyms g JOIN plans p ON p.gym_id=g.id WHERE p.active=1 "
            "ORDER BY g.name,p.duration_days,p.id")
        if request.method == "POST":
            gym = clean(request.form.get("gym_name"), 80)
            email = clean(request.form.get("email"), 120).lower()
            pw = request.form.get("password", "")[:200]
            error = None
            if account_type not in ("owner", "member"):
                error = "Selecciona un tipo de cuenta válido."
            elif account_type == "owner" and len(gym) < 2:
                error = "Ingresa el nombre del gimnasio."
            elif not EMAIL_RE.match(email):
                error = "Ingresa un correo válido."
            elif pw != request.form.get("confirm", ""):
                error = "Las contraseñas no coinciden."
            else:
                error = password_error(pw)
            selected_plan = None
            member_name = clean(request.form.get("name"), 80)
            if not error and account_type == "member":
                selected_plan = one(
                    "SELECT p.id,p.gym_id,p.duration_days,g.name AS gym_name "
                    "FROM plans p JOIN gyms g ON g.id=p.gym_id WHERE p.id=? AND p.active=1",
                    (request.form.get("plan_id", type=int),))
                if len(member_name) < 2:
                    error = "Ingresa tu nombre."
                elif selected_plan is None:
                    error = "Selecciona un gimnasio y un plan disponibles."
                elif not request.form.get("consent"):
                    error = "Debes aceptar el tratamiento de tus datos para inscribirte."
            if not error:
                db().set_context(
                    gym_id=selected_plan["gym_id"] if selected_plan else None,
                    login_email=email,
                )
            if not error and one("SELECT 1 FROM users WHERE email=?", (email,)):
                error = "No se pudo crear la cuenta con esos datos."
            if error:
                flash(error, "error")
                return render_template(
                    "register.html", gym_name=gym, email=email, account_type=account_type,
                    gyms=gyms, selected_gym_id=request.form.get("gym_id", type=int),
                    selected_plan_id=request.form.get("plan_id", type=int),
                    member_name=member_name), 400
            ts = now().strftime("%Y-%m-%d %H:%M:%S")
            password_hash = generate_password_hash(pw)
            try:
                with atomic():
                    if account_type == "owner":
                        gym_id = insert_id(
                            "INSERT INTO gyms(name,created_at) VALUES(?,?)", (gym, ts))
                        db().set_context(gym_id=gym_id, login_email=email)
                        uid = insert_id(
                            "INSERT INTO users(gym_id,email,password_hash,role,created_at) "
                            "VALUES(?,?,?,?,?)",
                            (gym_id, email, password_hash, "admin", ts))
                        for n, p, d in (("Mensual", 30000, 30), ("Trimestral", 80000, 90),
                                        ("Anual", 280000, 365)):
                            db().execute("INSERT INTO plans(gym_id,name,price,duration_days) VALUES(?,?,?,?)",
                                (gym_id, n, p, d))
                        audit("register", f"gimnasio '{gym}' creado", gym_id=gym_id, user_id=uid, commit=False)
                    else:
                        gym_id = selected_plan["gym_id"]
                        db().set_context(gym_id=gym_id, login_email=email)
                        db().lock_row("plans", selected_plan["id"], gym_id)
                        available_plan = one(
                            "SELECT duration_days FROM plans WHERE id=? AND gym_id=? AND active=1",
                            (selected_plan["id"], gym_id))
                        if available_plan is None:
                            flash("El plan ya no está disponible. Elige otro.", "error")
                            return redirect(url_for("register", role="member", gym_id=gym_id))
                        start = today()
                        end = start + timedelta(days=available_plan["duration_days"])
                        member_id = insert_id(
                            "INSERT INTO members(gym_id,name,email,plan_id,start_date,end_date,consent_at,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (gym_id, member_name, email, selected_plan["id"], start.isoformat(),
                             end.isoformat(), ts, ts))
                        uid = insert_id(
                            "INSERT INTO users(gym_id,email,password_hash,role,member_id,created_at) "
                            "VALUES(?,?,?,?,?,?)",
                            (gym_id, email, password_hash, "member", member_id, ts))
                        audit("member_enroll", f"socio #{member_id}", gym_id=gym_id, user_id=uid, commit=False)
            except INTEGRITY_ERRORS:
                flash("No se pudo crear la cuenta con esos datos.", "error")
                return render_template(
                    "register.html", gym_name=gym, email=email, account_type=account_type,
                    gyms=gyms, selected_gym_id=None,
                    selected_plan_id=request.form.get("plan_id", type=int),
                    member_name=member_name), 400
            login_user({"id": uid, "password_hash": password_hash})
            flash("¡Inscripción completada! Ya puedes consultar los datos de tu membresía.", "ok")
            return redirect(url_for("member_portal" if account_type == "member" else "dashboard"))
        selected_gym_id = request.args.get("gym_id", type=int)
        requested_plan_id = request.args.get("plan_id", type=int)
        selected_plan_id = next(
            (plan["plan_id"] for plan in gyms if plan["id"] == selected_gym_id
             and (requested_plan_id is None or plan["plan_id"] == requested_plan_id)), None)
        if requested_plan_id is not None and selected_plan_id is None:
            flash("El plan ya no está disponible. Elige otro.", "error")
        return render_template("register.html", gym_name="", email="", account_type=account_type,
                               gyms=gyms, selected_gym_id=selected_gym_id,
                               selected_plan_id=selected_plan_id, member_name="")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = clean(request.form.get("email"), 120).lower()
            pw = request.form.get("password", "")[:200]
            db().set_context(login_email=email)
            user = one("SELECT * FROM users WHERE email=?", (email,))
            if user:
                db().set_context(
                    gym_id=user["gym_id"], user_id=user["id"], login_email=email)
                if user["locked_until"] > time.time():
                    audit("login_locked", email, gym_id=user["gym_id"], user_id=user["id"])
                    flash("Cuenta bloqueada temporalmente por intentos fallidos. Intenta más tarde.", "error")
                    return render_template("login.html"), 429
                checked_hash = user["password_hash"]
                valid = check_password_hash(checked_hash, pw)
                with atomic():
                    db().lock_row("users", user["id"], user["gym_id"])
                    user = one("SELECT * FROM users WHERE id=? AND email=?", (user["id"], email))
                    if user:
                        timestamp = time.time()
                        if user["locked_until"] > timestamp:
                            audit("login_locked", email, gym_id=user["gym_id"],
                                  user_id=user["id"], commit=False)
                            flash("Cuenta bloqueada temporalmente por intentos fallidos. Intenta más tarde.",
                                  "error")
                            return render_template("login.html"), 429
                        if valid and secrets.compare_digest(user["password_hash"], checked_hash):
                            db().execute("UPDATE users SET failed_attempts=0, locked_until=0 WHERE id=?",
                                         (user["id"],))
                            audit("login_ok", "", gym_id=user["gym_id"], user_id=user["id"],
                                  commit=False)
                        else:
                            valid = False
                            attempts = user["failed_attempts"] + 1
                            locked = timestamp + LOCK_SECONDS if attempts >= MAX_ATTEMPTS else 0
                            db().execute("UPDATE users SET failed_attempts=?, locked_until=? WHERE id=?",
                                         (0 if locked else attempts, locked, user["id"]))
                            audit("login_fail", email, gym_id=user["gym_id"], user_id=user["id"],
                                  commit=False)
                if user and valid:
                    login_user(user)
                    return redirect(url_for("member_portal" if user["role"] == "member" else "dashboard"))
            else:
                check_password_hash(DUMMY_HASH, pw)
            flash("Correo o contraseña incorrectos.", "error")
            return render_template("login.html"), 401
        return render_template("login.html")

    @app.get("/my-gym")
    @member_required
    def member_portal():
        member = one(
            "SELECT m.name,m.email,m.start_date,m.end_date,p.name AS plan_name,"
            "p.price,p.duration_days,g.id AS gym_id,g.name AS gym_name "
            "FROM members m JOIN plans p ON p.id=m.plan_id "
            "JOIN gyms g ON g.id=m.gym_id "
            "WHERE m.id=? AND m.gym_id=?",
            (g.user["member_id"], g.user["gym_id"]))
        if member is None:
            abort(404)
        classes = many(
            "SELECT name,trainer,starts_at,capacity FROM classes "
            "WHERE gym_id=? AND starts_at>=? ORDER BY starts_at LIMIT 10",
            (g.user["gym_id"], now().strftime("%Y-%m-%d %H:%M")))
        return render_template("member_portal.html", member=member, classes=classes)

    @app.post("/logout")
    def logout():
        if g.user:
            audit("logout")
        session.clear()
        return redirect(url_for("index"))

    # ------------------------------------------------------------- dashboard
    @app.get("/dashboard")
    @login_required
    def dashboard():
        gid, t = g.user["gym_id"], today()
        ts = t.isoformat()
        stats = {
            "active": one("SELECT COUNT(*) c FROM members WHERE gym_id=? AND end_date>=?", (gid, ts))["c"],
            "expired": one("SELECT COUNT(*) c FROM members WHERE gym_id=? AND end_date<?", (gid, ts))["c"],
            "today": one("SELECT COUNT(*) c FROM checkins WHERE gym_id=? AND day=?", (gid, ts))["c"],
        }
        since = (t - timedelta(days=6)).isoformat()
        rows = {r["day"]: r["c"] for r in many(
            "SELECT day, COUNT(*) c FROM checkins WHERE gym_id=? AND day>=? GROUP BY day", (gid, since))}
        week = [((t - timedelta(days=i)).isoformat(), rows.get((t - timedelta(days=i)).isoformat(), 0))
                for i in range(6, -1, -1)]
        soon = many("SELECT id,name,end_date FROM members WHERE gym_id=? AND end_date BETWEEN ? AND ? "
                    "ORDER BY end_date LIMIT 8", (gid, ts, (t + timedelta(days=7)).isoformat()))
        classes = many(
            "SELECT c.*, (SELECT COUNT(*) FROM bookings b WHERE b.class_id=c.id) AS booked "
            "FROM classes c WHERE c.gym_id=? AND c.starts_at>=? ORDER BY c.starts_at LIMIT 5",
            (gid, now().strftime("%Y-%m-%d %H:%M")))
        gym = one("SELECT name FROM gyms WHERE id=?", (gid,))
        return render_template("dashboard.html", stats=stats, week=week, soon=soon,
                               classes=classes, gym=gym, max_week=max([c for _, c in week] + [1]))

    # ---------------------------------------------------------------- socios
    def read_member_form():
        name = clean(request.form.get("name"), 80)
        email = clean(request.form.get("email"), 120).lower()
        phone = clean(request.form.get("phone"), 20)
        if len(name) < 2:
            return None, "Ingresa el nombre del socio."
        if not EMAIL_RE.match(email):
            return None, "Ingresa un correo válido."
        if not PHONE_RE.match(phone):
            return None, "El teléfono solo puede tener números, +, - y espacios."
        return (name, email, phone), None

    @app.route("/members", methods=["GET", "POST"])
    @login_required
    def members():
        gid = g.user["gym_id"]
        plans = many("SELECT * FROM plans WHERE gym_id=? AND active=1 ORDER BY duration_days", (gid,))
        if request.method == "POST":
            data, error = read_member_form()
            plan = get_plan(request.form.get("plan_id", type=int))
            if not error and (plan is None or not plan["active"]):
                error = "Selecciona un plan válido."
            if not error and not request.form.get("consent"):
                error = "Debes confirmar el consentimiento del socio para tratar sus datos."
            if error:
                flash(error, "error")
            else:
                start = today()
                end = start + timedelta(days=plan["duration_days"])
                stamp = now().strftime("%Y-%m-%d %H:%M:%S")
                mid = insert_id(
                    "INSERT INTO members(gym_id,name,email,phone,plan_id,start_date,end_date,"
                    "consent_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (gid, *data, plan["id"], start.isoformat(), end.isoformat(),
                     stamp, stamp))
                audit("member_create", f"socio #{mid}")
                flash("Socio registrado.", "ok")
                return redirect(url_for("members"))
        q = clean(request.args.get("q"), 60)
        status = request.args.get("status", "")
        sql = ("SELECT m.*, p.name AS plan_name FROM members m JOIN plans p ON p.id=m.plan_id "
               "WHERE m.gym_id=?")
        args = [gid]
        if q:
            sql += " AND (m.name LIKE ? OR m.email LIKE ?)"
            args += [f"%{q}%", f"%{q}%"]
        if status == "active":
            sql += " AND m.end_date>=?"
            args.append(today().isoformat())
        elif status == "expired":
            sql += " AND m.end_date<?"
            args.append(today().isoformat())
        rows = many(sql + " ORDER BY m.name LIMIT 200", args)
        return render_template("members.html", rows=rows, plans=plans, q=q, status=status)

    @app.route("/members/<int:member_id>", methods=["GET", "POST"])
    @login_required
    def member_detail(member_id):
        m = get_member(member_id)
        if request.method == "POST":
            data, error = read_member_form()
            if error:
                flash(error, "error")
            else:
                run("UPDATE members SET name=?, email=?, phone=? WHERE id=? AND gym_id=?",
                    (*data, m["id"], g.user["gym_id"]))
                audit("member_update", f"socio #{m['id']}")
                flash("Datos actualizados.", "ok")
                return redirect(url_for("member_detail", member_id=m["id"]))
        plans = many("SELECT * FROM plans WHERE gym_id=? AND active=1 ORDER BY duration_days", (g.user["gym_id"],))
        plan = one("SELECT name FROM plans WHERE id=?", (m["plan_id"],))
        visits = many("SELECT day FROM checkins WHERE member_id=? AND gym_id=? ORDER BY day DESC LIMIT 10",
                      (m["id"], g.user["gym_id"]))
        return render_template("member_detail.html", m=m, plans=plans, plan=plan, visits=visits)

    @app.post("/members/<int:member_id>/renew")
    @login_required
    def member_renew(member_id):
        with atomic():
            db().lock_row("members", member_id, g.user["gym_id"])
            m = get_member(member_id)
            plan = get_plan(request.form.get("plan_id", type=int))
            if plan is None or not plan["active"]:
                flash("Selecciona un plan válido.", "error")
            else:
                base = max(today(), datetime.strptime(m["end_date"], "%Y-%m-%d").date())
                new_end = base + timedelta(days=plan["duration_days"])
                db().execute("UPDATE members SET plan_id=?, end_date=? WHERE id=? AND gym_id=?",
                             (plan["id"], new_end.isoformat(), m["id"], g.user["gym_id"]))
                audit("member_renew", f"socio #{m['id']} hasta {new_end}", commit=False)
                flash(f"Membresía renovada hasta {new_end.isoformat()}.", "ok")
        return redirect(url_for("member_detail", member_id=m["id"]))

    @app.post("/members/<int:member_id>/delete")
    @admin_required
    def member_delete(member_id):
        m = get_member(member_id)
        run("DELETE FROM members WHERE id=? AND gym_id=?", (m["id"], g.user["gym_id"]))
        audit("member_delete", f"socio #{m['id']} eliminado (derecho de supresión)")
        flash("Socio y sus registros fueron eliminados.", "ok")
        return redirect(url_for("members"))

    # ----------------------------------------------------------------- planes
    @app.route("/plans", methods=["GET", "POST"])
    @app.post("/plans/<int:plan_id>/edit", endpoint="plan_edit")
    @admin_required
    def plans(plan_id=None):
        gid = g.user["gym_id"]
        if plan_id is not None and get_plan(plan_id) is None:
            abort(404)
        if request.method == "POST":
            name = clean(request.form.get("name"), 40)
            price = request.form.get("price", type=int)
            days = request.form.get("duration_days", type=int)
            benefits = (request.form.get("benefits") or "").strip()
            services = (request.form.get("services") or "").strip()
            active = int(request.form.get("active", "1") == "1")
            if (len(name) < 2 or price is None or not 0 <= price <= 10_000_000
                    or days is None or not 1 <= days <= 3650
                    or max(len(benefits), len(services)) > 600):
                flash("Revisa el nombre, el precio, la duración y los detalles del plan.", "error")
            else:
                values = (name, price, days, benefits, services, active)
                with atomic():
                    if plan_id is None:
                        db().execute(
                            "INSERT INTO plans(name,price,duration_days,benefits,services,active,gym_id) "
                            "VALUES(?,?,?,?,?,?,?)", (*values, gid))
                        audit("plan_create", name, commit=False)
                    else:
                        updated = db().execute(
                            "UPDATE plans SET name=?,price=?,duration_days=?,benefits=?,services=?,active=? "
                            "WHERE gym_id=? AND id=?", (*values, gid, plan_id))
                        if not updated.rowcount:
                            abort(404)
                        audit("plan_update", f"plan #{plan_id}", commit=False)
                flash("Plan guardado.", "ok")
                return redirect(url_for("plans"))
        rows = many("SELECT * FROM plans WHERE gym_id=? ORDER BY duration_days,id", (gid,))
        return render_template("plans.html", rows=rows)

    @app.post("/plans/<int:plan_id>/delete")
    @admin_required
    def plan_delete(plan_id):
        if get_plan(plan_id) is None:
            abort(404)
        try:
            run("DELETE FROM plans WHERE id=? AND gym_id=?", (plan_id, g.user["gym_id"]))
            audit("plan_delete", f"plan #{plan_id}")
            flash("Plan eliminado.", "ok")
        except INTEGRITY_ERRORS:
            flash("No se puede eliminar: hay socios usando este plan.", "error")
        return redirect(url_for("plans"))

    # ------------------------------------------------------------------ check-in
    @app.route("/checkin", methods=["GET", "POST"])
    @login_required
    def checkin():
        gid, t = g.user["gym_id"], today().isoformat()
        if request.method == "POST":
            with atomic():
                member_id = request.form.get("member_id", type=int) or 0
                db().lock_row("members", member_id, gid)
                m = get_member(member_id)
                if m["end_date"] < t:
                    audit("checkin_denied", f"socio #{m['id']} membresía vencida", commit=False)
                    flash(f"Acceso denegado: la membresía de {m['name']} venció el {m['end_date']}.", "error")
                else:
                    cur = db().execute(
                        "INSERT INTO checkins(gym_id,member_id,day,ts) VALUES(?,?,?,?) "
                        "ON CONFLICT(member_id,day) DO NOTHING",
                        (gid, m["id"], t, now().strftime("%H:%M:%S")))
                    if cur.rowcount:
                        audit("checkin", f"socio #{m['id']}", commit=False)
                        flash(f"Ingreso registrado: {m['name']}.", "ok")
                    else:
                        flash(f"{m['name']} ya registró su ingreso hoy.", "info")
            return redirect(url_for("checkin"))
        query = clean(request.args.get("q"), 60)
        page = max(1, request.args.get("page", default=1, type=int))
        visit_page = max(1, request.args.get("visits", default=1, type=int))
        page_size = 100
        filters = "gym_id=?"
        args = [gid]
        if query:
            filters += " AND (name LIKE ? OR email LIKE ?)"
            args.extend((f"%{query}%", f"%{query}%"))
        total_options = one(f"SELECT count(*) AS n FROM members WHERE {filters}", args)["n"]
        total_visits = one("SELECT count(*) AS n FROM checkins WHERE gym_id=? AND day=?",
                           (gid, t))["n"]
        page = min(page, max(1, (total_options + page_size - 1) // page_size))
        visit_page = min(visit_page, max(1, (total_visits + page_size - 1) // page_size))
        options = many(f"SELECT id,name,end_date FROM members WHERE {filters} "
                       "ORDER BY name,id LIMIT ? OFFSET ?", (*args, page_size, (page - 1) * page_size))
        visits = many("SELECT c.ts, m.name FROM checkins c JOIN members m ON m.id=c.member_id "
                      "WHERE c.gym_id=? AND c.day=? ORDER BY c.ts DESC,c.id DESC LIMIT ? OFFSET ?",
                      (gid, t, page_size, (visit_page - 1) * page_size))
        return render_template("checkin.html", options=options, visits=visits, q=query,
                               page=page, visit_page=visit_page, total_visits=total_visits,
                               more_options=page * page_size < total_options,
                               more_visits=visit_page * page_size < total_visits)

    # ------------------------------------------------------------------- clases
    @app.route("/classes", methods=["GET", "POST"])
    @login_required
    def classes():
        gid = g.user["gym_id"]
        if request.method == "POST":
            name = clean(request.form.get("name"), 60)
            trainer = clean(request.form.get("trainer"), 60)
            cap = request.form.get("capacity", type=int)
            try:
                starts = datetime.strptime(request.form.get("starts_at", ""), "%Y-%m-%dT%H:%M")
            except ValueError:
                starts = None
            if len(name) < 2 or len(trainer) < 2 or starts is None or cap is None or not 1 <= cap <= 200:
                flash("Revisa el nombre, entrenador, fecha y cupos de la clase.", "error")
            else:
                run("INSERT INTO classes(gym_id,name,trainer,starts_at,capacity) VALUES(?,?,?,?,?)",
                    (gid, name, trainer, starts.strftime("%Y-%m-%d %H:%M"), cap))
                audit("class_create", name)
                flash("Clase creada.", "ok")
                return redirect(url_for("classes"))
        rows = many("SELECT c.*, (SELECT COUNT(*) FROM bookings b WHERE b.class_id=c.id) AS booked "
                    "FROM classes c WHERE c.gym_id=? AND c.starts_at>=? ORDER BY c.starts_at LIMIT 100",
                    (gid, now().strftime("%Y-%m-%d %H:%M")))
        return render_template("classes.html", rows=rows)

    def get_class(class_id):
        c = one("SELECT * FROM classes WHERE id=? AND gym_id=?", (class_id, g.user["gym_id"]))
        if c is None:
            abort(404)
        return c

    @app.get("/classes/<int:class_id>")
    @login_required
    def class_detail(class_id):
        c = get_class(class_id)
        gid = g.user["gym_id"]
        attendees = many("SELECT b.id, m.name FROM bookings b JOIN members m ON m.id=b.member_id "
                         "WHERE b.class_id=? AND b.gym_id=? ORDER BY m.name", (c["id"], gid))
        options = many("SELECT id,name FROM members WHERE gym_id=? AND end_date>=? ORDER BY name",
                       (gid, today().isoformat()))
        return render_template("class_detail.html", c=c, attendees=attendees, options=options)

    @app.post("/classes/<int:class_id>/book")
    @login_required
    def class_book(class_id):
        gid = g.user["gym_id"]
        with atomic():
            db().lock_row("classes", class_id, gid)
            c = get_class(class_id)
            member_id = request.form.get("member_id", type=int) or 0
            db().lock_row("members", member_id, gid)
            m = get_member(member_id)
            if m["end_date"] < today().isoformat():
                flash("La membresía del socio está vencida.", "error")
            elif one("SELECT 1 FROM bookings WHERE class_id=? AND member_id=?", (class_id, m["id"])):
                flash("El socio ya tiene una reserva en esta clase.", "info")
            else:
                cur = db().execute(
                    "INSERT INTO bookings(gym_id,class_id,member_id) "
                    "SELECT ?, c.id, ? FROM classes c WHERE c.id=? AND c.gym_id=? "
                    "AND (SELECT COUNT(*) FROM bookings b WHERE b.class_id=c.id) < c.capacity",
                    (gid, m["id"], class_id, gid))
                if cur.rowcount == 0:
                    flash("La clase no tiene cupos disponibles.", "error")
                else:
                    audit("booking_create", f"clase #{class_id} socio #{m['id']}", commit=False)
                    flash(f"Reserva confirmada para {m['name']}.", "ok")
        return redirect(url_for("class_detail", class_id=c["id"]))

    @app.post("/bookings/<int:booking_id>/cancel")
    @login_required
    def booking_cancel(booking_id):
        with atomic():
            gid = g.user["gym_id"]
            b = one("SELECT class_id FROM bookings WHERE id=? AND gym_id=?", (booking_id, gid))
            if b is None:
                abort(404)
            db().execute("DELETE FROM bookings WHERE id=? AND gym_id=?", (booking_id, gid))
            audit("booking_cancel", f"reserva #{booking_id}", commit=False)
        flash("Reserva cancelada.", "ok")
        return redirect(url_for("class_detail", class_id=b["class_id"]))

    # ------------------------------------------------------- equipo y auditoria
    @app.route("/staff", methods=["GET", "POST"])
    @admin_required
    def staff():
        gid = g.user["gym_id"]
        if request.method == "POST":
            email = clean(request.form.get("email"), 120).lower()
            pw = request.form.get("password", "")[:200]
            role = request.form.get("role")
            error = None
            if not EMAIL_RE.match(email):
                error = "Ingresa un correo válido."
            elif role not in ("admin", "staff"):
                error = "Rol inválido."
            else:
                error = password_error(pw)
            db().set_context(
                gym_id=gid, user_id=g.user["id"], login_email=email)
            if not error and one("SELECT 1 FROM users WHERE email=?", (email,)):
                error = "No se pudo crear el usuario con esos datos."
            if error:
                flash(error, "error")
            else:
                cur = run(
                    "INSERT INTO users(gym_id,email,password_hash,role,created_at) "
                    "VALUES(?,?,?,?,?) ON CONFLICT(email) DO NOTHING",
                    (gid, email, generate_password_hash(pw), role,
                     now().strftime("%Y-%m-%d %H:%M:%S")))
                if cur.rowcount:
                    audit("user_create", f"{email} ({role})")
                    flash("Usuario creado.", "ok")
                    return redirect(url_for("staff"))
                flash("No se pudo crear el usuario con esos datos.", "error")
        rows = many("SELECT id,email,role FROM users WHERE gym_id=? ORDER BY email", (gid,))
        return render_template("staff.html", rows=rows)

    @app.post("/staff/<int:user_id>/delete")
    @admin_required
    def staff_delete(user_id):
        if user_id == g.user["id"]:
            flash("No puedes eliminar tu propio usuario.", "error")
        else:
            cur = run("DELETE FROM users WHERE id=? AND gym_id=?", (user_id, g.user["gym_id"]))
            if cur.rowcount:
                audit("user_delete", f"usuario #{user_id}")
                flash("Usuario eliminado.", "ok")
            else:
                abort(404)
        return redirect(url_for("staff"))

    @app.get("/audit")
    @admin_required
    def audit_view():
        rows = many("SELECT a.*, u.email FROM audit_log a LEFT JOIN users u ON u.id=a.user_id "
                    "WHERE a.gym_id=? ORDER BY a.id DESC LIMIT 100", (g.user["gym_id"],))
        return render_template("audit.html", rows=rows)

    return app


if __name__ == "__main__":
    create_app().run(debug=False, port=int(os.environ.get("PORT", 5000)))
