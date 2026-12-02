"""Casos límite del lector local de respaldos del chatbot."""
import json
import tempfile
import unittest
from pathlib import Path

from app import read_legacy_faqs


class RespaldoFAQ(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "preguntas.json"

    def read(self, data):
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        return read_legacy_faqs(self.path)

    def test_acepta_el_limite_de_cuarenta_preguntas(self):
        valid = [dict(id=str(i), question="Q" * 160, answer="á" * 1200) for i in range(40)]
        self.assertEqual(self.read(valid), valid)

    def test_rechaza_un_catalogo_vacio_o_con_mas_de_cuarenta_preguntas(self):
        item = dict(id="1", question="Pregunta", answer="Respuesta")
        for invalid in ([], [dict(item, id=str(i)) for i in range(41)]):
            with self.subTest(size=len(invalid)):
                with self.assertRaisesRegex(RuntimeError, "entre 1 y 40"):
                    self.read(invalid)

    def test_distingue_json_corrupto(self):
        self.path.write_text("[{", encoding="utf8")
        with self.assertRaisesRegex(RuntimeError, "JSON válido"):
            read_legacy_faqs(self.path)

    def test_rechaza_campos_vacios_o_fuera_del_limite(self):
        valid = dict(id="1", question="Pregunta", answer="Respuesta")
        for field, value in (("id", "x" * 51), ("question", " "), ("answer", "a" * 1201)):
            with self.subTest(field=field):
                with self.assertRaisesRegex(RuntimeError, "estructura inválida"):
                    self.read([dict(valid, **{field: value})])

    def test_rechaza_identificadores_duplicados(self):
        with self.assertRaisesRegex(RuntimeError, "identificadores duplicados"):
            self.read([dict(id="a", question=q, answer="Respuesta") for q in ("Primera", "Segunda")])
