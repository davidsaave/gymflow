import argparse
import os
import sqlite3
import sys
from pathlib import Path

try:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict
except ImportError:
    psycopg = None
    sql = None
    conninfo_to_dict = None


TABLE_COLUMNS = {
    "gyms": ("id", "name", "description", "address", "phone", "contact_email",
             "opening_hours", "created_at"),
    "plans": ("id", "gym_id", "name", "price", "duration_days"),
    "members": ("id", "gym_id", "name", "email", "phone", "plan_id", "start_date",
                "end_date", "consent_at", "created_at"),
    "users": ("id", "gym_id", "email", "password_hash", "role", "member_id",
              "failed_attempts", "locked_until", "created_at"),
    "classes": ("id", "gym_id", "name", "trainer", "starts_at", "capacity"),
    "bookings": ("id", "gym_id", "class_id", "member_id"),
    "checkins": ("id", "gym_id", "member_id", "day", "ts"),
    "chatbot_catalogs": ("gym_id", "catalog"),
    "audit_log": ("id", "gym_id", "user_id", "action", "detail", "ip", "ts"),
}
TABLE_ORDER = tuple(TABLE_COLUMNS)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
OPTIONAL_DEFAULTS = {
    ("gyms", "description"): "",
    ("gyms", "address"): "",
    ("gyms", "phone"): "",
    ("gyms", "contact_email"): "",
    ("gyms", "opening_hours"): "",
    ("members", "phone"): "",
    ("users", "member_id"): None,
    ("users", "failed_attempts"): 0,
    ("users", "locked_until"): 0,
    ("audit_log", "detail"): "",
    ("audit_log", "ip"): "",
}


def read_source(database_path):
    database_path = Path(database_path).resolve()
    if not database_path.is_file():
        raise RuntimeError("No se encontró el archivo SQLite indicado.")
    source_url = database_path.as_uri() + "?mode=ro"
    with sqlite3.connect(source_url, uri=True) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError("La base SQLite no pasó integrity_check.")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("La base SQLite contiene referencias inválidas.")
        source_tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")
        }
        required_tables = {"gyms", "members", "plans", "users"}
        if not required_tables.issubset(source_tables):
            raise RuntimeError("La base SQLite no contiene el esquema principal de GymFlow.")
        rows = {}
        for table, columns in TABLE_COLUMNS.items():
            if table not in source_tables:
                rows[table] = []
                continue
            available = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            missing = [
                column for column in columns
                if column not in available and (table, column) not in OPTIONAL_DEFAULTS
            ]
            if missing:
                raise RuntimeError(
                    f"La tabla SQLite {table} no contiene las columnas requeridas.")
            order = "id" if "id" in available else "gym_id"
            source_rows = connection.execute(
                f"SELECT * FROM {table} ORDER BY {order}").fetchall()
            rows[table] = [
                {
                    column: source_row[column] if column in available
                    else OPTIONAL_DEFAULTS[(table, column)]
                    for column in columns
                }
                for source_row in source_rows
            ]
    return rows


def row_counts(rows):
    return {table: len(table_rows) for table, table_rows in rows.items()}


def _validate_target(database_url, allow_remote):
    if psycopg is None:
        raise RuntimeError("Instala psycopg[binary] para importar datos.")
    if not database_url or not database_url.strip():
        raise RuntimeError("Define GYMFLOW_MIGRATION_DATABASE_URL.")
    info = conninfo_to_dict(database_url)
    if info.get("sslmode", "require") not in {"require", "verify-ca", "verify-full"}:
        raise RuntimeError("PostgreSQL requiere una conexión TLS verificada.")
    if info.get("host") not in LOCAL_HOSTS and not allow_remote:
        raise RuntimeError("El destino remoto requiere la opción explícita --allow-remote.")
    if info.get("dbname") == "gymflow_test":
        raise RuntimeError("La importación de datos no permite usar la base gymflow_test.")


def import_rows(database_url, rows, allow_remote=False):
    _validate_target(database_url, allow_remote)
    connection = psycopg.connect(
        database_url,
        autocommit=True,
        connect_timeout=10,
        application_name="gymflow-data-import",
    )
    try:
        connection.execute("SET search_path TO gymflow, pg_catalog")
        with connection.transaction():
            migration = connection.execute(
                "SELECT COALESCE(MAX(version), 0) FROM gymflow.schema_migrations"
            ).fetchone()[0]
            if migration < 2:
                raise RuntimeError("Aplica las migraciones PostgreSQL antes de importar datos.")
            existing = {
                table: connection.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(
                        sql.Identifier("gymflow", table))
                ).fetchone()[0]
                for table in TABLE_ORDER
            }
            if any(existing.values()):
                raise RuntimeError("La base destino no está vacía; no se modificaron sus datos.")
            for table in TABLE_ORDER:
                columns = TABLE_COLUMNS[table]
                statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                    sql.Identifier("gymflow", table),
                    sql.SQL(", ").join(map(sql.Identifier, columns)),
                    sql.SQL(", ").join(sql.Placeholder() for _ in columns),
                )
                values = [tuple(row[column] for column in columns) for row in rows[table]]
                if values:
                    connection.cursor().executemany(statement, values)
            for table in TABLE_ORDER:
                if "id" not in TABLE_COLUMNS[table]:
                    continue
                connection.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, 'id'), "
                    "COALESCE(MAX(id), 1), COUNT(*) > 0) FROM "
                    + f"gymflow.{table}",
                    (f"gymflow.{table}",),
                )
            imported = {
                table: connection.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(
                        sql.Identifier("gymflow", table))
                ).fetchone()[0]
                for table in TABLE_ORDER
            }
            if imported != row_counts(rows):
                raise RuntimeError("La verificación posterior no coincide; se revierte la importación.")
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        default=str(Path(__file__).with_name("instance") / "gymflow.db"),
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args(argv)
    try:
        rows = read_source(args.source)
        counts = row_counts(rows)
        print("Filas SQLite disponibles:")
        for table, count in counts.items():
            print(f"{table}: {count}")
        if not args.apply:
            print("Ensayo solamente; no se abrió una conexión PostgreSQL.")
            return 0
        if os.environ.get("GYMFLOW_CONFIRM_IMPORT") != "IMPORT":
            raise RuntimeError("Confirma la importación con GYMFLOW_CONFIRM_IMPORT=IMPORT.")
        import_rows(
            os.environ.get("GYMFLOW_MIGRATION_DATABASE_URL"),
            rows,
            allow_remote=args.allow_remote,
        )
        print("Importación y verificación completadas.")
        return 0
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
