"""Pruebas de descarga sin red.  ../.venv/bin/python -m unittest -v tests.test_descarga"""

import hashlib
import unittest
from pathlib import Path
from unittest import mock

import cola
import vigilante
from adaptadores import google_drive
from pipeline import descarga
from tests import test_vigilante as base

PPT = "application/vnd.google-apps.presentation"


class DriveConContenido(base.DriveFalso):
    def __init__(self):
        super().__init__()
        self.datos = {"v1": b"video" * 100, "p1": b"%PDF apunte"}
        self.permitido = True
        self.cortes = 0
        self.pedidos = []

    def metadatos(self, archivo_id, claves=None):
        nombre, mime = {"v1": ("Clase 01 - X", "video/mp4"),
                        "p1": ("apunte.pdf", "application/pdf"),
                        "g1": ("Presentación", PPT)}[archivo_id]
        meta = {"id": archivo_id, "name": nombre, "mimeType": mime,
                "capabilities": {"canDownload": self.permitido}}
        if archivo_id in self.datos:
            d = self.datos[archivo_id]
            meta |= {"size": str(len(d)), "md5Checksum": hashlib.md5(d).hexdigest(),
                     "videoMediaMetadata": {"durationMillis": "3723000"}}
        return meta

    def descargar(self, archivo_id, parcial, claves=None, avance=None):
        desde = parcial.stat().st_size if parcial.exists() else 0
        self.pedidos.append((archivo_id, desde))
        resto = self.datos[archivo_id][desde:]
        with open(parcial, "ab") as f:
            if self.cortes:
                self.cortes -= 1
                f.write(resto[:7])
                raise google_drive.ErrorDrive("corte")
            f.write(resto)

    def exportar(self, meta, mime, parcial, claves=None):
        parcial.write_bytes(b"%PDF exportado")


class Descarga(base.Base):
    def setUp(self):
        super().setUp()
        self.campus.modulos = [
            base.url_mod(1, base.ENLACE_CARPETA, "Clase 1"),
            base.url_mod(3, "https://docs.google.com/presentation/d/g1/edit", "Diapos")]
        self.drive = DriveConContenido()
        self.correr()
        vigilante.encolar_existentes(self.db, self.config)
        self.materia = self.tmp / "material" / "ICARO" / "Python"

    def bajar(self, **k):
        return descarga.descargar_pendientes(
            self.db, self.config, self.drive, "Python", pausa=0, **k)

    def estados(self):
        return dict(self.db.execute(
            "SELECT estado, count(*) FROM novedades WHERE estado!='expandido' GROUP BY 1"))

    def test_sin_videos_y_despues_el_video(self):
        self.assertTrue(self.bajar(sin_videos=True))
        self.assertEqual(self.estados(), {"descargado": 2, "detectado": 1})
        self.assertEqual((self.materia / "1_catedra/pdfs" / "Extra" / "apunte.pdf").read_bytes(), b"%PDF apunte")
        self.assertTrue((self.materia / "1_catedra/pdfs" / "Presentación.pdf").exists())
        self.assertTrue(self.bajar())
        self.assertEqual((self.materia / "2_procesamiento" / "C01" / "video.mp4").read_bytes(),
                         self.drive.datos["v1"])
        self.assertIn("C01 | Clase 01 | Clase 01 - X | https://drive.google.com/file/d/v1/view",
                      (self.materia / "1_catedra" / "clases.txt").read_text())
        self.assertIn("1:02:03", (self.materia / "2_procesamiento" / "C01" / "info.txt").read_text())
        self.assertEqual(list(self.materia.rglob("*.part")), [])

    def test_continua_una_descarga_cortada(self):
        self.drive.cortes = 1
        self.assertTrue(self.bajar())
        # El primer pedido se cortó a los 7 bytes: el segundo sigue desde ahí.
        primero = self.drive.pedidos[0][0]
        self.assertEqual(self.drive.pedidos[:2], [(primero, 0), (primero, 7)])
        self.assertEqual(self.estados(), {"descargado": 3})

    def test_archivo_corrupto_queda_pendiente_con_error(self):
        correcto = self.drive.metadatos("p1")
        with mock.patch.dict(self.drive.datos):
            original = self.drive.metadatos
            self.drive.metadatos = lambda i, c=None: correcto if i == "p1" else original(i)
            self.drive.datos["p1"] = b"%PDF otro"
            self.assertFalse(self.bajar())
        self.assertEqual(self.estados(), {"descargado": 2, "detectado": 1})
        self.assertFalse((self.materia / "1_catedra/pdfs" / "Extra" / "apunte.pdf").exists())

    def test_bloqueado_no_se_baja(self):
        self.drive.permitido = False
        self.assertTrue(self.bajar())
        self.assertEqual(self.estados(), {"requiere_autorizacion": 3})
        self.assertEqual(self.drive.pedidos, [])

    def test_no_pisa_archivos_y_no_repite(self):
        propio = self.materia / "1_catedra/pdfs" / "Extra" / "apunte.pdf"
        propio.parent.mkdir(parents=True)
        propio.write_text("mío")
        self.bajar()
        self.assertEqual(propio.read_text(), "mío")
        self.assertTrue(propio.with_name("apunte (2).pdf").exists())
        self.drive.pedidos.clear()
        self.bajar()
        self.assertEqual(self.drive.pedidos, [])

    def test_nombres_peligrosos(self):
        for malo in ("../../x", "..", ".oculto", "a/b", "ñ" * 300 + ".pdf"):
            limpio = descarga.nombre_archivo(malo)
            self.assertNotIn("/", limpio)
            self.assertFalse(limpio.startswith("."))
            self.assertLessEqual(len(limpio.encode()), 180)

    def test_redireccion_no_reenvia_la_clave(self):
        d = google_drive.Drive("SECRETA", pausa=0)
        ida = mock.MagicMock(is_redirect=True, headers={"Location": "https://otro.test/a"})
        fin = mock.MagicMock(is_redirect=False, status_code=200)
        fin.iter_content.return_value = [b"x"]
        with mock.patch.object(d.sesion, "get", side_effect=[ida, fin]) as get:
            d.descargar("v1", self.tmp / "p.part")
        self.assertNotIn("SECRETA", str(get.call_args_list[1]))


if __name__ == "__main__":
    unittest.main()
