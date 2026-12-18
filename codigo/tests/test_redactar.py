"""Pruebas de la redacción, la salud, el resumen y los archivos del campus.
Claude y el armado del PDF están simulados.

../.venv/bin/python -m unittest -v tests.test_redactar
"""

import hashlib
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

import aprobaciones
import cola
import resumen
import salud
import telegram_bot
import vigilante
from adaptadores import moodle_api
from pipeline import claude_cli, descarga, extraer, libro, redactar
from tests import test_aprobaciones
from tests import test_vigilante as base


class ClaudeFalso:
    """Hace cada paso como se lo piden. `romper[paso]` cambia cómo responde."""

    def __init__(self):
        self.pasos, self.pedidos, self.vistos, self.romper = [], [], {}, {}
        self.unidades = {1: ["1.1"]}                 # temario que va a proponer

    def __call__(self, pedido, carpeta, **k):
        if pedido.startswith("Escribí el apunte"):
            paso = "apunte " + pedido.split("apunte de la clase ")[1].split()[0]
        elif pedido.startswith("Armá el temario"):
            paso = "temario"
        elif pedido.startswith("Redactá la Unidad"):
            paso = "unidad " + pedido.split()[3]
        elif "control de calidad visual" in pedido:
            paso = "revision"
        else:
            paso = "correccion"
        self.pasos.append(paso)
        self.pedidos.append(pedido)
        self.vistos[paso] = sorted(str(p.relative_to(carpeta))
                                   for p in carpeta.rglob("*") if p.is_file())
        if paso in self.romper:
            return self.romper[paso]
        libro_ = carpeta / "4_libro"
        if paso.startswith("apunte"):
            ident = paso.split()[1]
            marca = f"[▶ {ident} 00:10]" if (carpeta / "2_procesamiento" / ident).is_dir() else "[📄 d.1]"
            (carpeta / "3_apuntes" / f"{ident}.md").write_text(
                f"# Clase {ident}\n\n## Tema {marca}\n\n" + "idea " * 200)
            (libro_ / "intruso.md").write_text("no va")
        elif paso == "temario":
            temario, filas = ["# Temario"], ["| Tema | Fuentes |"]
            apunte = sorted(p.stem for p in (carpeta / "3_apuntes").glob("*.md"))
            for n, temas in self.unidades.items():
                temario.append(f"\n## Unidad {n} · U{n}")
                for x in temas:
                    temario.append(f"- {x} Tema {x} — algo")
                    filas.append(f"| {x} | {apunte[min(n, len(apunte)) - 1]} |")
            (libro_ / "temario.md").write_text("\n".join(temario))
            (libro_ / "fuentes.md").write_text("\n".join(filas))
            (libro_ / "libro.json").write_text(json.dumps(
                {"titulo": "Python", "unidades": {str(n): f"U{n}" for n in self.unidades}}))
        elif paso.startswith("unidad"):
            n = int(paso.split()[1])
            d = libro_ / f"U{n}"
            d.mkdir(exist_ok=True)
            for x in self.unidades[n]:
                (d / f"{x}-tema.md").write_text(
                    f"## {x} Tema {x}\n\n::: ejemplo clase\nvez {len(self.pasos)} " + "hola " * 20 + "\n:::")
            (d / "resumen.md").write_text(f"## Glosario de la Unidad {n}")
            (d / "repaso.md").write_text(f"## Repaso de la Unidad {n}")
        return claude_cli.Resultado(True, f"hecho {paso}")


class Redaccion(base.Base):
    def setUp(self):
        super().setUp()
        self.config["materias"][0].update(tipo="programacion")
        self.materia = self.tmp / "material" / "ICARO" / "Python"
        for sub in ("1_catedra/pdfs", "4_libro", "2_procesamiento"):
            (self.materia / sub).mkdir(parents=True)
        (self.materia / "materia.md").write_text("# Python")
        (self.tmp / "skills" / "libro-de-estudio-datos").mkdir(parents=True)
        (self.tmp / "skills" / "libro-de-estudio-datos" / "SKILL.md").write_text("skill")
        parche = mock.patch.object(redactar, "CARPETA_SKILLS", self.tmp / "skills")
        parche.start()
        self.addCleanup(parche.stop)
        self.claude = ClaudeFalso()

    def con_libro(self):
        """Un libro ya publicado, con su temario aprobado en su momento."""
        self.clase("C01")
        self.assertTrue(self.redactar())
        self.assertTrue(aprobaciones.aprobar_temario(self.db, "Python"))
        self.assertTrue(self.redactar())
        self.assertEqual(self.estados(), ["publicado"])
        self.claude.pasos.clear()

    def clase(self, ident, estado="aprobado"):
        d = self.materia / "2_procesamiento" / ident
        (d / "capturas").mkdir(parents=True)
        for n in ("transcripcion_limpia.md", "secciones.md"):
            (d / n).write_text(ident)
        (d / "capturas_utiles.txt").write_text("a.jpg | UTIL | x\nb.jpg | REPETIDA | y\n")
        (d / "capturas" / "a.jpg").write_bytes(b"a")
        (d / "capturas" / "b.jpg").write_bytes(b"b")
        (d / "video.mp4").write_bytes(b"v")
        return self.item(ident, d / "video.mp4", "video", estado)

    def documento(self, nombre, estado="aprobado"):
        ruta = self.materia / "1_catedra/pdfs" / nombre
        ruta.write_bytes(b"%PDF")
        return self.item(nombre, ruta, "PDF", estado)

    def item(self, titulo, ruta, categoria, estado):
        with self.db:
            return self.db.execute(
                "INSERT INTO novedades (campus, curso_id, materia, clase, titulo, categoria,"
                " ruta_local, detectado_en, estado) VALUES "
                "('icaro', 7, 'Python', 'nuevo', ?, ?, ?, ?, ?)",
                (titulo, categoria, str(ruta), cola.ahora(), estado)).lastrowid

    def construir(self, carpeta, nombre):
        (carpeta / f"{nombre}.pdf").write_bytes(b"%PDF")
        (carpeta / f"{nombre}.md").write_text("# libro")

    def redactar(self, construir=None):
        return redactar.redactar(self.db, self.config, claude=self.claude,
                                 construir=construir or self.construir)

    def reanudar(self):
        return redactar.reanudar(self.db, self.config, claude=self.claude,
                                 construir=self.construir)

    def estados(self):
        return [r[0] for r in self.db.execute("SELECT estado FROM novedades ORDER BY id")]

    def avisos(self):
        return [a["texto"] for a in cola.avisos_sin_enviar(self.db)]

    def publicado(self):
        return sorted(p.name for p in (self.tmp / "Estudio").rglob("*") if p.is_file())

    def test_primer_libro_espera_el_temario(self):
        self.clase("C01")
        self.documento("Clase 1 diapos.pdf")
        self.assertTrue(self.redactar())
        self.assertEqual(self.claude.pasos, ["apunte C01", "temario"])
        self.assertIn("1_catedra/pdfs/Clase 1 diapos.pdf", self.claude.pedidos[0])
        self.assertIn("2_procesamiento/C01/capturas/a.jpg", self.claude.vistos["apunte C01"])
        self.assertNotIn("2_procesamiento/C01/capturas/b.jpg", self.claude.vistos["apunte C01"])
        self.assertEqual(self.estados(), ["aprobado", "aprobado"])
        self.assertIn("1.1 Tema 1.1", (self.materia / "4_libro" / "temario.md").read_text())
        self.assertEqual(self.publicado(), [])
        bot = test_aprobaciones.BotFalso()
        self.assertEqual(aprobaciones.pedir(self.db, bot), 1)
        self.assertIn("1.1 Tema 1.1", bot.enviados()[-1]["text"])
        self.assertEqual(aprobaciones.pedir(self.db, bot), 0)      # no se repite
        self.assertTrue(self.redactar())                           # sigue sin respuesta
        self.assertEqual(len(self.claude.pasos), 2)

        boton = lambda d: {"update_id": 1, "callback_query": {
            "id": "q", "from": {"id": test_aprobaciones.MIO},
            "data": json.loads(bot.enviados()[-1]["reply_markup"])["inline_keyboard"][0]
            [0 if d == "si" else 1]["callback_data"],
            "message": {"chat": {"id": test_aprobaciones.MIO}, "message_id": 1, "text": "t"}}}
        aprobaciones.atender(self.db, bot, boton("no"), 6)
        self.assertNotIn("editMessageText", [m for m, _ in bot.llamadas])
        self.assertEqual(aprobaciones.atender(self.db, bot, boton("si"), 6), "aprobado")
        self.assertTrue(self.redactar())
        self.assertEqual(self.claude.pasos[2:], ["unidad 1", "revision"])
        self.assertEqual(self.estados(), ["publicado", "publicado"])
        self.assertEqual(self.publicado(), ["Python_Libro.md", "Python_Libro.pdf"])
        self.assertFalse((self.materia / ".redaccion").exists())
        self.assertFalse((self.materia / "4_libro" / "intruso.md").exists())

    def test_actualizar_sigue_todo_el_proceso_sin_pedir_temario(self):
        self.con_libro()
        self.claude.unidades = {1: ["1.1"], 2: ["2.1"]}
        self.clase("C02")
        self.assertTrue(self.redactar())
        self.assertEqual(self.claude.pasos, ["apunte C02", "temario", "unidad 2", "revision"])
        self.assertEqual(self.estados(), ["publicado", "publicado"])
        self.assertIn("2.1", (self.materia / "4_libro" / "fuentes.md").read_text())
        self.assertTrue((self.materia / "4_libro" / "U2" / "2.1-tema.md").exists())
        self.assertTrue(any("Temas nuevos: 2.1" in a for a in self.avisos()))
        self.assertTrue((self.materia / "3_apuntes" / "C02.md").exists())
        self.assertNotIn("C02.md", self.publicado())

    def test_el_temario_no_puede_quitar_temas_publicados(self):
        self.con_libro()
        self.claude.unidades = {1: ["1.2"]}
        self.clase("C02")
        self.assertFalse(self.redactar())
        self.assertEqual(self.claude.pasos, ["apunte C02", "temario", "temario"])
        self.assertEqual(self.estados()[1], "aprobado")

    def test_maximo_dos_apuntes_por_corrida(self):
        self.con_libro()
        for c in ("C02", "C03", "C04"):
            self.clase(c)
        self.assertTrue(self.redactar())
        self.assertEqual([p for p in self.claude.pasos if p.startswith("apunte")],
                         ["apunte C02", "apunte C03"])
        self.assertEqual(self.estados(), ["publicado", "publicado", "publicado", "aprobado"])

    def test_limite_guarda_el_avance_y_no_repite(self):
        self.con_libro()
        self.claude.unidades = {1: ["1.1"], 2: ["2.1"]}
        self.clase("C02")
        self.claude.romper["unidad 2"] = claude_cli.Resultado(False, "usage limit", "limite")
        self.assertFalse(self.redactar())
        self.assertEqual(self.estados()[1], "aprobado")
        self.assertFalse((self.materia / "4_libro" / "U2").exists())
        self.assertIn("límite de uso", self.avisos()[-1])
        self.claude.romper.clear()
        self.claude.pasos.clear()
        self.assertTrue(self.redactar())
        self.assertEqual(self.claude.pasos, ["unidad 2", "revision"])

    def test_reconstruccion_se_corta_avisa_y_reanuda(self):
        self.con_libro()
        self.claude.unidades = {1: ["1.1"], 2: ["2.1"]}
        self.clase("C02", "publicado")
        redactar.pedir_reconstruccion(self.db, self.config, ["Python"])
        self.claude.romper["apunte C02"] = claude_cli.Resultado(False, "usage limit", "limite")
        for _ in range(5):                 # sin cupo: avisa una vez y no se rinde
            self.assertFalse(self.reanudar())
        self.assertEqual(sum("límite de uso" in a for a in self.avisos()), 1)
        self.assertIn("apuntes 1/2", " ".join(self.avisos()))
        self.claude.romper.clear()
        self.assertTrue(self.reanudar())   # C01 ya tenía apunte
        self.assertEqual(self.claude.pasos.count("apunte C01"), 0)
        self.assertEqual(self.claude.pasos[-1], "temario")
        self.assertTrue(aprobaciones.aprobar_temario(self.db, "Python"))
        self.assertTrue(self.reanudar())
        self.assertEqual(self.claude.pasos[-3:], ["unidad 1", "unidad 2", "revision"])
        self.assertTrue((self.materia / "4_libro" / "U2").exists())
        self.assertTrue(any("reconstruidos y copiados a Drive" in a for a in self.avisos()))
        antes = len(self.claude.pasos)
        self.assertTrue(self.reanudar())
        self.assertEqual(len(self.claude.pasos), antes)

    def test_en_pausa_no_redacta(self):
        self.clase("C01")
        with self.db:
            cola.guardar_meta(self.db, redactar.PAUSA, "1")
        self.assertTrue(self.redactar())
        self.assertEqual(self.claude.pasos, [])

    def sin_cambios(self):
        self.assertEqual(self.estados()[-1], "aprobado")
        self.assertEqual([p.name for p in (self.materia / "4_libro" / "U1").glob("1.*")],
                         ["1.1-tema.md"])

    def test_resultado_invalido_no_toca_el_libro(self):
        self.con_libro()
        antes = (self.materia / "4_libro" / "U1" / "1.1-tema.md").read_text()
        self.clase("C02")
        self.claude.romper["apunte C02"] = claude_cli.Resultado(True, "no hice nada")
        self.assertFalse(self.redactar())
        self.assertEqual(self.claude.pasos, ["apunte C02", "apunte C02"])
        self.sin_cambios()
        self.assertEqual((self.materia / "4_libro" / "U1" / "1.1-tema.md").read_text(), antes)

    def test_lecturas_aprobadas_no_llegan_a_claude_salvo_que_se_incluyan(self):
        self.clase("C01")
        self.documento("Clase 1 - diapositivas.pdf")
        lectura = self.documento("Estadística avanzada.pdf")
        extra = self.documento("Material complementario.pdf")
        self.assertTrue(self.redactar())
        vistos = " ".join(self.claude.vistos["apunte C01"])
        self.assertIn("Clase 1 - diapositivas.pdf", vistos)
        self.assertNotIn("avanzada", vistos)
        self.assertNotIn("complementario", vistos)
        self.assertEqual([self.db.execute("SELECT estado FROM novedades WHERE id=?",
                                          (i,)).fetchone()[0] for i in (lectura, extra)],
                         ["excluido", "excluido"])
        self.assertTrue(any("Estadística avanzada" in a for a in self.avisos()))

        for i in (lectura, extra):
            self.assertTrue(aprobaciones.incluir(self.db, i))
        with self.db:
            cola.cambiar_estado(self.db, [lectura, extra], "aprobado")
        clases, omitidos = redactar.obra.inventario(
            self.db, self.materia, self.config["materias"][0])
        en_clases = [r for f in clases.values() for r in f["propios"] + f["otros"]]
        self.assertEqual(sorted(en_clases), sorted(
            ["Clase 1 - diapositivas.pdf", "Estadística avanzada.pdf",
             "Material complementario.pdf"]))
        preparados = extraer.preparar(self.materia / "1_catedra/pdfs", self.tmp / "copia",
                                      omitidos, set(en_clases))
        self.assertEqual(sorted(preparados), sorted(en_clases))

    def test_consignas_y_guias_no_entran(self):
        self.documento("Ejercitación 3.pdf")
        self.assertTrue(self.redactar())
        self.assertEqual(self.estados(), ["excluido"])
        self.assertEqual(self.claude.pasos, [])

    def test_sesion_vencida_alerta_enseguida(self):
        self.clase("C01")
        self.claude.romper["apunte C01"] = claude_cli.Resultado(False, "Please run /login", "sesion")
        self.assertFalse(self.redactar())
        self.assertTrue(any("Sesión vencida" in a for a in self.avisos()))

    def test_si_falla_drive_publica_despues_sin_usar_claude(self):
        self.con_libro()
        self.claude.unidades = {1: ["1.1"], 2: ["2.1"]}
        self.clase("C02")
        bien, self.config["destino"] = self.config["destino"], str(self.tmp / "no" / "hay" / "E")
        self.assertFalse(self.redactar())
        self.assertEqual(self.estados()[1], "redactado")
        self.config["destino"] = bien
        usados = len(self.claude.pasos)
        self.assertTrue(self.redactar())
        self.assertEqual((self.estados()[1], len(self.claude.pasos)), ("publicado", usados))

    def test_si_no_pasa_el_control_pide_correccion_y_si_sigue_no_publica(self):
        self.con_libro()
        self.claude.unidades = {1: ["1.1"], 2: ["2.1"]}
        self.clase("C02")

        def mal(carpeta, nombre):
            raise libro.ErrorContenido("U2/2.1:3: minuto de video")

        self.assertFalse(self.redactar(mal))
        self.assertEqual(self.claude.pasos.count("correccion"), redactar.CORRECCIONES)
        self.assertIn("U2/2.1:3", self.claude.pedidos[-1])
        self.assertFalse((self.materia / "4_libro" / "U2").exists())

    def test_informe_largo_llega_entero(self):
        self.con_libro()
        informe = "dato " * 1500 + "FIN"
        self.clase("C02")
        self.claude.romper["revision"] = claude_cli.Resultado(True, informe)
        self.claude.unidades = {1: ["1.1"], 2: ["2.1"]}
        self.assertTrue(self.redactar())
        aviso = [a for a in self.avisos() if "libro actualizado" in a][-1]
        self.assertTrue(aviso.endswith(informe))
        self.assertIn(informe[-200:], "".join(telegram_bot.partir(aviso)))

    def test_resumen_solo_domingo_una_vez(self):
        self.con_libro()
        domingo = datetime(2026, 11, 29, 21, 35)
        self.assertEqual(resumen.ultimo_domingo(domingo), datetime(2026, 11, 29, 21))
        self.assertEqual(resumen.ultimo_domingo(datetime(2026, 11, 29, 20)).day, 22)
        with mock.patch.object(resumen, "texto", return_value="Resumen"):
            resumen.anotar_si_toca(self.db, domingo)
            resumen.anotar_si_toca(self.db, datetime(2026, 12, 2, 12))
        self.assertEqual(self.avisos().count("Resumen"), 1)
        self.assertIn("Redactado (elementos): Python 1", resumen.texto(self.db, datetime.now()))


class ResumenAtrasado(unittest.TestCase):
    def test_sale_aunque_la_mac_vuelva_dias_despues(self):
        db = cola.abrir(":memory:")
        resumen.anotar_si_toca(db, datetime(2026, 12, 3, 13))
        claves = [a["clave"] for a in cola.avisos_sin_enviar(db)]
        self.assertEqual(claves, ["resumen:2026-11-29"])


class Claude(unittest.TestCase):
    def test_interpretar(self):
        def r(**d):
            return claude_cli.interpretar(json.dumps({"type": "result", **d}), "", 0)
        self.assertTrue(r(subtype="success", is_error=False, result="ok").ok)
        self.assertEqual(r(subtype="success", is_error=True,
                           result="You've hit your usage limit").motivo, "limite")
        self.assertEqual(claude_cli.interpretar("", "Invalid API key · Please run /login", 1)
                         .motivo, "sesion")
        self.assertEqual(r(subtype="error_max_turns", is_error=True).motivo, "error")

    def test_entorno_sin_claves(self):
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x", "CLAUDECODE": "1"}):
            self.assertEqual({"ANTHROPIC_API_KEY", "CLAUDECODE"} & set(claude_cli.entorno()), set())


class Armado(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        (self.base / "4_libro" / "U1").mkdir(parents=True)

    def test_rechaza_html_activo_y_figuras_ajenas(self):
        tema = self.base / "4_libro" / "U1" / "1.1-a.md"
        for malo in ('<script>x</script>', '<a onclick="x">', '![f](file:///etc/hosts)',
                     '![f](../../secreto.png)', '[x](javascript:alert(1))',
                     '![f][r]\n\n[r]: http://x'):
            tema.write_text(malo)
            with self.assertRaises(libro.ErrorLibro, msg=malo):
                libro.validar(self.base)
        tema.write_text("## 1.1 A\n\n![f](../fig/a.png)\n\n```html\n<script>\n```\n<!--resoluciones-->")
        libro.validar(self.base)

    def control(self, texto, titulo="Datos"):
        (self.base / "4_libro" / "U1" / "1.1-a.md").write_text(texto)
        libro.control_de_calidad(self.base, titulo, "ICARO", {1: "A"})

    def test_control_rechaza_meta_informacion(self):
        for malo in ("Ver [▶ C03 12:30]", "idea [?]", "⚠ ojo", "📄 apunte", "<!-- nota -->",
                     "Está en Clase 3.pdf", "Como en C03 28:06", "En el minuto 5",
                     "min 28:06", "[1:05:14]", "En el video se muestra",
                     "La profesora explica", "El docente aclara", "según la diapositiva",
                     "ver diapositiva 12", "Como vimos en clase", "En la clase anterior",
                     "![f](../fig/no-esta.png)"):
            with self.assertRaises(libro.ErrorContenido, msg=malo) as e:
                self.control(f"## 1.1 A\n\n{malo}")
            self.assertIn("U1/1.1-a.md", str(e.exception))
        with self.assertRaises(libro.ErrorContenido):
            self.control("## 1.1 A", titulo="Notas en la clase 3")

    def test_control_admite_contenido_legitimo(self):
        self.control("## 1.1 A\n\nImágenes, video y audio. Minutos de llamada: 08:30 a 23:59.\n"
                     "Exportar a .pdf o .xlsx. Tabla de profesores. En la clase `Auto` y en la "
                     "clase Persona.\n\n```python\narchivo = 'datos.pdf'\n```\n<!--resoluciones-->")

    def test_cada_ejemplo_declara_su_origen(self):
        for malo in ("::: ejemplo\nx\n:::", "::: ejemplo propio\nx\n:::"):
            with self.assertRaisesRegex(libro.ErrorContenido, "sin origen"):
                self.control(f"## 1.1 A\n\n{malo}")
        self.control("## 1.1 A\n\n::: ejemplo clase\nx\n:::\n\n::: ejemplo ilustrativo\ny\n:::")
        html = libro.render("::: ejemplo ilustrativo\ny\n:::", self.base)
        self.assertIn('class="caja ejemplo ilustrativo"', html)
        libro.exportar_md(self.base, self.base / "l.md", "T", "S", {1: "A"})
        self.assertIn("**Ejemplo ilustrativo**", (self.base / "l.md").read_text())

    def dax(self, texto, script=None):
        (self.base / "4_libro" / "U1" / "1.1-a.md").write_text(f"## 1.1 A\n\n{texto}")
        destino = self.base / "4_libro" / "scripts" / "verificacion" / "U1" / "verificar_1.1.py"
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.unlink(missing_ok=True)
        if script:
            destino.write_text(script)
        libro.control_de_calidad(self.base, "T", "S", {1: "A"})

    def test_dax_se_recalcula(self):
        tema = "```dax\nTotal = SUM(V[Monto])\n```\n\nTotal: 1.500 (33,3 %), VERDADERO."
        self.dax(tema, 'import pandas as pd\nv = pd.Series([500, 1000])\n'
                 'comprobar("1.500", v.sum())\ncomprobar("33,3 %", v[0] / v.sum() * 100)\n'
                 'comprobar("VERDADERO", v.sum() > 1)')
        for script, motivo in ((None, "falta 4_libro/scripts/verificacion/U1/verificar_1.1.py"),
                               ('comprobar("1.500", 1400)', "el cálculo da 1400"),
                               ('comprobar("999", 999)', "no figura"),
                               ("x = 1", "no comprobó")):
            with self.assertRaisesRegex(libro.ErrorContenido, motivo):
                self.dax(tema, script)
        with self.assertRaisesRegex(libro.ErrorContenido, "sin lenguaje"):
            self.dax("```\nSUM(V[x])\n```")

    def test_el_python_se_ejecuta_aislado(self):
        self.dax("```python\nprint(sum([1, 2]))\n```")
        for codigo in ("1 / 0", "open('/etc/hosts', 'w')", "import os; os.listdir('/Users/x')\n"
                       f"open({str(Path(__file__))!r}).read()",
                       "import socket; socket.create_connection(('1.1.1.1', 443), 3)"):
            with self.assertRaises(libro.ErrorContenido, msg=codigo):
                self.dax(f"```python\n{codigo}\n```")

    def test_figuras_no_admiten_pantallas_enteras(self):
        receta = self.base / "4_libro" / "figuras.json"
        for f in ('{"imagen": "2_procesamiento/C01/capturas/a.jpg"}',
                  '{"pdf": "1_catedra/pdfs/a.pdf", "pagina": 1, "caja": [0, 0.05, 1, 1]}'):
            receta.write_text(f'{{"a": {f}}}')
            with self.assertRaisesRegex(libro.ErrorContenido, "entera"):
                libro.figuras(self.base)

    def test_el_navegador_solo_ve_la_materia_y_mathjax(self):
        self.assertTrue(libro._permitida((self.base / "4_libro" / "a.png").as_uri(), self.base))
        self.assertTrue(libro._permitida(libro.MATHJAX + "es5/tex-chtml.js", self.base))
        for url in ("file:///etc/hosts", "https://otro.test/x", (self.base / ".." / "x").as_uri()):
            self.assertFalse(libro._permitida(url, self.base), url)

    def test_indice_de_dos_paginas(self):
        entradas = [[True, "Unidad 1 · A"], ["", "1.1 Uno"], [True, "Unidad 2 · B"],
                    ["", "2.1 Dos"]]
        textos = ["portada", "Índice Unidad 1 · A 1.1 Uno", "Unidad 2 · B 2.1 Dos",
                  "Unidad 1 ·\nA 1.1 Uno", "Unidad 2 · B", "2.1 Dos"]
        self.assertEqual(libro.numeros_de_pagina(textos, entradas), ["4", "4", "5", "6"])

    def test_figuras_fuera_de_la_materia(self):
        (self.base / "4_libro" / "figuras.json").write_text('{"a": {"imagen": "../x.png"}}')
        with self.assertRaises(libro.ErrorLibro):
            libro.figuras(self.base)

    def test_extrae_pptx_y_excluye_guias(self):
        a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        p = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
        r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        rel = lambda i, t: f'<Relationships><Relationship Id="{i}" Target="{t}"/></Relationships>'
        pdfs = self.base / "1_catedra/pdfs"
        pdfs.mkdir(parents=True)
        with zipfile.ZipFile(pdfs / "Clase 1.pptx", "w") as z:
            z.writestr("ppt/presentation.xml",
                       f'<p:presentation {p} {r}><p:sldId r:id="r1"/></p:presentation>')
            z.writestr("ppt/_rels/presentation.xml.rels", rel("r1", "slides/slide1.xml"))
            z.writestr("ppt/slides/slide1.xml",
                       f'<p:sld {p} {a}><a:p><a:t>Hola </a:t><a:t>mundo</a:t></a:p></p:sld>')
            z.writestr("ppt/slides/_rels/slide1.xml.rels", rel("i", "../media/i.png"))
            z.writestr("ppt/media/i.png", b"png")
        (pdfs / "DAX_guia.pdf").write_bytes(b"%PDF")
        (pdfs / "roto.docx").write_bytes(b"no es zip")
        trabajo = self.base / "t"
        r = extraer.preparar(pdfs, trabajo)
        self.assertEqual(list(r), ["Clase 1.pptx"])
        texto = (trabajo / r["Clase 1.pptx"]).read_text()
        self.assertIn("Hola mundo", texto)
        self.assertIn("[imagen: 2_procesamiento/_material/Clase 1.pptx/d001-1.png]", texto)


class DelCampus(base.Base):
    def archivos(self, *nombres, fecha=100):
        return [{"type": "file", "filename": n, "filepath": "/", "filesize": 4,
                 "mimetype": "application/pdf", "timemodified": fecha,
                 "fileurl": f"{base.CAMPUS}/webservice/pluginfile.php/9/x/{n}?forcedownload=1"}
                for n in nombres]

    def modulo(self, tipo, *nombres, **k):
        return {"id": 5, "name": "Material", "modname": tipo,
                "contents": self.archivos(*nombres, **k)}

    def bajar(self):
        class Campus:
            urls = []

            def descargar_archivo(c, url, parcial):
                c.urls.append(url)
                parcial.write_bytes(url[-4:].encode())

        descarga.descargar_pendientes(self.db, self.config, None, "Python",
                                      campus_adaptador=Campus(), pausa=0)

    def test_recurso_nuevo_se_baja(self):
        self.campus.modulos = []
        self.correr()
        self.campus.modulos = [self.modulo("resource", "a.pdf")]
        self.correr()
        self.bajar()
        destino = self.tmp / "material" / "ICARO" / "Python" / "1_catedra/pdfs" / "a.pdf"
        self.assertTrue(destino.exists())
        self.assertEqual(cola.en_estado(self.db), [])
        self.assertEqual(len(cola.en_estado(self.db, "descargado")), 1)

    def test_carpeta_detecta_archivos_nuevos_y_baja_cada_uno(self):
        self.campus.modulos = [self.modulo("folder", "a.pdf")]
        self.correr()
        self.assertEqual(self.novedades(), [])
        self.campus.modulos = [self.modulo("folder", "a.pdf", "b.pdf")]
        self.correr()
        self.assertEqual([n["titulo"] for n in cola.en_estado(self.db)], ["b.pdf"])
        self.bajar()
        self.assertTrue((self.tmp / "material" / "ICARO" / "Python" / "1_catedra/pdfs" / "b.pdf").exists())
        self.correr()
        self.assertEqual(cola.en_estado(self.db), [])

    def test_existentes_de_una_carpeta(self):
        self.campus.modulos = [self.modulo("folder", "a.pdf", "b.pdf")]
        self.correr()
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 2)
        self.assertEqual(vigilante.encolar_existentes(self.db, self.config), 0)

    def test_el_token_solo_va_al_campus(self):
        m = moodle_api.MoodleAPI(base.CAMPUS, "x")
        with mock.patch.object(m.sesion, "post") as post:
            for url in ("https://otro.test/pluginfile.php/1", f"{base.CAMPUS}/mod/page/view.php",
                        "http://campus.ejemplo.test/pluginfile.php/1"):
                with self.assertRaises(moodle_api.ErrorCampus):
                    m.descargar_archivo(url, self.tmp / "p")
        post.assert_not_called()


class Salud(base.Base):
    def test_campus_caido_avisa_al_tercer_fallo(self):
        self.campus.falla = moodle_api.ErrorCampus("HTTP 500")
        for esperado in (0, 0, 1, 0):
            self.correr()
            self.assertEqual(sum("Falló 3 veces" in t for t in self.enviados), esperado)
        self.campus.falla = None
        self.correr()
        self.assertEqual(salud.activos(self.db), [])


if __name__ == "__main__":
    unittest.main()
