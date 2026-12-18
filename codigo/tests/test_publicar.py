"""Pruebas de la entrega de libros.  ../.venv/bin/python -m unittest -v tests.test_publicar"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import publicar


class Libro(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raiz = Path(tmp.name).resolve()
        self.materia, self.drive = raiz / "Mi Materia", raiz / "Estudio"
        (self.materia / "4_libro" / "fig").mkdir(parents=True)
        (self.materia / "4_libro" / "fig" / "a.png").write_bytes(b"img")
        (self.materia / "X_Libro.pdf").write_bytes(b"%PDF 1")
        self.md = self.materia / "X_Libro.md"
        self.md.write_text("![Figura [1]. $x$](4_libro/fig/a.png)")

    def test_copia_pdf_md_y_figuras_y_actualiza(self):
        publicar.publicar_libro(self.materia, self.drive)
        destino = self.drive / "Mi Materia"
        self.assertEqual(sorted(str(p.relative_to(destino)) for p in destino.rglob("*")
                                if p.is_file()),
                         ["4_libro/fig/a.png", "X_Libro.md", "X_Libro.pdf"])
        (self.materia / "X_Libro.pdf").write_bytes(b"%PDF 2")
        publicar.publicar_libro(self.materia, self.drive)
        self.assertEqual((destino / "X_Libro.pdf").read_bytes(), b"%PDF 2")

    def test_figura_faltante_o_externa_no_publica_nada(self):
        (self.materia.parent / "secreto.png").write_bytes(b"x")
        for ruta in ("4_libro/fig/no.png", "../secreto.png"):
            self.md.write_text(f"![f]({ruta})")
            with self.assertRaises(OSError):
                publicar.publicar_libro(self.materia, self.drive)
        self.assertFalse(self.drive.exists())

    def test_el_aviso_dice_si_la_subida_se_confirmo(self):
        for estado, texto in ((True, "subida confirmada"), (False, "todavía no terminaron"),
                              (None, "no se pudo comprobar")):
            with mock.patch.object(publicar, "estado_de_subida", return_value=estado), \
                    mock.patch.object(publicar.time, "monotonic", side_effect=[0, 999]):
                subida, faltan = publicar.esperar_subida(
                    [self.md], consultar=publicar.estado_de_subida)
            entrega = publicar.Entrega(self.drive, [self.md], subida, faltan)
            self.assertIn(texto, entrega.resumen())

    def test_lee_la_salida_de_fileproviderctl(self):
        tamano = self.md.stat().st_size

        def salida(subido, largo, codigo=0):
            texto = (f"    documentSize = {largo};\n    isUploaded = {subido};\n"
                     "    isUploading = 0;\n")
            return mock.Mock(returncode=codigo, stdout=texto)

        for respuesta, esperado in (
                (salida(1, tamano), True), (salida(0, tamano), False),
                (salida(1, tamano + 1), False),     # informa la versión anterior
                (salida(1, tamano, 1), None), (mock.Mock(returncode=0, stdout="?"), None)):
            with mock.patch.object(publicar.subprocess, "run", return_value=respuesta):
                self.assertIs(publicar.estado_de_subida(self.md), esperado)

    def test_destino_con_asterisco_exige_una_sola_cuenta(self):
        raiz = self.materia.parent
        config = {"destino": f"{raiz}/Cuenta-*/Estudio"}
        with self.assertRaises(OSError):
            publicar.carpeta_destino(config)
        (raiz / "Cuenta-a").mkdir()
        self.assertEqual(publicar.carpeta_destino(config), raiz / "Cuenta-a" / "Estudio")
        (raiz / "Cuenta-b").mkdir()
        with self.assertRaises(OSError):
            publicar.carpeta_destino(config)


if __name__ == "__main__":
    unittest.main()
