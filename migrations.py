import re
from pathlib import Path

try:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
except ImportError:
    psycopg = None
    conninfo_to_dict = None


_MIGRATIONS = Path(__file__).with_name("migrations")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
LATEST_VERSION = max(
    (int(path.name.split("_", 1)[0])
     for path in _MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")),
    default=0,
)


def _statements(sql_text):
    statements = []
    current = []
    index = 0
    state = "normal"
    dollar_tag = None
    while index < len(sql_text):
        char = sql_text[index]
        next_char = sql_text[index + 1] if index + 1 < len(sql_text) else ""
        if state == "single":
            current.append(char)
            if char == "'" and next_char == "'":
                current.append(next_char)
                index += 2
                continue
            if char == "'":
                state = "normal"
        elif state == "double":
            current.append(char)
            if char == '"' and next_char == '"':
                current.append(next_char)
                index += 2
                continue
            if char == '"':
                state = "normal"
        elif state == "line_comment":
            current.append(char)
            if char == "\n":
                state = "normal"
        elif state == "block_comment":
            current.append(char)
            if char == "*" and next_char == "/":
                current.append(next_char)
                index += 2
                state = "normal"
                continue
        elif state == "dollar":
            if sql_text.startswith(dollar_tag, index):
                current.append(dollar_tag)
                index += len(dollar_tag)
                state = "normal"
                continue
            current.append(char)
        elif char == "'":
            current.append(char)
            state = "single"
        elif char == '"':
            current.append(char)
            state = "double"
        elif char == "-" and next_char == "-":
            current.extend((char, next_char))
            index += 2
            state = "line_comment"
            continue
        elif char == "/" and next_char == "*":
            current.extend((char, next_char))
            index += 2
            state = "block_comment"
            continue
        elif char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$", sql_text[index:])
            if match:
                dollar_tag = match.group(0)
                current.append(dollar_tag)
                index += len(dollar_tag)
                state = "dollar"
                continue
            current.append(char)
        elif char == ";":
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current.clear()
        else:
            current.append(char)
        index += 1
    remaining = "".join(current).strip()
    if remaining:
        statements.append(remaining)
    return statements


def run_migrations(database_url, *, allow_remote=False):
    if psycopg is None:
        raise RuntimeError("Instala psycopg[binary] para aplicar migraciones.")
    if not database_url or not database_url.strip():
        raise RuntimeError("DATABASE_URL está definida pero vacía.")
    info = conninfo_to_dict(database_url)
    if info.get("sslmode", "require") not in {"require", "verify-ca", "verify-full"}:
        raise RuntimeError("PostgreSQL requiere una conexión TLS verificada.")
    if info.get("host") not in _LOCAL_HOSTS and not allow_remote:
        raise RuntimeError("Destino remoto; requiere la opción explícita --allow-remote.")
    migrations = []
    for path in sorted(_MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
        version = int(path.name.split("_", 1)[0])
        migrations.append((version, path))
    if not migrations:
        raise RuntimeError("No se encontraron archivos de migración.")
    with psycopg.connect(
        database_url,
        autocommit=True,
        connect_timeout=10,
        application_name="gymflow-migrations",
    ) as connection:
        row = connection.execute(
            "SELECT to_regclass('gymflow.schema_migrations')").fetchone()
        current_version = 0
        if row[0]:
            row = connection.execute(
                "SELECT COALESCE(MAX(version), 0) AS version "
                "FROM gymflow.schema_migrations").fetchone()
            current_version = row[0]
        if current_version > migrations[-1][0]:
            raise RuntimeError("La base de datos tiene una versión de esquema más reciente.")
        applied = []
        for version, path in migrations:
            if version <= current_version:
                continue
            statements = _statements(path.read_text(encoding="utf-8"))
            with connection.transaction():
                for statement in statements:
                    connection.execute(statement, prepare=False)
                connection.execute(
                    "INSERT INTO gymflow.schema_migrations(version) VALUES (%s)",
                    (version,),
                )
            applied.append(version)
    return applied
