"""Valida el prototipo con Chromium y captura solo datos ficticios."""
import os
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from app import create_app


def main():
    shots = Path("docs/evidencias/capturas")
    shots.mkdir(parents=True, exist_ok=True)
    errors = []
    bad_responses = []
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app({"DATABASE": str(Path(tmp) / "browser.db")})
        server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("GYMFLOW_CHROME"))
                page = browser.new_page(viewport={"width": 1366, "height": 900})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text)
                        if message.type == "error" and "status of 401" not in message.text else None)
                page.on("response", lambda response: bad_responses.append(response.status)
                        if response.status >= 400 else None)
                page.goto(url + "/register")
                page.locator('[name=gym_name]').fill("Gimnasio Prueba")
                page.locator('[name=email]').fill("admin@example.invalid")
                page.locator('[name=password]').fill("PruebaGym1234")
                page.locator('[name=confirm]').fill("PruebaGym1234")
                page.locator('button[type=submit]').click()
                page.wait_for_url("**/dashboard")
                page.screenshot(path=shots / "dashboard.png")
                page.goto(url + "/members")
                page.screenshot(path=shots / "socios.png")
                page.goto(url + "/classes")
                page.screenshot(path=shots / "clases.png")
                page.goto(url + "/chatbot/faqs")
                page.screenshot(path=shots / "catalogo.png")
                page.locator('form[action="/logout"] button').click()
                page.goto(url + "/login")
                page.locator('[name=email]').fill("admin@example.invalid")
                page.locator('[name=password]').fill("invalida")
                page.locator('button[type=submit]').click()
                expect(page.locator("main")).to_contain_text("Correo o contraseña incorrectos")
                page.screenshot(path=shots / "login-error.png")
                page.locator('[name=email]').fill("admin@example.invalid")
                page.locator('[name=password]').fill("PruebaGym1234")
                page.locator('button[type=submit]').click()
                page.wait_for_url("**/dashboard")
                page.locator('form[action="/logout"] button').click()
                page.goto(url + "/gyms/1")
                page.locator(".chatbot-toggle").click()
                page.get_by_role("button", name="¿Qué planes ofrecen y cuánto cuestan?").click()
                expect(page.locator(".chatbot-panel")).to_contain_text("30.000 CLP")
                page.screenshot(path=shots / "perfil-chatbot.png")
                mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True,
                                          has_touch=True)
                mobile.goto(url + "/gyms/1")
                assert mobile.evaluate("document.documentElement.scrollWidth") <= 390
                mobile.screenshot(path=shots / "perfil-movil.png")
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
    assert bad_responses == [401], bad_responses
    assert not errors, errors
    print("Playwright OK: registro, dashboard, socios, clases, catálogo, logout, "
          "error de login, login válido, chatbot público y perfil móvil.")


if __name__ == "__main__":
    main()
