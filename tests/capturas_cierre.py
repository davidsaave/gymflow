"""Genera las cuatro capturas E4 desde una base ficticia y Chrome local."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from app import create_app
from tests.rendimiento import server_for


def main():
    output=Path("docs/evidencias/capturas-cierre")
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        database=str(Path(directory)/"demo.db")
        credentials=subprocess.check_output([sys.executable,"seed.py"],encoding="utf8",
                        env=dict(os.environ,DATABASE_PATH=database,PYTHONIOENCODING="utf8"))
        password=re.search(r"demo@gymflow\.example / (\S+)",credentials)[1]
        with server_for(create_app({"DATABASE":database})) as url, sync_playwright() as playwright:
            browser=playwright.chromium.launch(executable_path=os.environ["GYMFLOW_CHROME"])
            page=browser.new_page(viewport={"width":1366,"height":900})
            page.goto(url+"/login")
            page.locator("[name=email]").fill("demo@gymflow.example")
            page.locator("[name=password]").fill(password)
            page.get_by_role("button",name="Ingresar",exact=True).click()
            page.wait_for_url("**/dashboard")
            page.get_by_role("link",name="Check-in",exact=True).click()
            page.locator("[name=member_id]").select_option(label="Socio Activo A")
            page.get_by_role("button",name="Registrar ingreso",exact=True).click()
            expect(page.locator(".flash.ok")).to_contain_text("Ingreso registrado")
            for path,name,label in (
                ("/dashboard","dashboard","Asistencias de hoy"),
                ("/members","socios","Socio Activo A"),
                ("/classes","clases","Yoga Demostración"),
                ("/chatbot/faqs","catalogo","Preguntas del chatbot"),
            ):
                assert page.goto(url+path).status==200
                expect(page.locator("main")).to_contain_text(label)
                if name=="dashboard":
                    expect(page.locator(".stat").filter(has_text="Asistencias de hoy").locator("span")).to_have_text("1")
                if name=="catalogo":
                    assert page.locator("form textarea[name=answer]").first.input_value().strip()
                page.screenshot(path=output/(name+".png"))
            browser.close()
    print("Cuatro capturas de GymFlow local guardadas.")


if __name__=="__main__":
    main()
