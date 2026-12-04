import re
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from app import create_app


def main(chrome):
    with TemporaryDirectory() as directory:
        app = create_app({"TESTING": True, "DATABASE": str(Path(directory) / "browser.db")})
        server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=chrome)
                admin = browser.new_page()
                guest = browser.new_page(viewport={"width": 390, "height": 844},
                                         is_mobile=True, has_touch=True)
                admin.goto(url + "/register")
                admin.locator('[name=gym_name]').fill("Gimnasio QA")
                admin.locator('[name=email]').fill("admin@example.invalid")
                for field in ("password", "confirm"):
                    admin.locator(f'[name={field}]').fill("GymFlowQA123")
                admin.get_by_role("button", name="Crear gimnasio").click()
                admin.wait_for_url("**/dashboard")

                guest.goto(url)
                expect(guest.locator("#plans")).to_contain_text("30.000 CLP")
                assert guest.evaluate("document.documentElement.scrollWidth") <= 390
                guest.get_by_role("button", name="Ayuda").click()
                price_question = guest.get_by_role("button", name="¿Qué planes ofrecen y cuánto cuestan?")
                price_question_name = price_question.inner_text()
                price_question.click()
                messages = guest.locator(".chatbot-message.bot")
                expect(messages.last).to_contain_text("30.000 CLP")

                second_admin = browser.new_page()
                second_admin.goto(url + "/register")
                second_admin.locator('[name=gym_name]').fill("Segundo gimnasio QA")
                second_admin.locator('[name=email]').fill("admin2@example.invalid")
                for field in ("password", "confirm"):
                    second_admin.locator(f'[name={field}]').fill("GymFlowQA123")
                second_admin.get_by_role("button", name="Crear gimnasio").click()
                second_admin.wait_for_url("**/dashboard")
                second_admin.goto(url + "/plans")
                second_plan = second_admin.locator('form[action="/plans"]')
                second_plan.locator('[name=name]').fill("Plan exclusivo segundo gimnasio")
                second_plan.locator('[name=price]').fill("8900")
                second_plan.locator('[name=duration_days]').fill("12")
                second_plan.get_by_role("button", name="Crear plan").click()
                guest.get_by_role("button", name="Actualizar gimnasios").click()
                gym_select = guest.get_by_label("Gimnasio", exact=True).last
                expect(gym_select.locator("option")).to_have_count(2)
                gym_select.select_option(label="Segundo gimnasio QA")
                price_question.click()
                expect(messages.last).to_contain_text("Plan exclusivo segundo gimnasio: $8.900 CLP")
                gym_select.select_option(label="Gimnasio QA")
                price_question.click()
                expect(messages.last).to_contain_text("30.000 CLP")
                expect(messages.last).not_to_contain_text("Plan exclusivo segundo gimnasio")

                admin.goto(url + "/plans")
                new_plan = admin.locator('form[action="/plans"]')
                new_plan.locator('[name=name]').fill("Plan de prueba")
                new_plan.locator('[name=price]').fill("27000")
                new_plan.locator('[name=duration_days]').fill("45")
                new_plan.locator('[name=benefits]').fill("Evaluación inicial")
                new_plan.locator('[name=services]').fill("Clases guiadas")
                new_plan.get_by_role("button", name="Crear plan").click()
                expect(admin.get_by_text(re.compile("Plan de prueba ·"))).to_be_visible()
                price_question.click()
                expect(messages.last).to_contain_text("Plan de prueba: $27.000 CLP")
                guest.reload()
                card = guest.locator("#plans article").filter(has_text="Plan de prueba")
                expect(card).to_contain_text("Evaluación inicial")
                expect(card).to_contain_text("Clases guiadas")

                edit_summary = admin.locator("summary").filter(has_text="Plan de prueba")
                edit_summary.click()
                edit_plan = admin.locator('details[open] form').first
                edit_plan.locator('[name=price]').fill("26000")
                edit_plan.get_by_role("button", name="Guardar cambios").click()
                expect(edit_summary).to_contain_text("26.000")
                guest.get_by_role("button", name="Ayuda").click()
                price_question.click()
                expect(messages.last).to_contain_text("Plan de prueba: $26.000 CLP")
                guest.get_by_role("button", name="¿Qué beneficios y servicios incluye cada plan?").click()
                expect(messages.last).to_contain_text("Clases guiadas")
                guest.get_by_role("button", name="¿Qué plan me conviene por precio o duración?").click()
                expect(messages.last).to_contain_text("Menor precio: Plan de prueba")
                guest.reload()
                expect(card).to_contain_text("26.000 CLP")
                card.get_by_role("link", name="Elegir plan").click()
                expect(guest.locator('[name=plan_id] option:checked')).to_contain_text("Plan de prueba")
                guest.locator('[name=name]').fill("Persona de prueba")
                guest.locator('[name=email]').fill("socio@example.invalid")
                for field in ("password", "confirm"):
                    guest.locator(f'[name={field}]').fill("GymFlowQA123")
                guest.locator('[name=consent]').check()
                guest.get_by_role("button", name="Crear cuenta e inscribirme").click()
                guest.wait_for_url("**/my-gym")
                expect(guest.locator("main")).to_contain_text("Plan de prueba")

                edit_summary.click()
                edit_plan.locator('[name=active]').select_option("0")
                edit_plan.get_by_role("button", name="Guardar cambios").click()
                expect(edit_summary).to_contain_text("Inactivo")
                guest = browser.new_page()
                price_question = guest.get_by_role("button", name=price_question_name)
                messages = guest.locator(".chatbot-message.bot")
                guest.goto(url)
                expect(guest.locator("#plans")).not_to_contain_text("Plan de prueba")
                guest.get_by_role("button", name="Ayuda").click()
                price_question.click()
                expect(messages.last).to_contain_text("Mensual")
                expect(messages.last).not_to_contain_text("Plan de prueba")
                for path in ("/members", "/checkin", "/audit", "/plans", "/my-gym"):
                    guest.goto(url + path)
                    guest.wait_for_url("**/login**")
                browser.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    import sys

    main(sys.argv[1] if len(sys.argv) > 1 else None)
