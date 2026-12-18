"""Pruebas del ciclo automático.  ../.venv/bin/python -m unittest -v tests.test_ciclo"""

import hashlib
import unittest

import aprobaciones
import carpetas
import ciclo
import cola
import salud
import vigilante
from pipeline import descarga
from tests import test_aprobaciones, test_descarga
from tests import test_vigilante as base


class Ciclo(base.Base):
    def setUp(self):
        super().setUp()
        self.campus.modulos = [base.url_mod(1, base.ENLACE_CARPETA, "Clase 1")]
        self.drive = test_descarga.DriveConContenido()
        self.drive.contenido = {"AAA": []}
        self.correr()
        self.bot = test_aprobaciones.BotFalso()
        self.materia = self.tmp / "material" / "ICARO" / "Python"
        self.pasos, self.fallan = [], set()

    def paso(self, paso, *argumentos):
        """Reemplaza a los procesos: hace lo mismo con dobles, y como el escuchador,
        intenta preguntar a mitad de camino."""
        self.pasos.append(paso)
        if paso in self.fallan:
            return 1
        if paso == "vigilar":
            self.correr()
        elif paso == "descargar":
            descarga.descargar_pendientes(
                self.db, self.config, self.drive, "Python", pausa=0)
        elif paso == "procesar":
            with self.db:
                for n in cola.en_estado(self.db, "descargado"):
                    if aprobaciones.es_video(n):
                        cola.marcar_procesado(self.db, n["id"])
        aprobaciones.pedir(self.db, self.bot)
        return 0

    def pasada(self):
        self.pasos.clear()
        self.enviados.clear()
        return ciclo.ciclo(self.db, self.config, correr=self.paso, enviar=self.enviados.append,
                           pedir=lambda db: aprobaciones.pedir(db, self.bot))

    def nuevos_archivos(self):
        self.drive.contenido["AAA"] += [
            base.archivo("v1", md5=hashlib.md5(self.drive.datos["v1"]).hexdigest(),
                         tamano=str(len(self.drive.datos["v1"]))),
            base.archivo("p1", "apunte.pdf", mime="application/pdf")]

    def test_sin_novedades_solo_vigila(self):
        self.assertTrue(self.pasada())
        self.assertEqual(self.pasos, ["vigilar"])
        self.assertEqual(self.bot.enviados(), [])

    def test_de_la_deteccion_a_un_unico_pedido(self):
        self.nuevos_archivos()
        self.assertTrue(self.pasada())
        self.assertEqual(self.pasos, ["vigilar", "descargar", "procesar"])
        self.assertEqual(len(self.bot.enviados()), 1)
        self.assertIn("1 video procesado y 1 documento", self.bot.enviados()[0]["text"])
        self.pasada()
        self.assertEqual(self.pasos, ["vigilar"])
        self.assertEqual(len(self.bot.enviados()), 1)

    def test_si_falla_tres_veces_avisa_una_vez_y_retoma(self):
        self.nuevos_archivos()
        self.fallan = {"procesar"}
        avisos = lambda: [x for x in self.enviados if "Falló 3 veces" in x]
        enviados = []
        for _ in range(4):
            self.assertFalse(self.pasada())
            enviados.append(len([x for x in self.enviados if "Falló" in x]))
        self.assertEqual(enviados, [0, 0, 1, 0])
        self.assertEqual(self.bot.enviados(), [])  # todavía falta el video
        self.fallan = set()
        self.assertTrue(self.pasada())
        self.assertEqual(len(self.bot.enviados()), 1)
        self.assertEqual(salud.activos(self.db), [])

    def test_avisa_una_vez_lo_que_quede_fuera_de_la_estructura(self):
        self.pasada()
        ruta = carpetas.carpeta_de(self.config["materias"][0], self.config)
        self.assertTrue((ruta / "LEEME.md").is_file())
        (ruta / "build").mkdir()
        self.pasada()
        self.assertEqual(sum("fuera de la estructura" in e for e in self.enviados), 1)
        self.pasada()
        self.assertFalse(any("fuera de la estructura" in e for e in self.enviados))
        self.assertTrue((ruta / "build").is_dir())

    def test_solo_redacta_la_corrida_de_la_noche(self):
        self.pasada()
        self.assertNotIn("redactar", self.pasos)
        self.pasos.clear()
        ciclo.ciclo(self.db, self.config, redactar=True, correr=self.paso,
                    enviar=self.enviados.append, pedir=lambda db: None)
        self.assertEqual(self.pasos, ["vigilar", "redactar"])

    def test_lo_que_no_es_material_no_entra_en_la_cola(self):
        self.campus.modulos.append({"id": 9, "name": "Tarea", "modname": "assign"})
        self.pasada()
        self.assertEqual(self.pasos, ["vigilar"])
        self.assertEqual(self.novedades(), [("nuevo", 9)])
        self.assertEqual(cola.en_estado(self.db), [])

    def test_enlace_que_no_se_sabe_bajar_no_frena_el_pedido(self):
        self.nuevos_archivos()
        self.campus.modulos.append(base.url_mod(5, "https://youtu.be/x", "Video externo"))
        self.pasada()
        self.assertEqual(len(self.bot.enviados()), 1)
        self.assertEqual([n["modulo_id"] for n in cola.en_estado(self.db)], [5])


if __name__ == "__main__":
    unittest.main()
