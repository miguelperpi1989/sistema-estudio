"""Pruebas de las aprobaciones, sin Telegram real.

../.venv/bin/python -m unittest -v tests.test_aprobaciones
"""

import json
import tempfile
import unittest
from pathlib import Path

import aprobaciones
import cola
import telegram_bot

MIO = 111


class BotFalso:
    chat_id = str(MIO)

    def __init__(self):
        self.llamadas, self.updates, self.falla = [], [], None

    def llamar(self, metodo, **datos):
        if self.falla == metodo:
            raise telegram_bot.ErrorTelegram("sin red")
        self.llamadas.append((metodo, datos))
        if metodo == "getUpdates":
            nuevos = [u for u in self.updates if u["update_id"] >= int(datos["offset"])]
            return nuevos
        return {"message_id": len(self.llamadas)}

    def enviados(self):
        return [d for m, d in self.llamadas if m == "sendMessage"]


class Aprobaciones(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = cola.abrir(self.tmp / "estado.sqlite")
        self.addCleanup(self.db.close)
        self.bot = BotFalso()

    def item(self, estado="procesado_local", clase="nuevo", categoria="video",
             titulo="Clase 03", materia="Data Analytics", curso=304, error=None):
        with self.db:
            return self.db.execute(
                "INSERT INTO novedades (campus, curso_id, materia, clase, titulo, categoria,"
                " detectado_en, estado, error) VALUES ('icaro',?,?,?,?,?,?,?,?)",
                (curso, materia, clase, titulo, categoria, cola.ahora(), estado, error)
            ).lastrowid

    def estado(self, i):
        return self.db.execute("SELECT estado FROM novedades WHERE id=?", (i,)).fetchone()[0]

    def pulsar(self, decision, quien=MIO, chat=MIO, n=0, update_id=1):
        teclado = json.loads(self.bot.enviados()[n]["reply_markup"])["inline_keyboard"][0]
        dato = next(b["callback_data"] for b in teclado if b["callback_data"].endswith(decision))
        self.assertLessEqual(len(dato.encode()), 64)  # límite de Telegram
        return {"update_id": update_id, "callback_query": {
            "id": "c", "data": dato, "from": {"id": quien},
            "message": {"message_id": 1, "chat": {"id": chat}, "text": "pedido"}}}

    def test_mensaje_con_tres_botones_una_sola_vez(self):
        i = self.item()
        d = self.item(estado="descargado", categoria="PDF", titulo="apunte.pdf")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 0)
        m = self.bot.enviados()[0]
        self.assertEqual(m["chat_id"], str(MIO))
        self.assertIn("1 video procesado y 1 documento", m["text"])
        self.assertEqual([b["text"] for b in json.loads(m["reply_markup"])["inline_keyboard"][0]],
                         ["Sí", "No", "Más tarde"])
        self.assertEqual({self.estado(i), self.estado(d)}, {"pendiente_aprobacion"})

    def test_lo_viejo_y_lo_ya_redactado_no_se_pregunta(self):
        self.item(estado="descargado", clase="existente", categoria="PDF")
        self.item(estado="redactado")
        self.item(estado="detectado")
        self.item(estado="requiere_autorizacion")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 0)

    def test_espera_a_que_se_procese_el_video(self):
        v = self.item(estado="descargado")
        self.item(estado="descargado", categoria="PDF")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 0)
        with self.db:
            cola.marcar_procesado(self.db, v)
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)

    def test_video_con_error_no_frena_los_documentos(self):
        self.item(estado="descargado", error="falló")
        self.item(estado="descargado", categoria="PDF")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)
        self.assertNotIn("video", self.bot.enviados()[0]["text"])

    def documento(self, titulo, ruta):
        i = self.item(estado="descargado", categoria=None, titulo=titulo)
        with self.db:
            self.db.execute("UPDATE novedades SET ruta_local=? WHERE id=?", (ruta, i))
        return i

    def test_lecturas_se_excluyen_y_se_avisan_aparte(self):
        clase = self.documento("Clase 4 - Estadística", "/m/Clase 4 - Estadística.pdf")
        libro = self.documento("Estadística", "/m/Triola.pdf")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)
        pedido, aviso = [m["text"] for m in self.bot.enviados()]
        self.assertNotIn("Triola", pedido)
        self.assertIn(f"[{libro}] Estadística", aviso)
        self.assertNotIn("Clase 4", aviso)
        aprobaciones.atender(self.db, self.bot, self.pulsar("si"), 6)
        self.assertEqual((self.estado(clase), self.estado(libro)), ("aprobado", "excluido"))
        aprobaciones.pedir(self.db, self.bot)
        self.assertEqual(len(self.bot.enviados()), 2)          # el aviso sale una vez

    def test_una_lectura_incluida_se_pregunta_y_no_se_vuelve_a_excluir(self):
        libro = self.documento("Estadística", "/m/Triola.pdf")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 0)
        self.assertEqual(len(self.bot.enviados()), 1)          # solo el aviso
        self.assertEqual(aprobaciones.incluir(self.db, libro), "Estadística")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)
        self.assertEqual(self.estado(libro), "pendiente_aprobacion")
        self.assertIsNone(aprobaciones.incluir(self.db, libro))

    def test_que_se_considera_lectura(self):
        for titulo, archivo, esperado in (
                ("Elements of Statistical Learning", "Elements.pdf", True),
                ("Material Complementario_ Intro a Excel", "Intro.pptx", True),
                ("Clase 3 - Bibliografía", "x.pdf", True),
                ("Presentación Clase 1 - Big Data", "Clase 1 - Big Data.pdf", False),
                ("📚 Clase #3 – Power Query", "Clase 03 - POWER BI.pptx", False),
                ("Diseño de KPIs", "Clase 3 - KPIs.pdf", False),
                ("Ventas", "ventas.csv", False),
                ("Tema nuevo", "diapos.pptx", False)):
            self.assertEqual(aprobaciones.extraer.es_lectura(titulo, archivo), esperado,
                             titulo)

    def test_si_y_no(self):
        a = self.item()
        b = self.item(materia="Power BI", curso=258)
        aprobaciones.pedir(self.db, self.bot)
        self.assertEqual(aprobaciones.atender(self.db, self.bot, self.pulsar("si"), 6), "aprobado")
        aprobaciones.atender(self.db, self.bot, self.pulsar("no", n=1), 6)
        self.assertEqual((self.estado(a), self.estado(b)), ("aprobado", "rechazado"))
        # Una segunda pulsación no cambia la decisión.
        self.assertIsNone(aprobaciones.atender(self.db, self.bot, self.pulsar("no"), 6))
        self.assertEqual(self.estado(a), "aprobado")

    def test_mas_tarde_vuelve_a_preguntar(self):
        i = self.item()
        aprobaciones.pedir(self.db, self.bot)
        aprobaciones.atender(self.db, self.bot, self.pulsar("luego"), 6)
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 0)
        with self.db:
            self.db.execute("UPDATE aprobaciones SET recordar_en='2000-01-01T00:00:00'")
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)
        aprobaciones.atender(self.db, self.bot, self.pulsar("si", n=1), 6)
        self.assertEqual(self.estado(i), "aprobado")

    def test_ignora_a_otros(self):
        i = self.item()
        aprobaciones.pedir(self.db, self.bot)
        for quien, chat in ((222, MIO), (MIO, 222), (222, 222)):
            self.assertIsNone(aprobaciones.atender(
                self.db, self.bot, self.pulsar("si", quien, chat), 6))
        self.assertEqual(self.estado(i), "pendiente_aprobacion")
        self.assertEqual([m for m, _ in self.bot.llamadas], ["sendMessage"])

    def test_si_falla_el_envio_se_reintenta(self):
        self.item()
        self.bot.falla = "sendMessage"
        with self.assertRaises(telegram_bot.ErrorTelegram):
            aprobaciones.pedir(self.db, self.bot)
        self.bot.falla = None
        self.assertEqual(aprobaciones.pedir(self.db, self.bot), 1)

    def test_la_decision_queda_aunque_falle_la_confirmacion(self):
        i = self.item()
        aprobaciones.pedir(self.db, self.bot)
        self.bot.falla = "answerCallbackQuery"
        aprobaciones.atender(self.db, self.bot, self.pulsar("si"), 6)
        self.assertEqual(self.estado(i), "aprobado")
        metodo, datos = self.bot.llamadas[-1]
        self.assertEqual(metodo, "editMessageText")
        self.assertIn("Aprobado", datos["text"])

    def test_prueba_con_el_escuchador_no_cambia_nada(self):
        i = self.item()
        aprobaciones.enviar_prueba(self.bot)
        self.assertIsNone(aprobaciones.atender(self.db, self.bot, self.pulsar("si"), 6))
        self.assertEqual(self.estado(i), "procesado_local")
        self.assertIn("no cambió nada", self.bot.llamadas[-1][1]["text"])

    def test_arranque_se_avisa_una_vez_por_arranque(self):
        aprobaciones.avisar_arranque(self.db, self.bot, "A")
        aprobaciones.avisar_arranque(self.db, self.bot, "A")   # reinicio del escuchador
        aprobaciones.avisar_arranque(self.db, self.bot, "")    # no se pudo leer
        self.assertEqual([d["text"] for d in self.bot.enviados()], [aprobaciones.ARRANQUE])
        aprobaciones.avisar_arranque(self.db, self.bot, "B")
        self.assertEqual(len(self.bot.enviados()), 2)

    def test_arranque_sin_red_queda_para_reintentar(self):
        self.bot.falla = "sendMessage"
        with self.assertRaises(telegram_bot.ErrorTelegram):
            aprobaciones.avisar_arranque(self.db, self.bot, "A")
        self.bot.falla = None
        aprobaciones.avisar_arranque(self.db, self.bot, "A")
        self.assertEqual(len(self.bot.enviados()), 1)

    def test_escuchar_no_repite_respuestas(self):
        self.item()
        aprobaciones.pedir(self.db, self.bot)
        self.bot.updates = [self.pulsar("si", update_id=40)]
        self.assertEqual(aprobaciones.escuchar(
            self.db, self.bot, 6, una_respuesta=True), "aprobado")
        self.assertEqual(cola.leer_meta(self.db, "telegram_offset"), "41")


if __name__ == "__main__":
    unittest.main()
