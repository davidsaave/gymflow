"""Ejecuta A01-A08 en Chrome local contra una base ficticia independiente."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import WSGIRequestHandler, make_server

from app import create_app

OUT = Path("docs/evidencias/uat")
PASSWORD = "PruebaGym1234"
QUESTION = "¿Hay casilleros en la demo?"
PLAN = "¿Qué planes ofrecen y cuánto cuestan?"


class Quiet(WSGIRequestHandler):
    def log(self, *_args, **_kwargs):
        pass


class Run:
    def __init__(self, browser, url, accounts, report):
        self.browser, self.url, self.accounts, self.report = browser, url, accounts, report
        self.page = None
        self.contexts = []

    def step(self, description):
        self.report["pasos"].append(description)

    def shot(self, name):
        file = f"{self.report['id']}-{name}.png"
        self.page.screenshot(path=OUT / file, full_page=True)
        self.report["capturas"].append(file)

    def fresh(self):
        context = self.browser.new_context(viewport={"width": 1366, "height": 900})
        self.contexts.append(context)
        self.page = context.new_page()
        self.page.set_default_timeout(6000)
        return self.page

    def go(self, route):
        return self.page.goto(self.url + route)

    def text(self, value, selector="main"):
        expect(self.page.locator(selector)).to_contain_text(value)

    def click(self, label, role="button"):
        self.page.get_by_role(role, name=label, exact=True).click()

    def fill(self, **fields):
        for field, value in fields.items():
            self.page.locator(f"[name={field}]").fill(value)

    def login(self, account):
        self.go("/login")
        email = account + "@gymflow.example"
        self.fill(email=email, password=self.accounts[email])
        self.click("Ingresar")
        self.page.wait_for_url("**/my-gym" if account == "socio" else "**/dashboard")

    def public(self, gym):
        self.go("/")
        self.page.locator(f'main a[href="/gyms/{gym}"]').first.click()

    def a01(self):
        self.step("Abrir la portada y seleccionar Soy dueño.")
        self.go("/")
        self.click("Soy dueño", "link")
        self.step("Completar el formulario de dueño y crear el gimnasio.")
        self.fill(gym_name="Gimnasio UAT Nuevo", email="dueno-uat@gymflow.example",
                  password=PASSWORD, confirm=PASSWORD)
        self.click("Crear gimnasio")
        self.page.wait_for_url("**/dashboard")
        self.shot("dashboard")
        self.step("Abrir Planes y verificar los tres planes iniciales.")
        self.click("Planes", "link")
        for name in ("Mensual", "Trimestral", "Anual"):
            self.text(name)
        expect(self.page.locator("main tbody tr")).to_have_count(3)
        self.shot("planes")
        return "El registro abrió el dashboard y el listado mostró exactamente Mensual, Trimestral y Anual."

    def a02(self):
        self.step("Enviar una contraseña incorrecta como visitante.")
        self.go("/login")
        self.fill(email="demo@gymflow.example", password="ClaveIncorrecta123")
        with self.page.expect_response(lambda r: r.url.endswith("/login") and r.request.method == "POST") as response:
            self.click("Ingresar")
        assert response.value.status == 401
        self.text("Correo o contraseña incorrectos")
        self.shot("clave-incorrecta")
        self.step("Ingresar con la clave de la cuenta demo.")
        self.login("demo")
        self.shot("sesion-valida")
        self.step("Pulsar Salir e intentar abrir el dashboard.")
        self.click("Salir")
        self.go("/dashboard")
        self.page.wait_for_url("**/login")
        expect(self.page.locator("[name=password]")).to_be_visible()
        self.shot("sesion-cerrada")
        return "El intento incorrecto devolvió 401 y el aviso esperado. La clave válida abrió el dashboard y cerrar sesión volvió a protegerlo."

    def a03(self):
        self.step("Ingresar como personal y abrir Socios.")
        self.login("staff")
        self.click("Socios", "link")
        self.text("Socio Activo A")
        self.shot("personal-socios")
        self.step("Abrir la página administrativa Personal con la cuenta de staff.")
        assert self.go("/staff").status == 403
        self.text("No tienes permiso")
        self.shot("personal-403")
        self.step("Abrir una sesión de socio, revisar su membresía e intentar abrir el dashboard.")
        self.fresh()
        self.login("socio")
        self.text("Socio Activo A")
        self.text("Vigente hasta")
        self.go("/dashboard")
        self.page.wait_for_url("**/my-gym")
        self.text("Socio Activo A")
        self.shot("socio-portal")
        return "Personal pudo abrir Socios y recibió 403 en Personal. El socio vio su membresía y el dashboard redirigió al portal."

    def a04(self):
        self.step("Abrir la portada como visitante y seleccionar el perfil de Gimnasio Demo.")
        self.public(1)
        self.step("Comprobar la ficha, los planes y las clases próximas.")
        self.text("Gimnasio Demo")
        for label in ("Mensual", "Trimestral", "Anual", "Yoga Demostración", "Funcional Demostración"):
            self.text(label)
        self.shot("perfil-publico")
        return "El perfil público mostró Gimnasio Demo, sus tres planes y las dos clases próximas."

    def a05(self):
        self.step("Abrir la inscripción desde la ficha de Gimnasio Demo y completar nombre, plan y credenciales.")
        self.public(1)
        self.click("Inscribirme en este gimnasio", "link")
        self.fill(name="Socio Inscripción UAT", email="inscripcion-uat@gymflow.example",
                  password=PASSWORD, confirm=PASSWORD)
        expect(self.page.locator("[name=plan_id] option:checked")).to_contain_text("Gimnasio Demo · Mensual")
        self.step("Intentar crear la cuenta sin marcar el consentimiento.")
        submissions = []
        def watch(request):
            if request.method == "POST" and "/register" in request.url:
                submissions.append(request.url)
        self.page.on("request", watch)
        self.click("Crear cuenta e inscribirme")
        expect(self.page.locator("[name=consent]")).to_be_focused()
        assert self.page.locator("[name=consent]").evaluate("(el) => el.validity.valueMissing")
        assert "/register" in self.page.url and not submissions
        self.shot("consentimiento-requerido")
        self.page.remove_listener("request", watch)
        self.step("Marcar el consentimiento, reenviar y comprobar el portal.")
        self.page.locator("[name=consent]").check()
        self.click("Crear cuenta e inscribirme")
        self.page.wait_for_url("**/my-gym")
        for label in ("Socio Inscripción UAT", "Gimnasio Demo", "Mensual", "Vigente hasta"):
            self.text(label)
        self.shot("consentimiento-aceptado")
        return "El navegador bloqueó el envío sin consentimiento. Con la casilla marcada se abrió el portal con el plan Mensual y el vencimiento."

    def a06(self):
        self.step("Ingresar como personal, abrir Check-in y registrar Socio Activo A.")
        self.login("staff")
        self.click("Check-in", "link")
        def check(label, result):
            self.page.locator("[name=member_id]").select_option(label=label)
            self.click("Registrar ingreso")
            self.text(result, ".flash")
        check("Socio Activo A", "Ingreso registrado")
        expect(self.page.locator("main li").filter(has_text="Socio Activo A")).to_have_count(1)
        self.shot("ingreso")
        self.step("Repetir el ingreso y comprobar que sigue existiendo una sola fila.")
        check("Socio Activo A", "ya registró su ingreso hoy")
        expect(self.page.locator("main li").filter(has_text="Socio Activo A")).to_have_count(1)
        self.shot("duplicado")
        self.step("Intentar el ingreso de Socio Vencido.")
        check("Socio Vencido (vencido)", "Acceso denegado")
        expect(self.page.locator("main li").filter(has_text="Socio Vencido")).to_have_count(0)
        self.shot("vencido")
        return "Se registró una sola asistencia para el socio activo, el duplicado mostró un aviso y el ingreso vencido fue rechazado."

    def a07(self):
        self.step("Ingresar como personal y abrir Yoga Demostración desde Clases.")
        self.login("staff")
        self.click("Clases", "link")
        self.click("Yoga Demostración", "link")
        def book(name, result):
            self.page.locator("[name=member_id]").select_option(label=name)
            self.click("Reservar")
            self.text(result, ".flash")
        self.step("Reservar para Socio Activo A y comprobar 1/1 cupos.")
        book("Socio Activo A", "Reserva confirmada")
        self.text("1/1 cupos")
        self.shot("cupo-asignado")
        self.step("Intentar una reserva para Socio Activo B con el cupo ocupado.")
        book("Socio Activo B", "no tiene cupos")
        self.text("1/1 cupos")
        self.shot("cupo-agotado")
        self.step("Cancelar la primera reserva y comprobar que el cupo se libera.")
        self.click("Cancelar")
        self.text("Reserva cancelada", ".flash")
        self.text("0/1 cupos")
        self.shot("cupo-liberado")
        self.step("Reservar el cupo liberado para Socio Activo B.")
        book("Socio Activo B", "Reserva confirmada")
        self.text("1/1 cupos")
        expect(self.page.locator("main li").filter(has_text="Socio Activo B")).to_have_count(1)
        self.shot("cupo-reasignado")
        return "El segundo socio no pudo reservar con el cupo ocupado. Después de cancelar, pudo ocupar el cupo liberado."

    def a08(self):
        self.step("Ingresar como admin del gimnasio principal, abrir Chatbot y publicar la pregunta ficticia.")
        self.login("demo")
        self.click("Chatbot", "link")
        form = self.page.locator('form[action$="/add"]')
        form.locator("[name=question]").fill(QUESTION)
        form.locator("[name=answer]").fill("Sí, hay casilleros en Gimnasio Demo.")
        self.click("Agregar al chatbot")
        self.text("Catálogo público actualizado", ".flash.ok")
        self.shot("publicacion")
        self.step("En una sesión de visitante, abrir el chatbot del gimnasio principal y verificar la pregunta, su respuesta y los planes.")
        self.fresh()
        self.public(1)
        self.page.locator(".chatbot-toggle").click()
        self.click(QUESTION)
        self.text("Sí, hay casilleros en Gimnasio Demo.", ".chatbot-panel")
        self.click(PLAN)
        self.text("30.000 CLP", ".chatbot-panel")
        self.shot("catalogo-principal")
        self.step("Abrir el chatbot del gimnasio alterno y verificar su plan y la ausencia de la pregunta publicada en el otro gimnasio.")
        self.public(2)
        self.page.locator(".chatbot-toggle").click()
        self.click(PLAN)
        self.text("Plan Alterno", ".chatbot-panel")
        expect(self.page.get_by_role("button", name=QUESTION, exact=True)).to_have_count(0)
        expect(self.page.locator(".chatbot-panel")).not_to_contain_text("30.000 CLP")
        self.shot("catalogo-alterno")
        return "La pregunta y su respuesta solo aparecieron en Gimnasio Demo. El catálogo alterno mostró su propio plan."

CASES = [
    ("A01", "Registrar un gimnasio", "Visitante y correo nuevo.", "Dashboard y tres planes iniciales."),
    ("A02", "Validar inicio y cierre de sesión", "Visitante y credenciales del admin de la demo.", "Aviso de clave incorrecta, ingreso con la clave correcta y protección del dashboard al salir."),
    ("A03", "Comprobar accesos por rol", "Cuentas de staff y socio en sesiones independientes.", "Staff ve Socios y recibe 403 en Personal. El socio ve su portal y vuelve a él al abrir el dashboard."),
    ("A04", "Consultar un perfil público", "Visitante y gimnasio de demo con planes y clases.", "Se muestran la ficha, los planes y las clases próximas."),
    ("A05", "Inscribir a un socio con consentimiento", "Visitante, plan disponible y correo ficticio nuevo.", "El envío se bloquea sin consentimiento. Al aceptarlo se muestra el portal con el plan y vencimiento."),
    ("A06", "Validar asistencia", "Staff, socio activo sin ingreso previo y socio vencido.", "Un solo ingreso para el activo, aviso de duplicado y rechazo del vencido."),
    ("A07", "Comprobar cupo y cancelación", "Staff, dos socios activos y una clase con un cupo libre.", "Se rechaza la segunda reserva y la cancelación libera el cupo."),
    ("A08", "Comprobar separación del chatbot", "Dos gimnasios con planes distintos y admin del principal.", "La pregunta solo aparece en el gimnasio principal y cada perfil muestra sus planes."),
]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory() as folder:
        database = str(Path(folder) / "uat.db")
        demo = subprocess.check_output([sys.executable, "seed.py"],
                                       env=dict(os.environ, DATABASE_PATH=database, PYTHONIOENCODING="utf8"),
                                       encoding="utf8")
        accounts = dict(re.findall(r": (\S+@gymflow\.example) / (\S+)", demo))
        server = make_server("127.0.0.1", 0, create_app({"DATABASE": database}),
                             threaded=True, request_handler=Quiet)
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ["GYMFLOW_CHROME"])
                version = browser.version
                for ident, objective, pre, expected in CASES:
                    record = dict(id=ident, objetivo=objective, precondiciones=pre,
                                  esperado=expected, pasos=[], capturas=[])
                    run = Run(browser, f"http://127.0.0.1:{server.server_port}", accounts, record)
                    run.fresh()
                    try:
                        record["obtenido"] = getattr(run, ident.lower())()
                        record["estado"] = "Aprobado"
                    except AssertionError as error:
                        record.update(estado="Rechazado", obtenido=str(error) or "La comprobación no se cumplió.")
                        run.shot("incidencia")
                    except Exception as error:
                        record.update(estado="Bloqueado", obtenido=f"{type(error).__name__}: {error}")
                        run.shot("incidencia")
                    finally:
                        for context in run.contexts:
                            context.close()
                    results.append(record)
                    print(ident, record["estado"], record["obtenido"])
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
    (OUT / "resultados.json").write_text(
        json.dumps({"navegador": f"Chrome {version}", "escenarios": results}, ensure_ascii=False, indent=2),
        encoding="utf8")


if __name__ == "__main__":
    main()
