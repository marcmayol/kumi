"""Pruebas del canal «app» (una API de webhooks como n8n), sin red: el servidor se simula.

    uv run python -m unittest discover -s pruebas
"""
import io
import json
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from kumi import canales, nucleo
from kumi.config import CFG

CANAL = {"tipo": "app", "base": "https://n8n.ejemplo/webhook/kumi-tasks/", "clave": "clave-de-prueba"}


class Respuesta(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Servidor:
    """Hace de n8n: guarda lo que le piden y contesta lo que toque según la ruta."""

    def __init__(self, respuestas=None, eventos='{"ok": true, "id": "pagina-1"}', recogida='{"ok": true}'):
        self.peticiones = []
        self.cuerpos = {"respuestas": respuestas if respuestas is not None else "[]",
                        "eventos": eventos, "respuestas/recogida": recogida}

    def __call__(self, req: urllib.request.Request, timeout=None):
        ruta = req.full_url.split("/kumi-tasks/", 1)[1]
        cuerpo = json.loads(req.data) if req.data else None
        self.peticiones.append({"ruta": ruta, "metodo": req.get_method(), "cuerpo": cuerpo,
                                "clave": req.get_header("X-kumi-clave")})
        return Respuesta(self.cuerpos[ruta].encode())

    def de(self, ruta):
        return [p for p in self.peticiones if p["ruta"] == ruta]


class ConCanal(unittest.TestCase):
    def setUp(self):
        self.canales = mock.patch.object(CFG, "canales", {"escritorio": {}, "app": dict(CANAL)})
        self.enrutado = mock.patch.object(CFG, "enrutado", {"aviso": ["escritorio"], "pr_humana": ["app"],
                                                            "pregunta": ["app"], "cliente": []})
        self.canales.start()
        self.enrutado.start()
        self.addCleanup(self.canales.stop)
        self.addCleanup(self.enrutado.stop)

    def servidor(self, **kw) -> Servidor:
        s = Servidor(**kw)
        p = mock.patch("urllib.request.urlopen", s)
        p.start()
        self.addCleanup(p.stop)
        return s


class Eventos(ConCanal):
    def test_pr_humana_manda_el_evento_con_la_clave_y_sin_vacios(self):
        s = self.servidor()
        fallos = canales.avisar("pr_humana", "PR humana: revisa y aprueba", "- riesgo nivel 2", tarea="20261201-1-x",
                                datos={"proyecto": "x", "rama": "kumi/20261201-1-x", "riesgo": "alto",
                                       "diff": "diff --git a/f b/f", "enlace": None, "tareaNotion": ""})
        self.assertEqual(fallos, [])
        [p] = s.de("eventos")
        self.assertEqual(p["metodo"], "POST")
        self.assertEqual(p["clave"], "clave-de-prueba")
        self.assertEqual(p["cuerpo"]["tipo"], "pr")
        self.assertEqual(p["cuerpo"]["kumiId"], "20261201-1-x")
        self.assertEqual(p["cuerpo"]["riesgo"], "alto")
        self.assertEqual(p["cuerpo"]["diff"], "diff --git a/f b/f")
        self.assertNotIn("enlace", p["cuerpo"])
        self.assertNotIn("tareaNotion", p["cuerpo"])

    def test_diff_enorme_se_recorta(self):
        s = self.servidor()
        canales.app(CANAL, "t", "r", tipo="pr_humana", tarea="a", datos={"diff": "x" * 300_000})
        self.assertLess(len(s.de("eventos")[0]["cuerpo"]["diff"]), 191_000)

    def test_los_avisos_normales_no_van_a_la_app(self):
        s = self.servidor()
        canales.app(CANAL, "Tarea parada", "…", tipo="aviso", tarea="a")
        self.assertEqual(s.peticiones, [])

    def test_cuerpo_vacio_es_un_fallo(self):
        # n8n responde 200 vacío cuando el flujo se rompe a mitad (sin acceso a Notion).
        self.servidor(eventos="")
        fallos = canales.avisar("pr_humana", "t", "r", tarea="a")
        self.assertEqual(len(fallos), 1)
        self.assertIn("vacío", fallos[0])

    def test_sin_ok_es_un_fallo(self):
        self.servidor(eventos='{"error": "lo que sea"}')
        self.assertEqual(len(canales.avisar("pregunta", "t", "r", tarea="a")), 1)

    def test_terminada_va_por_aviso_si_no_tiene_enrutado(self):
        self.assertEqual(canales.rutas("terminada"), ["escritorio"])
        with mock.patch.object(CFG, "enrutado", {"aviso": ["escritorio"], "terminada": ["app", "escritorio"]}):
            self.assertEqual(canales.rutas("terminada"), ["app", "escritorio"])

    def test_abrir_pr_solo_si_un_canal_lo_pide(self):
        self.assertFalse(canales.quiere_pr_github("pr_humana"))
        CFG.canales["app"]["abrir_pr"] = True
        self.assertTrue(canales.quiere_pr_github("pr_humana"))
        self.assertFalse(canales.quiere_pr_github("aviso"))

    def test_clave_en_un_fichero_fuera_del_repo(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "clave"
            f.write_text("secreta\n", encoding="utf-8")
            self.assertEqual(canales._secreto({"clave_archivo": str(f)}, "clave"), "secreta")
            self.assertEqual(canales._secreto({"clave_archivo": str(Path(d) / "no-existe")}, "clave"), "")


class Recogida(ConCanal):
    def test_marca_recogida_solo_lo_que_se_aplica(self):
        s = self.servidor(respuestas=json.dumps([
            {"id": "p1", "kumiId": "t1", "tipo": "pr", "accion": "aprobar", "comentario": ""},
            {"id": "p2", "kumiId": "t2", "tipo": "pr", "accion": "cambios", "comentario": "más grande"}]))
        aplicadas = []

        def aplicar(r):
            if r["id"] == "p2":
                raise RuntimeError("no se pudo")
            aplicadas.append(r["id"])

        fallos = canales.recoger_app(aplicar)
        self.assertEqual(aplicadas, ["p1"])
        self.assertEqual([p["cuerpo"] for p in s.de("respuestas/recogida")], [{"id": "p1"}])
        self.assertEqual(len(fallos), 1)

    def test_respuestas_vacias_no_aplican_nada(self):
        self.servidor(respuestas="")
        llamado = mock.Mock()
        fallos = canales.recoger_app(llamado)
        llamado.assert_not_called()
        self.assertEqual(len(fallos), 1)

    def test_sin_clave_el_canal_queda_apagado_sin_fallar(self):
        s = self.servidor(respuestas=json.dumps([{"id": "p1", "kumiId": "t1", "accion": "aprobar"}]))
        sin_clave = {"app": {"tipo": "app", "base": CANAL["base"], "clave_env": "KUMI_PRUEBA_NO_EXISTE"}}
        with mock.patch.object(CFG, "canales", sin_clave), mock.patch.dict("os.environ", {}, clear=False):
            llamado = mock.Mock()
            self.assertEqual(canales.recoger_app(llamado), [])
            self.assertEqual(canales.avisar("pr_humana", "PR", "cuerpo", tarea="t1"), [])
        llamado.assert_not_called()
        self.assertEqual(s.peticiones, [])

    def test_vista_se_recoge_sin_hacer_nada(self):
        s = self.servidor(respuestas=json.dumps([{"id": "p1", "kumiId": "t1", "accion": "vista"}]))
        self.assertEqual(canales.recoger_app(nucleo.aplicar_respuesta_app), [])
        self.assertEqual([p["cuerpo"] for p in s.de("respuestas/recogida")], [{"id": "p1"}])

    def test_un_objeto_suelto_cuenta_como_lista(self):
        s = self.servidor(respuestas=json.dumps({"id": "p1", "kumiId": "t1", "accion": "aprobar"}))
        llamado = mock.Mock()
        canales.recoger_app(llamado)
        llamado.assert_called_once()
        self.assertEqual(len(s.de("respuestas/recogida")), 1)


class AplicarRespuesta(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for nombre, valor in (("TAREAS", Path(d.name)), ("lanzar_aparte", mock.Mock(return_value=1)),
                              ("descartar", mock.Mock())):
            p = mock.patch.object(nucleo, nombre, valor)
            p.start()
            self.addCleanup(p.stop)

    def tarea(self, tid="t1", **extra):
        t = {"id": tid, "estado": "pr_humana", "raiz": "D:/x", "texto": "algo", "padre": None, **extra}
        (nucleo.TAREAS / tid).mkdir()
        nucleo.guardar(t)
        return t

    def test_aprobar_lanza_kumi_aprobar(self):
        self.tarea()
        self.assertEqual(nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "accion": "aprobar"}), "aprobar")
        orden = nucleo.lanzar_aparte.call_args.args[0]
        self.assertEqual(orden[-2:], ["aprobar", "t1"])
        self.assertEqual(nucleo.cargar("t1")["respuesta_app"], "p1")

    def test_cambios_lanza_rechazar_con_el_comentario(self):
        self.tarea()
        nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "accion": "cambios", "comentario": "botón rojo"})
        self.assertEqual(nucleo.lanzar_aparte.call_args.args[0][-3:], ["rechazar", "t1", "botón rojo"])

    def test_cambios_sin_comentario_no_se_recoge(self):
        self.tarea()
        with self.assertRaises(RuntimeError):
            nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "accion": "cambios", "comentario": " "})
        nucleo.lanzar_aparte.assert_not_called()

    def test_rechazar_descarta(self):
        self.tarea()
        self.assertEqual(nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "accion": "rechazar"}), "descartada")
        nucleo.descartar.assert_called_once()
        nucleo.lanzar_aparte.assert_not_called()

    def test_dos_veces_la_misma_respuesta_no_publica_dos_veces(self):
        self.tarea()
        r = {"id": "p1", "kumiId": "t1", "accion": "aprobar"}
        nucleo.aplicar_respuesta_app(r)
        self.assertEqual(nucleo.aplicar_respuesta_app(r), "ya resuelta")
        self.assertEqual(nucleo.lanzar_aparte.call_count, 1)

    def test_tarea_ya_resuelta_en_el_pc(self):
        self.tarea(estado="publicada")
        self.assertEqual(nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "accion": "aprobar"}), "ya resuelta")
        nucleo.lanzar_aparte.assert_not_called()

    def test_tarea_que_no_existe_no_se_recoge(self):
        with self.assertRaises(RuntimeError):
            nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "no-existe", "accion": "aprobar"})

    def test_responder_si_aprueba_las_propuestas_de_regla(self):
        self.tarea(estado="publicada", propuestas_regla=[{"id": "m1"}, {"id": "m2"}])
        with mock.patch.object(nucleo, "propuestas_regla", return_value=[{"id": "m1"}]), \
                mock.patch.object(nucleo, "regla_resolver") as resolver:
            nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "tipo": "pregunta", "accion": "responder",
                                          "comentario": "Sí, adelante"})
        resolver.assert_called_once_with("m1", True)

    def test_responder_otra_cosa_deja_las_propuestas_abiertas(self):
        self.tarea(estado="publicada", propuestas_regla=[{"id": "m1"}])
        with mock.patch.object(nucleo, "propuestas_regla", return_value=[{"id": "m1"}]), \
                mock.patch.object(nucleo, "regla_resolver") as resolver:
            hecho = nucleo.aplicar_respuesta_app({"id": "p1", "kumiId": "t1", "tipo": "pregunta",
                                                  "accion": "responder", "comentario": "depende del proyecto"})
        resolver.assert_not_called()
        self.assertIn("apuntada", hecho)

    def test_datos_del_evento(self):
        self.tarea("padre", estado="rechazada_humano", notion="pagina-notion")
        t = self.tarea("hija", padre="padre", rama="kumi/x", riesgo={"nivel": 2}, pr_github="https://github.com/a/b/pull/3")
        d = nucleo.datos_evento(t, "aviso")
        self.assertEqual(d["tareaNotion"], "pagina-notion")
        self.assertEqual(d["riesgo"], "alto")
        self.assertEqual(d["proyecto"], "x")
        self.assertEqual(d["enlace"], "https://github.com/a/b/pull/3")
        self.assertNotIn("diff", d)


class Oficina(ConCanal):
    def test_lo_que_hace_la_oficina_llega_como_terminada(self):
        from kumi import recepcion
        s = self.servidor()
        CFG.enrutado["terminada"] = ["app"]
        item = {"id": "pagina-1", "titulo": "Instalador", "categoria": "Desarrollo", "app": None}
        self.assertEqual(recepcion.avisar_oficina(item, "Listo", "Hecho: release 0.2.0"), [])
        [p] = s.de("eventos")
        self.assertEqual(p["cuerpo"]["tipo"], "terminada")
        self.assertEqual(p["cuerpo"]["tareaNotion"], "pagina-1")
        self.assertEqual(p["cuerpo"]["proyecto"], "Desarrollo")

    def test_si_sigue_en_progreso_no_va_a_la_app(self):
        from kumi import recepcion
        s = self.servidor()
        CFG.enrutado["aviso"] = ["app"]
        recepcion.avisar_oficina({"id": "p", "titulo": "x"}, "En progreso", "falta algo")
        self.assertEqual(s.de("eventos"), [])


if __name__ == "__main__":
    unittest.main()


class PrEntendible(unittest.TestCase):
    """Las PR humanas se tienen que entender en el móvil sin abrir el diff (Marc no entendía «rama X, diff Y»)."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.raiz = Path(d.name) / "repo"
        self.raiz.mkdir()
        for orden in (["init", "-q", "-b", "main"], ["config", "user.email", "k@k"], ["config", "user.name", "k"]):
            nucleo.git(*orden, cwd=self.raiz)
        (self.raiz / "a.txt").write_text("hola\n", encoding="utf-8")
        nucleo.git("add", "-A", cwd=self.raiz)
        nucleo.git("commit", "-q", "-m", "base", cwd=self.raiz)
        nucleo.git("switch", "-q", "-c", "kumi/t1", cwd=self.raiz)
        for nombre, valor in (("TAREAS", Path(d.name) / "tareas"), ("avisar", mock.Mock())):
            p = mock.patch.object(nucleo, nombre, valor)
            p.start()
            self.addCleanup(p.stop)
        (nucleo.TAREAS / "t1").mkdir(parents=True)
        self.t = {"id": "t1", "estado": "produciendo", "raiz": str(self.raiz), "base": "main", "rama": "kumi/t1",
                  "texto": "Pon el botón en rojo\n\nDetalles largos…", "padre": None,
                  "pasos": [{"papel": "factoria", "nombre": "web", "estado": "ok", "resumen": "He puesto el botón rojo."},
                            {"papel": "test", "nombre": "web", "estado": "ok", "resumen": "bien"},
                            {"papel": "test", "nombre": "cyber", "estado": "fallo", "resumen": "mal"}]}

    def test_explica_que_se_pidio_que_cambia_y_por_que(self):
        (self.raiz / "boton.css").write_text("a{color:red}\n", encoding="utf-8")
        nucleo.git("add", "-A", cwd=self.raiz)
        nucleo.git("commit", "-q", "-m", "rojo", cwd=self.raiz)
        texto = nucleo.explicar_pr(self.t, ["la receta de publicación (x.toml) es provisional"])
        self.assertIn("Qué pediste: Pon el botón en rojo", texto)
        self.assertIn("He puesto el botón rojo.", texto)
        self.assertIn("- boton.css", texto)
        self.assertIn("fallan cyber", texto)
        self.assertIn("primeras veces que Kumi publica", texto)
        self.assertNotIn("Detalles largos", texto)

    def test_sin_cambios_no_hay_pr(self):
        self.assertTrue(nucleo.sin_cambios(self.t, self.raiz))
        self.assertEqual(self.t["estado"], "sin_cambios")
        args = nucleo.avisar.call_args
        self.assertIn("Sin cambios", args.args[1])
        self.assertNotEqual(args.kwargs.get("tipo"), "pr_humana")

    def test_con_cambios_sigue(self):
        (self.raiz / "b.txt").write_text("x\n", encoding="utf-8")
        nucleo.git("add", "-A", cwd=self.raiz)
        nucleo.git("commit", "-q", "-m", "b", cwd=self.raiz)
        self.assertFalse(nucleo.sin_cambios(self.t, self.raiz))
        nucleo.avisar.assert_not_called()


class Destino(unittest.TestCase):
    """Una tarea ya encaminada no se vuelve a pensar: la página manda, y si no, lo decidido la primera vez."""

    def setUp(self):
        from kumi import recepcion
        self.r = recepcion
        for nombre, valor in (("repos_conocidos", mock.Mock(return_value={"Omoikane": "D:/Omoikane"})),
                              ("proyecto_de", mock.Mock(return_value="D:/Omoikane"))):
            p = mock.patch.object(recepcion, nombre, valor)
            p.start()
            self.addCleanup(p.stop)

    def test_la_pagina_dice_oficina(self):
        self.assertIsNone(self.r.destino_de({}, "Post del día 15\nKumi: oficina\n", None))
        self.r.proyecto_de.assert_not_called()

    def test_la_pagina_dice_el_repo_por_nombre(self):
        self.assertEqual(self.r.destino_de({}, "destino: «omoikane»", None), "D:/Omoikane")
        self.r.proyecto_de.assert_not_called()

    def test_lo_decidido_la_primera_vez_se_repite(self):
        self.assertIsNone(self.r.destino_de({}, "algo", {"destino": "oficina"}))
        self.assertEqual(self.r.destino_de({}, "algo", {"destino": "D:/Omoikane"}), "D:/Omoikane")
        self.r.proyecto_de.assert_not_called()

    def test_sin_nada_decide_el_modelo(self):
        self.assertEqual(self.r.destino_de({}, "algo", {"resultado": "pr_humana"}), "D:/Omoikane")
        self.r.proyecto_de.assert_called_once()

    def test_repo_desconocido_no_vale(self):
        self.r.destino_de({}, "Kumi: D:/NoExiste", None)
        self.r.proyecto_de.assert_called_once()
