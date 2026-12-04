import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from database import postgres_placeholders
from app import create_app
from migrations import _statements


class DatabaseAdapterTests(unittest.TestCase):
    def test_postgres_placeholders_skip_quoted_and_commented_text(self):
        statement = (
            "SELECT '?', ?, \"?\", $$?$$, $tag$?$tag$ "
            "-- ?\nWHERE id=? AND note='it''s ?' /* ? */"
        )
        self.assertEqual(
            postgres_placeholders(statement),
            "SELECT '?', %s, \"?\", $$?$$, $tag$?$tag$ "
            "-- ?\nWHERE id=%s AND note='it''s ?' /* ? */",
        )

    def test_migration_splitter_keeps_dollar_quoted_blocks_atomic(self):
        statements = _statements(
            "DO $$ BEGIN PERFORM 1; PERFORM 2; END $$; SELECT 3;"
        )
        self.assertEqual(len(statements), 2)
        self.assertIn("PERFORM 1; PERFORM 2;", statements[0])

    def test_testing_app_ignores_production_database_url(self):
        production_url = "postgresql://not-used@production.example:5432/postgres?sslmode=require"
        previous = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = production_url
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            app = create_app({"TESTING": True, "DATABASE": path})
            self.assertIsNone(app.config["DATABASE_URL"])
            connection = sqlite3.connect(path)
            try:
                self.assertIsNotNone(connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='gyms'").fetchone())
            finally:
                connection.close()
        finally:
            if previous is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous
            os.remove(path)

    def test_database_url_failure_does_not_fall_back_to_sqlite(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.remove(path)
        with patch("app.connect_postgres", side_effect=OSError("database unavailable")) as connect:
            app = create_app({
                "DATABASE_URL": "postgresql://invalid@db.example.invalid/postgres?sslmode=require",
                "DATABASE": path,
            })
            app.logger.disabled = True
            response = app.test_client().get("/")
        self.assertEqual(response.status_code, 500)
        connect.assert_called_once()
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
