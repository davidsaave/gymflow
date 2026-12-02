import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from threading import Barrier

from app import now, today
from tests.test_app import Base, PASSWORD


class Concurrencia(Base):
    def race(self, client, requests, page):
        token = self.token(client, page)
        cookie = client.get_cookie("session").value
        barrier = Barrier(len(requests), timeout=10)

        def send(entry):
            path, fields = entry
            with self.app.test_client() as worker:
                worker.set_cookie("session", cookie)
                barrier.wait()
                return worker.post(path, data={"csrf_token": token, **fields}).status_code

        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            return list(pool.map(send, requests))

    def rows(self, sql):
        with closing(sqlite3.connect(self.path)) as con:
            return con.execute(sql).fetchall()

    def create_class(self, client, capacity):
        self.post(client, "/classes", {
            "name": "Yoga QA", "trainer": "Instructor QA", "capacity": capacity,
            "starts_at": (now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
        }, page="/classes")

    def test_checkin_simultaneo_con_un_solo_evento(self):
        client = self.register()
        self.add_member(client)
        self.assertEqual(self.race(client, [("/checkin", {"member_id": 1})] * 12, "/checkin"),
                         [302] * 12)
        self.assertEqual(self.rows("SELECT gym_id, member_id, day FROM checkins"),
                         [(1, 1, today().isoformat())])
        self.assertEqual(self.rows("SELECT count(*) FROM audit_log WHERE action='checkin'"), [(1,)])

    def test_reservas_simultaneas_respetan_cupo_y_unicidad(self):
        client = self.register()
        self.create_class(client, 3)
        for i in range(1, 7):
            self.add_member(client, f"Socio QA {i}")
        entries = [("/classes/1/book", {"member_id": member}) for member in range(1, 7)] * 2
        self.assertEqual(self.race(client, entries, "/classes/1"), [302] * 12)
        self.assertEqual(self.rows("SELECT count(*),count(DISTINCT member_id) FROM bookings"), [(3, 3)])
        self.assertEqual(self.rows("SELECT count(*) FROM audit_log WHERE action='booking_create'"), [(3,)])

    def test_reservas_duplicadas_con_cupos_libres(self):
        client = self.register()
        self.create_class(client, 12)
        self.add_member(client)
        entries = [("/classes/1/book", {"member_id": 1})] * 10
        self.assertEqual(self.race(client, entries, "/classes/1"), [302] * 10)
        self.assertEqual(self.rows("SELECT gym_id,class_id,member_id FROM bookings"), [(1, 1, 1)])

    def test_cancelaciones_simultaneas_generan_un_evento(self):
        client = self.register()
        self.create_class(client, 1)
        self.add_member(client)
        self.post(client, "/classes/1/book", {"member_id": 1}, page="/classes/1")
        statuses = self.race(client, [("/bookings/1/cancel", {})] * 10, "/classes/1")
        self.assertEqual(sorted(statuses), [302] + [404] * 9)
        self.assertEqual(self.rows("SELECT count(*) FROM bookings"), [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM audit_log WHERE action='booking_cancel'"), [(1,)])

    def test_bloqueo_acumula_intentos_simultaneos(self):
        client = self.register(email="admin@example.invalid")
        guest = self.app.test_client()
        entries = [("/login", {"email": "admin@example.invalid", "password": "Incorrecta9"})] * 5
        self.assertEqual(self.race(guest, entries, "/login"), [401] * 5)
        response = self.post(guest, "/login", {
            "email": "admin@example.invalid", "password": PASSWORD,
        })
        self.assertEqual(response.status_code, 429)
        self.assertEqual(client.get("/dashboard").status_code, 200)
