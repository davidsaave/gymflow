import re
import sqlite3
from contextlib import contextmanager

try:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    conninfo_to_dict = None
    dict_row = None


_LOCKABLE_TABLES = frozenset({"classes", "gyms", "members", "plans", "users"})


def postgres_placeholders(statement):
    output = []
    index = 0
    state = "normal"
    dollar_tag = None
    while index < len(statement):
        char = statement[index]
        next_char = statement[index + 1] if index + 1 < len(statement) else ""
        if state == "single":
            output.append(char)
            if char == "'" and next_char == "'":
                output.append(next_char)
                index += 2
                continue
            if char == "'":
                state = "normal"
        elif state == "double":
            output.append(char)
            if char == '"' and next_char == '"':
                output.append(next_char)
                index += 2
                continue
            if char == '"':
                state = "normal"
        elif state == "line_comment":
            output.append(char)
            if char == "\n":
                state = "normal"
        elif state == "block_comment":
            output.append(char)
            if char == "*" and next_char == "/":
                output.append(next_char)
                index += 2
                state = "normal"
                continue
        elif state == "dollar":
            if statement.startswith(dollar_tag, index):
                output.append(dollar_tag)
                index += len(dollar_tag)
                state = "normal"
                continue
            output.append(char)
        elif char == "'":
            output.append(char)
            state = "single"
        elif char == '"':
            output.append(char)
            state = "double"
        elif char == "-" and next_char == "-":
            output.extend((char, next_char))
            index += 2
            state = "line_comment"
            continue
        elif char == "/" and next_char == "*":
            output.extend((char, next_char))
            index += 2
            state = "block_comment"
            continue
        elif char == "$":
            match = re.match(r"\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$", statement[index:])
            if match:
                dollar_tag = match.group(0)
                output.append(dollar_tag)
                index += len(dollar_tag)
                state = "dollar"
                continue
            output.append(char)
        elif char == "?":
            output.append("%s")
        else:
            output.append(char)
        index += 1
    return "".join(output)


class DatabaseConnection:
    def __init__(self, connection, postgres=False):
        self.connection = connection
        self.postgres = postgres

    def execute(self, statement, params=()):
        if self.postgres:
            statement = postgres_placeholders(statement)
            if " LIKE " in statement.upper():
                statement = re.sub(r"\bLIKE\b", "ILIKE", statement, flags=re.IGNORECASE)
            return self.connection.execute(statement, params or None)
        return self.connection.execute(statement, params)

    def executemany(self, statement, rows):
        if self.postgres:
            return self.connection.cursor().executemany(
                postgres_placeholders(statement), rows)
        return self.connection.executemany(statement, rows)

    def transaction(self):
        if self.postgres:
            return self.connection.transaction()
        return self._sqlite_transaction()

    @contextmanager
    def _sqlite_transaction(self):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self
        except BaseException:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()

    def set_context(self, *, gym_id=None, user_id=None, login_email=None):
        if not self.postgres:
            return
        self.execute(
            "SELECT set_config('gymflow.gym_id', ?, false), "
            "set_config('gymflow.user_id', ?, false), "
            "set_config('gymflow.login_email', ?, false)",
            ("" if gym_id is None else str(gym_id),
             "" if user_id is None else str(user_id),
             login_email or ""),
        )

    def lock_row(self, table, row_id, gym_id):
        if not self.postgres:
            return
        if table not in _LOCKABLE_TABLES:
            raise ValueError("Tabla no habilitada para bloqueo transaccional.")
        self.execute(
            f"SELECT id FROM {table} WHERE id=? AND gym_id=? FOR UPDATE",
            (row_id, gym_id),
        )

    def commit(self):
        if not self.postgres:
            self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.connection.close()


def connect_postgres(database_url):
    if psycopg is None:
        raise RuntimeError("Instala psycopg[binary] para conectar con PostgreSQL.")
    if not database_url or not database_url.strip():
        raise RuntimeError("DATABASE_URL está definida pero vacía.")
    info = conninfo_to_dict(database_url)
    sslmode = info.get("sslmode", "require")
    if sslmode not in {"require", "verify-ca", "verify-full"}:
        raise RuntimeError("PostgreSQL requiere una conexión TLS verificada.")
    connection = psycopg.connect(
        database_url,
        row_factory=dict_row,
        autocommit=True,
        connect_timeout=10,
        application_name="gymflow",
    )
    connection.execute("SET search_path TO gymflow, pg_catalog")
    return DatabaseConnection(connection, postgres=True)


def validate_test_database_url(database_url, production_url=None):
    if psycopg is None:
        raise RuntimeError("Instala psycopg[binary] para ejecutar pruebas PostgreSQL.")
    if not database_url or database_url == production_url:
        raise RuntimeError("TEST_DATABASE_URL debe ser distinto de DATABASE_URL.")
    info = conninfo_to_dict(database_url)
    if info.get("dbname") != "gymflow_test":
        raise RuntimeError("Las pruebas PostgreSQL solo admiten la base gymflow_test.")
    if info.get("host") not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Las pruebas PostgreSQL solo admiten una base local.")


def connect_sqlite(database_path):
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return DatabaseConnection(connection)


INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + (
    (psycopg.IntegrityError,) if psycopg is not None else ()
)
