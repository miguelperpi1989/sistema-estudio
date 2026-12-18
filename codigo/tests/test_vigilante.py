"""Pruebas sin red, sin Llavero y sin Telegram.

Correr desde codigo/:  ../.venv/bin/python -m unittest -v tests.test_vigilante
"""

import copy
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import carpetas
import cola
import publicar
import resumen
import telegram_bot
import vigilante
from adaptadores import google_drive, moodle_api

CAMPUS = "https://campus.ejemplo.test"


def url_mod(i, destino, nombre="Video", modificado=100):
    return {"id": i, "name": nombre, "modname": "url", "url": f"{CAMPUS}/mod/url/view.php?id={i}",
            "contents": [{"type": "url", "filename": nombre, "fileurl": destino,
                          "timemodified": modificado}]}


def pdf_mod(i, nombre="Guía", modificado=100):
    return {"id": i, "name": nombre, "modname": "resource",
            "url": f"{CAMPUS}/mod/resource/view.php?id={i}",
            "contents": [{"type": "file", "filename": "apunte.pdf", "filesize": 10,
                          "fileurl": f"{CAMPUS}/webservice/pluginfile.php/1/apunte.pdf?forcedownload=1",
                          "timemodified": modificado}]}


class CampusFalso(moodle_api.MoodleAPI):
    """El adaptador real, con las respuestas de la API simuladas."""

    def __init__(self):
        super().__init__(CAMPUS, "ninguna", pausa=0)
        self.cursos = [{"id": 7, "fullname": "Python &amp; Datos", "shortname": "py"}]
        self.modulos = [url_mod(1, "https://youtu.be/abc"), pdf_mod(2)]
        self.falla = None

    def llamar(self, funcion, **params):
        if self.falla:
            raise self.falla
        if funcion == "core_webservice_get_site_info":
            return {"userid": 1}
        if funcion == "core_enrol_get_users_courses":
            return copy.deepcopy(self.cursos)
        return [{"name": "Semana 1", "modules": copy.deepcopy(self.modulos)}]


FOLDER = "application/vnd.google-apps.folder"
ENLACE_CARPETA = "https://drive.google.com/drive/folders/AAA?usp=sharing"


def archivo(i, nombre="clase.mp4", md5="1", mime="video/mp4", tamano="2048"):
    return {"id": i, "name": nombre, "mimeType": mime, "size": tamano,
            "md5Checksum": md5, "modifiedTime": "2026-11-01T10:00:00Z"}


class DriveFalso(google_drive.Drive):
    """El adaptador real, con las respuestas de la API simuladas (de a 1 por página)."""

    def __init__(self):
        super().__init__("clave-falsa", pausa=0)
        self.contenido = {"AAA": [archivo("v1"), {"id": "SUB", "name": "Extra", "mimeType": FOLDER}],
                          "SUB": [archivo("p1", "apunte.pdf", mime="application/pdf")]}
        self.falla = None

    def _pedir(self, ruta, params, claves):
        if self.falla:
            raise self.falla
        if ruta != "/files":
            return {"id": ruta}
        archivos = self.contenido[params["q"].split("'")[1]]
        i = int(params.get("pageToken", 0))
        r = {"files": copy.deepcopy(archivos[i:i + 1])}
        if i + 1 < len(archivos):
            r["nextPageToken"] = str(i + 1)
        return r


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "material").mkdir()
        self.config = {
            "raiz_material": str(self.tmp / "material"),
            "destino": str(self.tmp / "Estudio"),
            "campus": {"icaro": {"nombre": "ICARO", "url": CAMPUS,
                                 "carpeta_base": str(self.tmp / "material" / "ICARO")}},
            "materias": [{"nombre": "Python", "campus": "icaro", "curso_id": 7, "activo": True}],
        }
        self.db = cola.abrir(self.tmp / "estado.sqlite")
        self.addCleanup(self.db.close)
        self.campus = CampusFalso()
        self.enviados = []
        self.drive = DriveFalso()

    def correr(self, enviar=None):
        self.enviados.clear()
        return vigilante.ejecutar(self.db, self.config, enviar or self.enviados.append,
                                  adaptador_de=lambda _: self.campus, drive=self.drive)

    def novedades(self):
        return [(n["clase"], n["modulo_id"]) for n in reversed(cola.todas_las_novedades(self.db))]


class Deteccion(Base):
    def test_primera_corrida_solo_registra(self):
        self.assertTrue(self.correr())
        self.assertEqual(self.novedades(), [])
        self.assertEqual(len(self.enviados), 1)  # solo la carpeta creada
        self.assertIn("materia.md", self.enviados[0])
        self.assertIn("Todavía no hay", (self.tmp / "Estudio" / "novedades.md").read_text())

    def test_sin_cambios_no_avisa(self):
        self.correr()
        self.assertTrue(self.correr())
        self.assertEqual(self.enviados, [])

    def test_nuevo_y_modificado_una_sola_vez(self):
        self.correr()
        self.campus.modulos[1] = pdf_mod(2, modificado=200)
        self.campus.modulos.append(url_mod(3, "https://www.youtube.com/watch?v=x", "Clase 2"))
        self.correr()
        self.assertEqual(sorted(self.novedades()), [("modificado", 2), ("nuevo", 3)])
        self.assertEqual(len(self.enviados), 1)
        self.assertIn("1 nuevo, 1 modificado", self.enviados[0])
        self.assertIn("url · YouTube", self.enviados[0])
        md = (self.tmp / "Estudio" / "novedades.md").read_text()
        self.assertIn("[Clase 2](https://www.youtube.com/watch?v=x)", md)
        self.correr()
        self.assertEqual(self.enviados, [])
        self.assertEqual(len(self.novedades()), 2)

    def test_si_falla_telegram_se_reintenta(self):
        self.correr()
        self.campus.modulos.append(url_mod(3, "https://youtu.be/z"))

        def caido(_):
            raise telegram_bot.ErrorTelegram("sin red")

        self.assertFalse(self.correr(caido))
        self.assertTrue(self.correr())
        self.assertEqual(len(self.enviados), 1)

    def test_modulo_no_disponible_es_nuevo_al_abrirse(self):
        self.campus.modulos.append({**url_mod(3, "https://youtu.be/z"), "uservisible": False})
        self.correr()
        self.campus.modulos[2]["uservisible"] = True
        self.correr()
        self.assertEqual(self.novedades(), [("nuevo", 3)])

    def test_modulo_que_vuelve_no_es_nuevo(self):
        self.correr()
        quitado = self.campus.modulos.pop()
        self.correr()
        self.campus.modulos.append(quitado)
        self.correr()
        self.assertEqual(self.novedades(), [])

    def test_ids_y_tokens_variables_no_son_cambios(self):
        self.campus.modulos[1]["description"] = '<p id="a1">Hola <a href="http://x.test/?token=1">x</a></p>'
        self.correr()
        self.campus.modulos[1]["description"] = '<p id="b2">Hola  <a href="http://x.test/?token=2">x</a></p>'
        self.correr()
        self.assertEqual(self.novedades(), [])

    def test_curso_nuevo_avisa_sin_crear_carpeta(self):
        self.correr()
        self.campus.cursos.append({"id": 8, "fullname": "SQL"})
        self.correr()
        self.assertEqual(len(self.enviados), 1)
        self.assertIn("Curso nuevo en ICARO: SQL (id 8)", self.enviados[0])
        self.assertFalse((self.tmp / "material" / "ICARO" / "SQL").exists())

    def test_curso_activado_despues_se_registra_en_silencio(self):
        self.config["materias"][0]["activo"] = False
        self.correr()
        self.config["materias"][0]["activo"] = True
        self.correr()
        self.assertEqual(self.novedades(), [])

    def test_campus_caido_avisa_una_vez_por_dia(self):
        self.campus.falla = moodle_api.ErrorCredenciales("No se pudo entrar")
        self.assertFalse(self.correr())
        self.assertIn("Revisá usuario", self.enviados[0])
        self.assertFalse(self.correr())
        self.assertEqual(self.enviados, [])


class Enlaces(Base):
    def resolver(self, destino, extra=()):
        self.campus.modulos = [url_mod(1, destino), *extra]
        modulos = self.campus.listar_modulos(7)
        return self.campus.resolver_enlace(modulos[0], {m.id: m for m in modulos})

    def test_youtube_y_pdf_directos(self):
        self.assertEqual(self.resolver("https://youtu.be/a")[1], "youtube")
        self.assertEqual(self.resolver("https://x.test/a.PDF?v=1")[1], "pdf")

    def test_enlace_interno_a_otro_url_y_a_un_archivo(self):
        r = self.resolver(f"{CAMPUS}/mod/url/view.php?id=5", [url_mod(5, "https://youtu.be/b")])
        self.assertEqual(r, ("https://youtu.be/b", "youtube"))
        r = self.resolver(f"{CAMPUS}/mod/resource/view.php?id=2", [pdf_mod(2)])
        self.assertEqual(r[1], "campus_archivo")
        self.assertNotIn("forcedownload", r[0])

    def test_ciclo_interno_termina(self):
        r = self.resolver(f"{CAMPUS}/mod/url/view.php?id=5",
                          [url_mod(5, f"{CAMPUS}/mod/url/view.php?id=1")])
        self.assertEqual(r[1], "campus")

    def test_redireccion_externa(self):
        resp = mock.MagicMock(is_redirect=True, headers={"Location": "https://youtu.be/c"})
        resp.__enter__.return_value = resp
        with mock.patch("requests.get", return_value=resp):
            self.assertEqual(self.resolver("https://bit.ly/x"), ("https://youtu.be/c", "youtube"))


class Drive(Base):
    def setUp(self):
        super().setUp()
        self.campus.modulos = [url_mod(1, ENLACE_CARPETA, "Clase 1"), pdf_mod(2)]

    def cola(self):
        return sorted((n["clase"], n["modulo_id"], n["archivo_id"] or "")
                      for n in cola.en_estado(self.db))

    def test_primera_lectura_en_silencio_y_con_subcarpetas(self):
        self.correr()
        self.assertEqual(self.novedades(), [])
        rutas = [r[0] for r in self.db.execute("SELECT ruta FROM archivos_drive ORDER BY ruta")]
        self.assertEqual(rutas, ["Extra/apunte.pdf", "clase.mp4"])

    def test_archivo_nuevo_y_modificado(self):
        self.correr()
        self.drive.contenido["AAA"][0] = archivo("v1", md5="2")
        self.drive.contenido["SUB"].append(archivo("v2", "clase 2.mp4"))
        self.correr()
        self.assertEqual(self.cola(), [("modificado", 1, "v1"), ("nuevo", 1, "v2")])
        self.assertIn("en la carpeta «Clase 1»", self.enviados[0])
        self.assertIn("video · 2 KB", self.enviados[0])
        self.correr()
        self.assertEqual(self.enviados, [])
        self.drive.contenido["AAA"][0] = archivo("v1", md5="3")
        self.correr()  # la versión anterior deja de estar pendiente
        self.assertEqual(sum(c[2] == "v1" for c in self.cola()), 1)

    def test_carpeta_nueva_avisa_su_contenido_aunque_drive_falle_antes(self):
        self.campus.modulos = [pdf_mod(2)]
        self.correr()
        self.campus.modulos.append(url_mod(1, ENLACE_CARPETA, "Clase 1"))
        self.drive.falla = google_drive.ErrorDrive("caído")
        self.assertFalse(self.correr())
        self.drive.falla = None
        self.assertTrue(self.correr())
        self.assertEqual(self.cola(), [("nuevo", 1, "p1"), ("nuevo", 1, "v1")])

    def test_existentes_antes_de_leer_la_carpeta(self):
        self.drive.falla = google_drive.ErrorDrive("sin clave")
        self.correr()
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 2)
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 0)
        self.drive.falla = None
        self.correr()
        self.assertEqual(self.cola(), [("existente", 1, "p1"), ("existente", 1, "v1"),
                                       ("existente", 2, "")])
        self.assertEqual(self.enviados, [])
        self.assertIn("Todavía no hay", (self.tmp / "Estudio" / "novedades.md").read_text())
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 0)

    def test_existentes_despues_de_leer_la_carpeta(self):
        self.correr()
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 3)
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 0)
        self.assertEqual(len(self.cola()), 3)

    def test_carpeta_fija_de_la_configuracion(self):
        self.campus.modulos = [pdf_mod(2)]
        self.config["materias"][0]["carpetas_drive"] = [
            {"titulo": "Grabaciones", "url": ENLACE_CARPETA}]
        self.correr()
        self.assertEqual(self.novedades(), [])
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 3)
        self.drive.contenido["AAA"].append(archivo("v2", "clase 2.mp4"))
        self.correr()
        self.assertIn("en la carpeta «Grabaciones»", self.enviados[0])
        self.assertEqual([c[2] for c in self.cola() if c[0] == "nuevo"], ["v2"])
        self.correr()
        self.assertEqual(self.enviados, [])

    def test_descarga_bloqueada_no_queda_pendiente(self):
        self.correr()
        bloqueado = {**archivo("v2", "clase 2.mp4"), "capabilities": {"canDownload": False}}
        self.drive.contenido["AAA"].append(bloqueado)
        self.correr()
        self.assertEqual(self.cola(), [])
        self.assertEqual(len(cola.en_estado(self.db, "requiere_autorizacion")), 1)
        self.assertIn("requiere autorización", self.enviados[0])
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 3)
        self.assertEqual(len(cola.en_estado(self.db, "requiere_autorizacion")), 1)
        bloqueado["capabilities"]["canDownload"] = True  # el dueño lo habilita
        self.correr()
        self.assertEqual(cola.en_estado(self.db, "requiere_autorizacion"), [])
        self.assertIn(("nuevo", 1, "v2"), self.cola())

    def test_no_disponible_es_definitivo_y_lo_nuevo_sigue(self):
        self.correr()
        video = {**archivo("v2", "clase 2.mp4"), "capabilities": {"canDownload": False}}
        self.drive.contenido["AAA"].append(video)
        self.correr()
        ids = [n["id"] for n in cola.en_estado(self.db, "requiere_autorizacion")]
        with self.db:
            self.assertEqual(cola.marcar_no_disponible(self.db, ids), 1)
        video.update(name="clase 2 corregida.mp4", md5Checksum="2")   # lo vuelven a tocar
        self.correr()
        self.assertEqual(self.enviados, [])
        video["capabilities"] = {"canDownload": True}
        self.correr()
        vigilante.encolar_existentes(self.db, self.config)
        self.assertEqual([c for c in self.cola() if c[2] == "v2"], [])
        self.assertEqual(cola.en_estado(self.db, "requiere_autorizacion"), [])
        self.assertEqual(len(cola.en_estado(self.db, "no_disponible")), 1)
        self.assertNotIn("Requiere autorización: Python", resumen.texto(self.db, datetime.now()))
        self.drive.contenido["AAA"].append(archivo("v3", "clase 3.mp4"))   # video nuevo
        self.correr()
        self.assertIn(("nuevo", 1, "v3"), self.cola())
        self.assertIn("clase 3.mp4", self.enviados[0])
        self.assertNotIn("clase 2", self.enviados[0])

    def test_enlaces_de_carpeta(self):
        f = google_drive.carpeta_del_enlace
        self.assertEqual(f(ENLACE_CARPETA), ("AAA", None))
        self.assertEqual(f("https://drive.google.com/drive/u/0/folders/a_B-1?resourcekey=k"),
                         ("a_B-1", "k"))
        self.assertIsNone(f("https://drive.google.com/file/d/AAA/view"))
        self.assertIsNone(f("https://docs.google.com/presentation/d/AAA/edit"))
        self.assertIsNone(f("https://otro.test/drive/folders/AAA"))

    def test_error_de_drive_no_muestra_la_clave(self):
        d = google_drive.Drive("SECRETA", pausa=0)
        resp = mock.Mock(status_code=400, json=lambda: {"error": {"message": "mala SECRETA"}})
        with mock.patch.object(d.sesion, "get", return_value=resp) as get:
            with self.assertRaises(google_drive.ErrorDrive) as e:
                d.listar_carpeta("AAA")
        self.assertNotIn("SECRETA", str(e.exception))
        self.assertNotIn("SECRETA", str(get.call_args.args) + str(get.call_args.kwargs["params"]))


class Carpetas(Base):
    def test_estructura_y_no_pisa_existentes(self):
        raiz = Path(self.config["raiz_material"])
        ruta = raiz / "ICARO" / carpetas.nombre_seguro("A/B: ../C")
        self.assertTrue(carpetas.asegurar_carpeta(ruta, raiz, "A", "ICARO", "A"))
        self.assertEqual(sorted(p.name for p in ruta.iterdir()),
                         ["1_catedra", "2_procesamiento", "3_apuntes", "4_libro", "LEEME.md", "_archivo",
                          "materia.md"])
        (ruta / "materia.md").write_text("mío")
        self.assertFalse(carpetas.asegurar_carpeta(ruta, raiz, "A", "ICARO", "A"))
        self.assertEqual((ruta / "materia.md").read_text(), "mío")

    def test_fuera_de_la_raiz(self):
        raiz = Path(self.config["raiz_material"])
        for ruta in (raiz, raiz / ".." / "otra"):
            with self.assertRaises(ValueError):
                carpetas.asegurar_carpeta(ruta, raiz, "x", "ICARO", "x")

    def test_ugr_usa_cuatrimestre_actual(self):
        config = {"campus": {"ugr": {}}, "cuatrimestre_actual_ugr": "/m/2/Primer Cuatrimestre"}
        ruta = carpetas.carpeta_de({"nombre": "SQL", "campus": "ugr"}, config)
        self.assertEqual(ruta, Path("/m/2/Primer Cuatrimestre/SQL"))


class Mensajes(unittest.TestCase):
    def test_partir(self):
        texto = "\n".join(["x" * 30] * 10) + "\n" + "y" * 250
        partes = telegram_bot.partir(texto, 100)
        self.assertTrue(all(0 < len(p) <= 100 for p in partes))
        self.assertEqual("".join(partes).replace("\n", ""), texto.replace("\n", ""))

    def test_partir_linea_larga_entre_palabras(self):
        texto = " ".join(["palabra"] * 60)
        partes = telegram_bot.partir(texto, 100)
        self.assertEqual("".join(partes), texto)
        self.assertTrue(all(len(p) <= 100 and p.split()[-1] == "palabra" for p in partes))

    def test_error_de_red_no_muestra_el_token(self):
        import requests
        with mock.patch("requests.post", side_effect=requests.ConnectionError("botSECRETO")):
            with self.assertRaises(telegram_bot.ErrorTelegram) as e:
                telegram_bot.llamar("SECRETO", "getMe")
        self.assertNotIn("SECRETO", str(e.exception))


class Estructura(unittest.TestCase):
    def test_materia_nueva_nace_ordenada_y_avisa_lo_suelto(self):
        raiz = Path(tempfile.mkdtemp())
        ruta = raiz / "SQL"
        carpetas.asegurar_carpeta(ruta, raiz, "SQL", "ICARO", "SQL")
        self.assertEqual(carpetas.fuera_de_lugar(ruta), [])
        leeme = (ruta / "LEEME.md").read_text()
        for carpeta in ("1_catedra", "2_procesamiento", "3_apuntes", "4_libro", "_archivo"):
            self.assertIn(f"## `{carpeta}/`", leeme)
        self.assertFalse(carpetas.escribir_leeme(ruta))
        (ruta / "build").mkdir()
        (ruta / ".venv").mkdir()
        (ruta / "notas.log").write_text("x")
        (ruta / "SQL_Libro.pdf").write_text("x")
        self.assertEqual(carpetas.fuera_de_lugar(ruta), [".venv/", "build/", "notas.log"])


if __name__ == "__main__":
    unittest.main()
