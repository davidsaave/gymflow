import os
import re
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from werkzeug.security import generate_password_hash

try:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
except ImportError:
    psycopg = None
    conninfo_to_dict = None

from app import create_app, today
from database import validate_test_database_url
from migrations import run_migrations


RUN_POSTGRES_TESTS = os.environ.get("GYMFLOW_RUN_POSTGRES_TESTS") == "1"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_ADMIN_URL = os.environ.get("GYMFLOW_TEST_ADMIN_URL")


def _validate_local_url(database_url):
    validate_test_database_url(database_url, os.environ.get("DATABASE_URL"))
    if conninfo_to_dict(database_url).get("dbname") != "gymflow_test":
        raise RuntimeError("Las pruebas PostgreSQL requieren la base gymflow_test.")


@unittest.skipUnless(
    RUN_POSTGRES_TESTS and TEST_DATABASE_URL and TEST_ADMIN_URL and psycopg,
    "Pruebas PostgreSQL requieren URLs explícitas para gymflow_test local.",
)
class PostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _validate_local_url(TEST_DATABASE_URL)
        _validate_local_url(TEST_ADMIN_URL)
        if TEST_DATABASE_URL == TEST_ADMIN_URL:
            raise RuntimeError("La URL de pruebas de aplicación debe usar el rol mínimo.")
        run_migrations(TEST_ADMIN_URL)
        cls.app = create_app({"TESTING": True})

    def setUp(self):
        self.suffix = uuid.uuid4().hex
        self.admin_email = f"admin-{self.suffix}@example.invalid"
        self.admin_password = "TestPassword123"
        self.signup_email = f"signup-{self.suffix}@example.invalid"
        self.signup_gym = f"Signup {self.suffix}"
        (self.gym_one, self.gym_two, self.member_one, self.member_two,
         self.member_three,          self.plan_one, self.plan_two, self.class_one) = self._create_fixture()

    def _connect_admin(self):
        return psycopg.connect(TEST_ADMIN_URL, autocommit=True)

    def _create_fixture(self):
        with self._connect_admin() as connection:
            with connection.transaction():
                gym_one = connection.execute(
                    "INSERT INTO gymflow.gyms(name,created_at) VALUES (%s,%s) RETURNING id",
                    (f"Test One {self.suffix}", "2026-01-01"),
                ).fetchone()[0]
                gym_two = connection.execute(
                    "INSERT INTO gymflow.gyms(name,created_at) VALUES (%s,%s) RETURNING id",
                    (f"Test Two {self.suffix}", "2026-01-01"),
                ).fetchone()[0]
                plan_one = connection.execute(
                    "INSERT INTO gymflow.plans(gym_id,name,price,duration_days) "
                    "VALUES (%s,%s,0,30) RETURNING id",
                    (gym_one, f"Plan One {self.suffix}"),
                ).fetchone()[0]
                plan_two = connection.execute(
                    "INSERT INTO gymflow.plans(gym_id,name,price,duration_days) "
                    "VALUES (%s,%s,0,30) RETURNING id",
                    (gym_two, f"Plan Two {self.suffix}"),
                ).fetchone()[0]
                member_one = connection.execute(
                    "INSERT INTO gymflow.members(gym_id,name,email,plan_id,start_date,end_date,"
                    "consent_at,created_at) VALUES (%s,%s,%s,%s,'2026-01-01','2026-12-31',"
                    "'2026-01-01','2026-01-01') RETURNING id",
                    (gym_one, "Member One", f"one-{self.suffix}@example.invalid", plan_one),
                ).fetchone()[0]
                member_two = connection.execute(
                    "INSERT INTO gymflow.members(gym_id,name,email,plan_id,start_date,end_date,"
                    "consent_at,created_at) VALUES (%s,%s,%s,%s,'2026-01-01','2026-12-31',"
                    "'2026-01-01','2026-01-01') RETURNING id",
                    (gym_two, "Member Two", f"two-{self.suffix}@example.invalid", plan_two),
                ).fetchone()[0]
                member_three = connection.execute(
                    "INSERT INTO gymflow.members(gym_id,name,email,plan_id,start_date,end_date,"
                    "consent_at,created_at) VALUES (%s,%s,%s,%s,'2026-01-01','2026-12-31',"
                    "'2026-01-01','2026-01-01') RETURNING id",
                    (gym_one, "Member Three", f"three-{self.suffix}@example.invalid", plan_one),
                ).fetchone()[0]
                class_one = connection.execute(
                    "INSERT INTO gymflow.classes(gym_id,name,trainer,starts_at,capacity) "
                    "VALUES (%s,%s,'Test','2026-12-31 12:00',1) RETURNING id",
                    (gym_one, f"Class {self.suffix}"),
                ).fetchone()[0]
                connection.execute(
                    "INSERT INTO gymflow.users(gym_id,email,password_hash,role,created_at) "
                    "VALUES (%s,%s,%s,'admin','2026-01-01')",
                    (gym_one, self.admin_email,
                     generate_password_hash(self.admin_password)),
                )
        return (gym_one, gym_two, member_one, member_two, member_three,
                plan_one, plan_two, class_one)

    def tearDown(self):
        with self._connect_admin() as connection:
            connection.execute(
                "DELETE FROM gymflow.audit_log WHERE gym_id IN (%s,%s)",
                (self.gym_one, self.gym_two),
            )
            connection.execute(
                "DELETE FROM gymflow.gyms WHERE id IN (%s,%s)",
                (self.gym_one, self.gym_two),
            )
            signup_id = connection.execute(
                "SELECT id FROM gymflow.gyms WHERE name=%s",
                (self.signup_gym,),
            ).fetchone()
            if signup_id:
                connection.execute(
                    "DELETE FROM gymflow.audit_log WHERE gym_id=%s",
                    (signup_id[0],),
                )
                connection.execute(
                    "DELETE FROM gymflow.gyms WHERE id=%s",
                    (signup_id[0],),
                )

    def _logged_in_client(self):
        client = self.app.test_client()
        page = client.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        response = client.post("/login", data={
            "email": self.admin_email,
            "password": self.admin_password,
            "csrf_token": token,
        })
        self.assertEqual(response.status_code, 302)
        return client

    def _post_with_csrf(self, client, url, referer, member_id=None, fields=None):
        page = client.get(referer).get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        data = {
            "csrf_token": token,
            **(fields or {}),
        }
        if member_id is not None:
            data["member_id"] = member_id
        return client.post(url, data=data)

    def test_tenant_rls_and_composite_foreign_keys(self):
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
            connection.execute("SET search_path TO gymflow, pg_catalog")
            connection.execute(
                "SELECT set_config('gymflow.gym_id', %s, false)",
                (str(self.gym_one),),
            )
            member_ids = {
                row[0] for row in connection.execute(
                    "SELECT id FROM members WHERE id IN (%s,%s)",
                    (self.member_one, self.member_two),
                ).fetchall()
            }
            self.assertEqual(member_ids, {self.member_one})
        with self._connect_admin() as connection:
            with self.assertRaises(psycopg.IntegrityError):
                with connection.transaction():
                    connection.execute(
                        "INSERT INTO gymflow.members(gym_id,name,email,plan_id,start_date,end_date,"
                        "consent_at,created_at) VALUES (%s,'Cross Tenant',%s,%s,'2026-01-01',"
                        "'2026-12-31','2026-01-01','2026-01-01')",
                        (self.gym_one, f"cross-{self.suffix}@example.invalid",
                         connection.execute(
                             "SELECT id FROM gymflow.plans WHERE gym_id=%s",
                             (self.gym_two,),
                         ).fetchone()[0]),
                    )

    def test_supabase_api_roles_cannot_access_private_schema(self):
        with self._connect_admin() as connection:
            for role in ("anon", "authenticated", "service_role"):
                exists = connection.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname=%s",
                    (role,),
                ).fetchone()
                if exists:
                    self.assertFalse(
                        connection.execute(
                            "SELECT has_schema_privilege(%s,'gymflow','USAGE')",
                            (role,),
                        ).fetchone()[0]
                    )

    def test_simultaneous_bookings_and_checkins_obey_unique_capacity(self):
        barrier = threading.Barrier(2)

        def reserve(index):
            client = self._logged_in_client()
            barrier.wait()
            response = self._post_with_csrf(
                client,
                f"/classes/{self.class_one}/book",
                f"/classes/{self.class_one}",
                self.member_one if index == 0 else self.member_three,
            )
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            booking_statuses = list(pool.map(reserve, range(2)))
        self.assertEqual(booking_statuses, [302, 302])
        with self._connect_admin() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM gymflow.bookings WHERE class_id=%s",
                    (self.class_one,),
                ).fetchone()[0],
                1,
            )

        renewal_barrier = threading.Barrier(2)

        def renew(_):
            client = self._logged_in_client()
            renewal_barrier.wait()
            response = self._post_with_csrf(
                client,
                f"/members/{self.member_one}/renew",
                f"/members/{self.member_one}",
                fields={"plan_id": self.plan_one},
            )
            return response.status_code

        with self._connect_admin() as connection:
            original_end = connection.execute(
                "SELECT end_date FROM gymflow.members WHERE id=%s",
                (self.member_one,),
            ).fetchone()[0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            renewal_statuses = list(pool.map(renew, range(2)))
        self.assertEqual(renewal_statuses, [302, 302])
        with self._connect_admin() as connection:
            renewed_end = connection.execute(
                "SELECT end_date FROM gymflow.members WHERE id=%s",
                (self.member_one,),
            ).fetchone()[0]
        self.assertEqual(
            date.fromisoformat(renewed_end),
            max(date.fromisoformat(today().isoformat()),
                date.fromisoformat(original_end)) + timedelta(days=60),
        )

        checkin_barrier = threading.Barrier(2)

        def checkin(_):
            client = self._logged_in_client()
            checkin_barrier.wait()
            response = self._post_with_csrf(client, "/checkin", "/checkin")
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            checkin_statuses = list(pool.map(checkin, range(2)))
        self.assertEqual(checkin_statuses, [302, 302])
        with self._connect_admin() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM gymflow.checkins WHERE member_id=%s",
                    (self.member_one,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM gymflow.audit_log "
                    "WHERE gym_id=%s AND action='checkin'",
                    (self.gym_one,),
                ).fetchone()[0],
                1,
            )

    def test_concurrent_account_creation_keeps_unique_email_atomic(self):
        barrier = threading.Barrier(2)

        def register(_):
            client = self.app.test_client()
            page = client.get("/register?role=owner").get_data(as_text=True)
            token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
            barrier.wait()
            response = client.post("/register", data={
                "csrf_token": token,
                "account_type": "owner",
                "gym_name": self.signup_gym,
                "email": self.signup_email,
                "password": "RegistrationPass123",
                "confirm": "RegistrationPass123",
            })
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(register, range(2)))
        self.assertEqual(statuses, [302, 400])
        with self._connect_admin() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM gymflow.users WHERE email=%s",
                    (self.signup_email,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM gymflow.gyms WHERE name=%s",
                    (self.signup_gym,),
                ).fetchone()[0],
                1,
            )
