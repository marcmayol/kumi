"""Pruebas de la receta de publicación que Kumi guarda en TOML.

    uv run python -m unittest discover -s pruebas
"""
import tomllib
import unittest

from kumi.nucleo import toml_simple


class TomlSimple(unittest.TestCase):
    def test_sin_code_no_escribe_null(self):
        # Lo que detecta detectar_receta en un proyecto con versión pero sin versionCode (Cargo, npm…).
        receta = {"merge": True, "push": True, "pasos": [],
                  "version": {"fichero": "Cargo.toml", "code": None, "name": r'version = "([\w.\-]+)"'}}
        texto = toml_simple(receta)
        self.assertNotIn("null", texto)
        leida = tomllib.loads(texto)
        self.assertNotIn("code", leida["version"])
        self.assertEqual(leida["version"]["fichero"], "Cargo.toml")
        self.assertEqual(leida["version"]["name"], receta["version"]["name"])

    def test_none_arriba_tambien_se_omite(self):
        leida = tomllib.loads(toml_simple({"merge": True, "push_a": None}))
        self.assertEqual(leida, {"merge": True})

    def test_ida_y_vuelta_con_todo(self):
        receta = {"merge": True, "push": False, "pasos": ["echo «hola»"],
                  "version": {"fichero": "gradle.properties", "code": r"appVersionCode=(\d+)",
                              "name": r"appVersionName=([\w.\-]+)"}}
        self.assertEqual(tomllib.loads(toml_simple(receta)), receta)


if __name__ == "__main__":
    unittest.main()
