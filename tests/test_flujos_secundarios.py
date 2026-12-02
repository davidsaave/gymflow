import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import timedelta
from unittest.mock import patch

from app import create_app, now, today
from tests.test_app import Base, PASSWORD


class FlujosSecundarios(Base):
    def test_perfil_publico_valida_y_persiste_campos(self):
        client = self.register()
        guest = self.app.test_client()
        before = guest.get("/gyms/1").text
        self.post(client, "/gym/profile", {"contact_email": "invalido"},
                  page="/gym/profile")
        self.assertEqual(guest.get("/gyms/1").text, before)
        self.post(client, "/gym/profile", {
            "description": "Descripción QA", "address": "Dirección ficticia",
            "contact_email": "contacto@example.invalid", "opening_hours": "08:00–20:00",
        }, page="/gym/profile")
        profile = self.app.test_client().get("/gyms/1").text
        for value in ("Descripción QA", "Dirección ficticia", "contacto@example.invalid", "08:00–20:00"):
            self.assertIn(value, profile)

    def test_socios_edicion_filtros_y_renovacion_desde_vencimiento(self):
        client = self.register()
        self.add_member(client, "Original QA")
        self.post(client, "/members/1", {"name": "Nuevo QA", "email": "nuevo@example.invalid",
                                        "phone": "texto"}, page="/members/1")
        self.assertIn("Original QA", client.get("/members/1").text)
        self.post(client, "/members/1", {"name": "Nuevo QA", "email": "nuevo@example.invalid",
                                        "phone": "+56 000"}, page="/members/1")
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("UPDATE members SET end_date=?", ((today() - timedelta(days=8)).isoformat(),))
        self.assertNotIn("Nuevo QA", client.get("/members?status=active").text)
        self.assertIn("Nuevo QA", client.get("/members?status=expired").text)
        self.post(client, "/members/1/renew", {"plan_id": 999}, page="/members/1")
        self.assertIn("Nuevo QA", client.get("/members?status=expired").text)
        self.post(client, "/members/1/renew", {"plan_id": 1}, page="/members/1")
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("SELECT end_date FROM members").fetchone()[0],
                             (today() + timedelta(days=30)).isoformat())

    def test_plan_en_uso_no_se_borra_y_plan_libre_actualiza_chat(self):
        client = self.register()
        self.add_member(client)
        response = self.post(client, "/plans/1/delete", page="/plans", follow_redirects=True)
        self.assertIn("hay socios usando este plan", response.text)
        self.post(client, "/plans/3/delete", page="/plans")
        self.assertNotIn("Anual", client.get("/api/chatbot/faqs").get_json()["faqs"][0]["answer"])

    def test_personal_roles_autoborrado_y_revocacion_de_sesion(self):
        client = self.register()
        self.post(client, "/staff", {"email": "staff@example.invalid", "password": PASSWORD,
                                     "role": "member"}, page="/staff")
        self.assertNotIn("staff@example.invalid", client.get("/staff").text)
        self.post(client, "/staff", {"email": "staff@example.invalid", "password": PASSWORD,
                                     "role": "staff"}, page="/staff")
        staff = self.app.test_client()
        self.assertEqual(self.post(staff, "/login", {
            "email": "staff@example.invalid", "password": PASSWORD}).status_code, 302)
        self.assertEqual(staff.get("/staff").status_code, 403)
        self.assertEqual(self.post(staff, "/members/1/delete", page="/members").status_code, 403)
        self.post(client, "/staff/1/delete", page="/staff")
        self.assertEqual(client.get("/dashboard").status_code, 200)
        self.post(client, "/staff/2/delete", page="/staff")
        self.post(client, "/staff", {"email": "nuevo-staff@example.invalid", "password": PASSWORD,
                                     "role": "staff"}, page="/staff")
        self.assertEqual(staff.get("/dashboard").status_code, 302)

    def test_operaciones_privadas_respetan_gimnasio(self):
        first = self.register()
        self.add_member(first)
        start = (now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        self.post(first, "/classes", {"name": "Yoga QA", "trainer": "Instructor QA",
                                    "starts_at": start, "capacity": 1}, page="/classes")
        self.post(first, "/classes/1/book", {"member_id": 1}, page="/classes/1")
        second = self.register("Gym QA Dos", "dos@example.invalid")
        for path, fields, page in (
            ("/checkin", {"member_id": 1}, "/checkin"),
            ("/members/1/renew", {"plan_id": 4}, "/members"),
            ("/members/1/delete", {}, "/members"),
            ("/plans/1/delete", {}, "/plans"),
            ("/classes/1/book", {"member_id": 1}, "/classes"),
            ("/bookings/1/cancel", {}, "/classes"),
            ("/staff/1/delete", {}, "/staff"),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.post(second, path, fields, page=page).status_code, 404)
        self.assertEqual(second.get("/classes/1").status_code, 404)
        self.assertIn("Ana Test", first.get("/classes/1").text)
        self.assertNotIn("class_create", second.get("/audit").text)

    def test_https_cookie_y_salida_invalidan_sesion(self):
        secure = create_app({"TESTING": True, "DATABASE": self.path,
                             "SESSION_COOKIE_SECURE": True})
        with secure.test_client() as client:
            response = client.get("/login", base_url="https://localhost")
            for flag in ("Secure", "HttpOnly", "SameSite=Lax"):
                self.assertIn(flag, response.headers["Set-Cookie"])
            self.assertIn("max-age=", response.headers["Strict-Transport-Security"])
        client = self.register()
        self.assertEqual(client.post("/logout").status_code, 400)
        self.assertEqual(client.get("/dashboard").status_code, 200)
        self.post(client, "/logout", page="/dashboard")
        self.assertEqual(client.get("/dashboard").status_code, 302)

    def test_registro_requiere_clave_en_modo_https(self):
        with patch.dict(os.environ, {"FORCE_HTTPS": "1", "SECRET_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
                create_app({"DATABASE": self.path})

    def test_caida_de_auditoria_revierte_checkin_y_reserva(self):
        client = self.register()
        self.add_member(client)
        self.post(client, "/classes", {"name": "Yoga QA", "trainer": "Instructor QA",
                                     "capacity": 2,
                                     "starts_at": (now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")},
                  page="/classes")
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("CREATE TRIGGER qa_audit_failure BEFORE INSERT ON audit_log "
                        "BEGIN SELECT RAISE(ABORT, 'QA'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.post(client, "/checkin", {"member_id": 1}, page="/checkin")
        with self.assertRaises(sqlite3.IntegrityError):
            self.post(client, "/classes/1/book", {"member_id": 1}, page="/classes/1")
        with closing(sqlite3.connect(self.path)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM checkins").fetchone(), (0,))
            self.assertEqual(con.execute("SELECT count(*) FROM bookings").fetchone(), (0,))
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone(), ("ok",))


    def test_reinicio_de_proceso_conserva_datos_y_cuenta(self):
        client = self.register(email="durable@example.invalid")
        self.add_member(client)
        self.post(client, "/checkin", {"member_id": 1}, page="/checkin")
        self.post(client, "/chatbot/faqs/add", {"question": "¿Persistente?", "answer": "Sí QA"},
                  page="/chatbot/faqs")
        program = """
import sqlite3
import sys
from app import create_app
app = create_app({"DATABASE": sys.argv[1]})
assert app.test_client().get("/gyms/1/api/chatbot/faqs").status_code == 200
assert any(f["question"] == "¿Persistente?"
           for f in app.test_client().get("/gyms/1/api/chatbot/faqs").json["faqs"])
with sqlite3.connect(sys.argv[1]) as con:
    assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("SELECT count(*) FROM checkins").fetchone() == (1,)
    assert con.execute("SELECT count(*) FROM users WHERE email='durable@example.invalid'").fetchone() == (1,)
"""
        result = subprocess.run([sys.executable, "-c", program, self.path],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_checkin_busca_y_pagina_socios_e_ingresos(self):
        client = self.register()
        self.register("Gym separado", "separado@example.invalid")
        day = today().isoformat()
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executemany("INSERT INTO members VALUES(?,?,?,?,?,?,?,?,?,?)",
                            ((i, 1, f"Socio {i:03}", f"socio{i}@example.invalid", "", 1,
                              day, day, day, day) for i in range(1, 102)))
            con.execute("INSERT INTO members VALUES(102,2,'Ajeno QA','a@example.invalid','',4,?,?,?,?)",
                        (day, day, day, day))
            con.executemany("INSERT INTO checkins(gym_id,member_id,day,ts) VALUES(1,?,?,'08:00')",
                            ((i, day) for i in range(1, 102)))
        first = client.get("/checkin").text
        self.assertIn("Más socios", first)
        self.assertIn("Más ingresos", first)
        self.assertIn("Ingresos de hoy (101)", first)
        self.assertNotIn('value="101"', first)
        self.assertIn('value="101"', client.get("/checkin?page=2").text)
        self.assertIn("Socio 001", client.get("/checkin?visits=2&q=imposible").text)
        self.assertIn('value="101"', client.get("/checkin?q=socio101%40example.invalid").text)
        self.assertNotIn("Ajeno QA", client.get("/checkin?q=Ajeno").text)
