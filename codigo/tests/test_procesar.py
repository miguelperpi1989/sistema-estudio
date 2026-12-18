"""Pruebas del procesamiento local, sin modelos (usa ffmpeg con un video de prueba).

../.venv/bin/python -m unittest -v tests.test_procesar
"""

import subprocess
import tempfile
import unittest
from pathlib import Path

from pipeline import texto, video


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clase = Path(tmp.name)

    def transcripcion(self, minutos=12):
        segmentos = [{"start": s, "end": s + 9,
                      "text": f"Esta es la frase número {s} de la clase de prueba."}
                     for s in range(0, minutos * 60, 10)]
        txt, _ = video.formatear_transcripcion(segmentos)
        (self.clase / "transcripcion.txt").write_text(txt)
        return txt


class Video(Base):
    def test_audio_y_capturas_en_cada_cambio(self):
        origen = self.clase / "video.mp4"
        # Dos imágenes fijas distintas de 20 s cada una, con tono de audio.
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y",
             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=5:duration=0.2",
             "-f", "lavfi", "-i", "smptebars=size=320x240:rate=5:duration=20",
             "-f", "lavfi", "-i", "sine=duration=40",
             "-filter_complex",
             "[0:v]loop=loop=-1:size=1,trim=duration=20,setpts=N/5/TB[a];"
             "[a][1:v]concat=n=2:v=1[v]",
             "-map", "[v]", "-map", "2:a", str(origen)], check=True)
        self.assertAlmostEqual(video.duracion(origen), 40, delta=1)
        self.assertTrue(video.listo(video.extraer_audio(self.clase, origen)))
        video.capturar(self.clase, origen)
        nombres = sorted(p.name for p in (self.clase / "capturas").iterdir())
        self.assertEqual(nombres, ["00-00-15.jpg", "00-00-35.jpg"])
        self.assertEqual(sorted(p.name for p in self.clase.iterdir()),
                         ["audio.wav", "capturas", "capturas.done", "video.mp4"])

    def test_quita_relleno_de_silencios(self):
        frases = ["Gracias.", "Sí.", "Sí.", *["Gracias."] * 4, "Seguimos."]
        txt, _ = video.formatear_transcripcion(
            [{"start": i, "end": i + 1, "text": f} for i, f in enumerate(frases)])
        self.assertEqual([l.split("] ")[1] for l in txt.splitlines()],
                         ["Gracias.", "Sí.", "Sí.", "Seguimos."])

    def test_formato(self):
        txt, srt = video.formatear_transcripcion(
            [{"start": 3661.5, "end": 3663, "text": " Hola "},
             {"start": 3664, "end": 3665, "text": "  "}])
        self.assertEqual(txt, "[01:01:01] Hola\n")
        self.assertIn("01:01:01,500 --> 01:01:03,000", srt)


class Texto(Base):
    def eco(self, modelo, prompt, imagen=None):
        return prompt.split("Fragmento:\n")[1].split("\n\nDevolvé")[0]

    def test_limpieza_por_bloques_y_retoma(self):
        original = self.transcripcion()
        llamadas = []

        def falla_en_el_segundo(*a):
            llamadas.append(a)
            if len(llamadas) == 2:
                raise video.ErrorProceso("se cortó")
            return self.eco(*a)

        with self.assertRaises(video.ErrorProceso):
            texto.limpiar(self.clase, "X", falla_en_el_segundo)
        self.assertFalse((self.clase / "transcripcion_limpia.md").exists())
        llamadas.clear()
        texto.limpiar(self.clase, "X", lambda *a: llamadas.append(a) or self.eco(*a))
        self.assertEqual(len(llamadas), 2)  # el primer bloque ya estaba
        limpia = (self.clase / "transcripcion_limpia.md").read_text()
        self.assertEqual(texto._palabras(limpia), texto._palabras(original))
        self.assertFalse((self.clase / ".bloques").exists())

    def test_si_el_modelo_resume_queda_el_original(self):
        original = self.transcripcion(4)
        texto.limpiar(self.clase, "X", lambda *a: "Resumen corto.")
        limpia = (self.clase / "transcripcion_limpia.md").read_text()
        self.assertEqual(texto._palabras(limpia), texto._palabras(original))

    def test_secciones_desde_titulos_y_desde_el_modelo(self):
        (self.clase / "capturas").mkdir()
        for n in ("00-00-05", "00-05-00", "00-30-00"):
            (self.clase / "capturas" / f"{n}.jpg").write_bytes(b"x")
        limpia = ("## Uno\n[00:00:10] a\n\n[00:04:00] ## Dos\n\n## [00:08:00] Tres\n"
                  "[00:09:00] fin")
        (self.clase / "transcripcion_limpia.md").write_text(limpia)
        texto.secciones(self.clase, "X", lambda *a: self.fail("no hacía falta"))
        r = (self.clase / "secciones.md").read_text()
        self.assertIn("## [00:00:10] – [00:04:00] | Uno\nCapturas: 00-00-05.jpg", r)
        self.assertIn("| Tres\nCapturas: 00-30-00.jpg", r)
        (self.clase / "secciones.md").unlink()
        (self.clase / "transcripcion_limpia.md").write_text("[00:00:00] a\n[00:09:00] b")
        texto.secciones(self.clase, "X",
                        lambda *a: "00:00:00|Inicio\n00:05:00|00:09:00|Cierre\n09:00:00|No")
        r = (self.clase / "secciones.md").read_text()
        self.assertIn("| Cierre", r)
        self.assertNotIn("| No", r)

    def test_capturas_utiles_retoma(self):
        from PIL import Image

        (self.clase / "capturas").mkdir()
        for i, nombre in enumerate(("00-00-05", "00-01-00", "00-02-00")):
            img = Image.linear_gradient("L").rotate(90 * i)
            img.save(self.clase / "capturas" / f"{nombre}.jpg")
        respuestas = iter(["CLASIFICACION: UTIL\nDESCRIPCION: tabla | con barra",
                           "CLASIFICACION: DESCARTABLE\nDESCRIPCION: caras"])

        def dos_y_corta(*a):
            try:
                return next(respuestas)
            except StopIteration:
                raise video.ErrorProceso("corte") from None

        with self.assertRaises(video.ErrorProceso):
            texto.clasificar_capturas(self.clase, "X", dos_y_corta)
        pedidos = []
        texto.clasificar_capturas(
            self.clase, "X",
            lambda *a: pedidos.append(a) or "CLASIFICACION: UTIL\nDESCRIPCION: gráfico")
        self.assertEqual(len(pedidos), 1)
        lineas = (self.clase / "capturas_utiles.txt").read_text().splitlines()
        self.assertEqual([l.split(" | ")[1] for l in lineas], ["UTIL", "DESCARTABLE", "UTIL"])


if __name__ == "__main__":
    unittest.main()
