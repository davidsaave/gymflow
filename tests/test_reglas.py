"""Pruebas unitarias para reglas independientes de Flask y SQLite."""
import unittest

from app import clean, password_error, today, now


class Reglas(unittest.TestCase):
    def test_largo_y_composicion_contrasena(self):
        self.assertIsNotNone(password_error("abc123"))
        self.assertIsNotNone(password_error("1234567890"))
        self.assertIsNotNone(password_error("abcdefghij"))
        self.assertIsNone(password_error("abcdefghi1"))

    def test_normalizacion_en_limite(self):
        self.assertEqual(clean("  Socio\t de   Prueba ", 8), "Socio de")
        self.assertEqual(clean(None, 8), "")

    def test_fecha_usa_reloj_de_aplicacion(self):
        self.assertEqual(today(), now().date())
