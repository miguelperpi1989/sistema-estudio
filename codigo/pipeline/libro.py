"""Arma el libro de una materia (PDF y .md) a partir de su carpeta 4_libro/.

Uso:  python -m pipeline.libro "<carpeta de la materia>"      # genera y publica en Drive

4_libro/libro.json     {"titulo": "...", "subtitulo": "...", "unidades": {"1": "..."}}
4_libro/figuras.json   {"nombre": {"pdf": "1_catedra/pdfs/x.pdf", "pagina": 3, "caja": [x0,y0,x1,y1]}}
                       {"nombre": {"imagen": "2_procesamiento/_material/.../d001-1.png"}}
4_libro/U<n>/<n>.<m>-<slug>.md, resumen.md, repaso.md

El contenido puede venir de una redacción automática, así que se valida y el
navegador que imprime solo accede a la carpeta de la materia y a MathJax.
"""

import html
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import markdown

import carpetas
import rutas
from pipeline import verificar

MATHJAX = "https://cdn.jsdelivr.net/npm/mathjax@3/"
PROHIBIDO = re.compile(
    r"<\s*(script|iframe|object|embed|link|meta|img|base|form|style|svg)\b|javascript:|"
    r"<[^>]*\son\w+\s*=", re.I)
RESTOS = ("[?]", "▶", "⚠️", "📄", "@@M", ":::")

# Control de calidad: lo que un libro limpio no puede decir. Se buscan frases y no
# palabras sueltas porque "video", "minutos" o "profesor" pueden ser contenido.
MARCAS = re.compile(r"\[\?\]|▶|⚠|📄|<!--(?!resoluciones-->)")
META = (
    ("nombre de archivo", re.compile(
        r"[\w)-]\.(?:pdf|pptx|docx|mp4|srt)\b|transcripcion_limpia|capturas_utiles", re.I)),
    ("minuto de video", re.compile(
        r"\bC\d{2}\W{1,3}\d{1,2}:\d{2}|\[\s*\d{1,2}:\d{2}(?::\d{2})?\s*\]|"
        r"\b(?:minuto|min\.?)\s+\d{1,2}:\d{2}|\ben el minuto\b", re.I)),
    ("referencia al video, al material o al docente", re.compile(
        r"\b(?:en|según|ver|mirá) (?:el|este) video\b|"
        r"\b(?:el|la) (?:profe|profesor|profesora|docente)\b|\bcátedra dice\b|"
        r"\bsegún (?:el|la) (?:pdf|diapositiva|presentación|grabación)\b|"
        r"\bdiapositivas? \d+", re.I)),
    # "en la clase Persona" o "en la clase `Auto`" es contenido de programación.
    ("referencia a la clase", re.compile(
        r"(?i:\ben (?:la|esta) clase\b)(?! +[`A-Z])|"
        r"(?i:\b(?:visto|vimos|explicado|dado) en clase\b)")),
)
ORIGEN = {"clase": "Ejemplo de clase", "ilustrativo": "Ejemplo ilustrativo"}
SIN_ORIGEN = re.compile(r"^::: ejemplo(?![ \t]+(?:clase|ilustrativo)[ \t]*$).*$", re.M)
AREA_MAXIMA = 0.8            # de una diapositiva o captura: más es la pantalla entera


class ErrorLibro(Exception):
    pass


class ErrorContenido(ErrorLibro):
    """El problema está en 4_libro/ y se puede corregir editándolo."""


CSS = """
@page{size:A4}
body{font-family:"Charter","Georgia",serif;font-size:10.5pt;line-height:1.42;color:#1b1b1b}
h1,h2,h3,h4{font-family:"Helvetica Neue",Arial,sans-serif;color:#14365d;break-after:avoid}
h1{font-size:22pt} h2{font-size:15pt;border-bottom:1.5px solid #14365d;padding-bottom:2pt;margin-top:18pt}
h3{font-size:12.5pt;margin-top:14pt} h4{font-size:11pt;margin-top:10pt}
.caja{border-left:4px solid;border-radius:4px;padding:6pt 10pt;margin:8pt 0;break-inside:avoid}
.caja p{margin:3pt 0}
.definicion{border-color:#1f5fa8;background:#eef4fb}
.teorema{border-color:#6b3fa0;background:#f4effa}
.propiedad{border-color:#2f7d6b;background:#edf7f4}
.metodo{border-color:#2e7d32;background:#eef7ee}
.ejemplo{border-color:#9e9e9e;background:#f7f7f7}
.ojo{border-color:#c77700;background:#fff6e5}
.caja::before{display:block;font:bold 9.5pt "Helvetica Neue",Arial,sans-serif;text-transform:uppercase;letter-spacing:.04em;margin-bottom:3pt}
.definicion::before{content:"Definición";color:#1f5fa8} .teorema::before{content:"Teorema";color:#6b3fa0}
.propiedad::before{content:"Propiedad";color:#2f7d6b} .metodo::before{content:"Cómo se aplica";color:#2e7d32}
.ejemplo::before{content:"Ejemplo";color:#616161} .ejemplo.clase::before{content:"Ejemplo de clase"} .ejemplo.ilustrativo::before{content:"Ejemplo ilustrativo"} .ojo::before{content:"Ojo";color:#c77700}
figure{break-inside:avoid;text-align:center;margin:10pt 0} figure img{max-width:100%;max-height:7.5cm}
figcaption{font-size:9.5pt;color:#555;font-style:italic}
table{border-collapse:collapse;margin:8pt auto;font-size:10pt;break-inside:avoid}
th,td{border:1px solid #c8c8c8;padding:3pt 7pt} th{background:#eef1f5}
.unidad-portada,.resoluciones,.portada{break-before:page}
.portada{text-align:center;padding-top:7cm} .portada h1{font-size:34pt;border:0}
.portada p{font-family:"Helvetica Neue",Arial,sans-serif;color:#555}
.unidad-portada h1{font-size:26pt;margin:0 0 6pt}
.indice a{color:inherit;text-decoration:none}
.indice .u{font-weight:bold;margin-top:8pt}
.indice .sub{margin-left:14pt;font-size:10pt}
.indice .dots{display:flex} .indice .dots span.fill{flex:1;border-bottom:1px dotted #999;margin:0 4pt 3pt}
img{max-width:100%}
.MathJax,mjx-container[display=true]{margin:.6em 0!important}
li,p{orphans:2;widows:2}
p:has(+ figure){break-after:avoid}
pre{background:#fff;border:1px solid #ddd;padding:5pt;font-size:9pt;white-space:pre-wrap}
"""


def nombre_de(carpeta: Path) -> str:
    return f"{carpeta.name.replace(' ', '_')}_Libro"


def _dentro(base: Path, ruta: str) -> Path:
    destino = (base / ruta).resolve()
    if base.resolve() not in destino.parents:
        raise ErrorLibro(f"Ruta fuera de la materia: {ruta}")
    return destino


def leer_config(base: Path) -> tuple[str, str, dict[int, str]]:
    try:
        c = json.loads((base / rutas.LIBRO / "libro.json").read_text(encoding="utf-8"))
        unidades = {int(k): str(v) for k, v in c["unidades"].items()}
        return str(c["titulo"]), str(c.get("subtitulo", "")), unidades
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as e:
        raise ErrorContenido(f"4_libro/libro.json falta o está mal formado ({e})") from None


def temas_de(base: Path, n: int) -> list[Path]:
    def orden(p: Path):
        return [int(x) for x in p.name.split("-")[0].split(".")]
    return sorted((p for p in (base / rutas.LIBRO / f"U{n}").glob("*.md")
                   if re.match(rf"{n}\.\d+-", p.name)), key=orden)


def validar(base: Path) -> None:
    """Rechaza HTML activo y figuras que no estén en 4_libro/fig."""
    raiz = base / rutas.LIBRO
    for md in sorted(raiz.rglob("*.md")):
        partes = md.relative_to(raiz).parts
        if partes[0] == "scripts" or any(p.startswith(".") for p in partes):
            continue
        texto = md.read_text(encoding="utf-8")
        sin_codigo = re.sub(r"```[\s\S]*?```|`[^`\n]*`", "", texto)
        if m := PROHIBIDO.search(sin_codigo):
            raise ErrorContenido(f"{md.name}: HTML no permitido ({m[0][:30]})")
        for ruta in re.findall(r"!\[[^\n]*?\]\(\s*([^)\s]+)", sin_codigo):
            if not re.fullmatch(r"\.\./fig/[\w.-]+\.(png|jpg|jpeg|svg)", ruta):
                raise ErrorContenido(f"{md.name}: figura fuera de 4_libro/fig: {ruta}")
        if re.search(r"!\[[^\n]*?\]\[|^\s*\[[^\]]+\]:\s*\S", sin_codigo, re.M):
            raise ErrorContenido(f"{md.name}: no se admiten enlaces o figuras por referencia")


# ── Figuras ──────────────────────────────────────────────────────────────────

def _sin_margen(img):
    from PIL import Image, ImageChops

    fondo = Image.new("RGB", img.size, img.getpixel((0, 0)))
    caja = ImageChops.difference(img, fondo).convert("L").point(
        lambda v: v > 12 and 255).getbbox()
    if not caja:
        return img
    x0, y0, x1, y1 = caja
    return img.crop((max(x0 - 12, 0), max(y0 - 12, 0),
                     min(x1 + 12, img.width), min(y1 + 12, img.height)))


def figuras(base: Path) -> int:
    """Genera 4_libro/fig desde figuras.json. Sin el origen, conserva la figura que ya está."""
    from PIL import Image

    receta = base / rutas.LIBRO / "figuras.json"
    if not receta.exists():
        return 0
    try:
        lista = json.loads(receta.read_text(encoding="utf-8"))
        items = list(lista.items())
    except (ValueError, AttributeError):
        raise ErrorContenido("4_libro/figuras.json está mal formado") from None
    destino = base / rutas.FIG
    destino.mkdir(parents=True, exist_ok=True)
    for nombre, f in items:
        if not re.fullmatch(r"[\w-]+", nombre):
            raise ErrorContenido(f"Nombre de figura no válido: {nombre}")
        salida = destino / f"{nombre}.png"
        try:
            origen = _dentro(base, f.get("pdf") or f["imagen"])
            x0, y0, x1, y1 = (float(v) for v in f.get("caja", (0, 0, 1, 1)))
            partes = origen.relative_to(base.resolve()).parts
            # Capturas de clase sí; los documentos convertidos (_material) no.
            pantalla = "pdf" in f or (partes[0] == rutas.CLASES and partes[1:2] != ("_material",))
            if pantalla and (x1 - x0) * (y1 - y0) > AREA_MAXIMA:
                raise ErrorContenido(f"Figura {nombre}: es una diapositiva o captura entera; "
                                     "la caja tiene que recortar solo la figura")
            if not origen.is_file():
                if salida.is_file():
                    continue
                raise ErrorContenido(f"Figura {nombre}: no existe {f.get('pdf') or f['imagen']}")
            with tempfile.TemporaryDirectory() as tmp:
                if "pdf" in f:
                    pagina = str(int(f["pagina"]))
                    pre = Path(tmp) / "p"
                    subprocess.run(["pdftoppm", "-r", "160", "-png", "-f", pagina, "-l",
                                    pagina, "-singlefile", str(origen), str(pre)],
                                   check=True, capture_output=True, timeout=120)
                    origen = Path(f"{pre}.png")
                with Image.open(origen) as imagen:
                    img = imagen.convert("RGB")
                w, h = img.size
                _sin_margen(img.crop((int(x0 * w), int(y0 * h), int(x1 * w),
                                      int(y1 * h)))).save(salida)
        except (KeyError, TypeError, ValueError, OSError, SystemError,
                subprocess.SubprocessError) as e:
            raise ErrorContenido(f"Figura {nombre}: {e}") from None
    return len(items)


# ── Control de calidad ───────────────────────────────────────────────────────

def control_de_calidad(base: Path, titulo: str, subtitulo: str, unidades: dict) -> None:
    """Revisa todo lo que se publica: portada, temas, glosarios y repasos."""
    textos = [("libro.json", "\n".join([titulo, subtitulo, *unidades.values()]))]
    for n in sorted(unidades):
        temas = temas_de(base, n)
        if not temas:
            continue
        carpeta = base / rutas.LIBRO / f"U{n}"
        textos += [(f"U{n}/{p.name}", p.read_text(encoding="utf-8"))
                   for p in [*temas, carpeta / "resumen.md", carpeta / "repaso.md"]
                   if p.exists()]
    problemas = []
    for archivo, texto in textos:
        for m in SIN_ORIGEN.finditer(texto):
            linea = texto.count("\n", 0, m.start()) + 1
            problemas.append(f"{archivo}:{linea}: ejemplo sin origen: usá "
                             '"::: ejemplo clase" o "::: ejemplo ilustrativo"')
        for ruta in re.findall(r"!\[[^\n]*?\]\(\s*\.\./fig/([^)\s]+)", texto):
            if not (base / rutas.FIG / ruta).is_file():
                problemas.append(f"{archivo}: usa una figura que no existe ({ruta})")
        sin_codigo = re.sub(r"```[\s\S]*?```|`[^`\n]*`",
                            lambda m: "`" + "\n" * m[0].count("\n") + "`", texto)
        for tipo, patron, donde in [("marca interna", MARCAS, texto),
                                    *((t, p, sin_codigo) for t, p in META)]:
            for m in patron.finditer(donde):
                linea = donde.count("\n", 0, m.start()) + 1
                contexto = donde.split("\n")[linea - 1].strip()[:100]
                problemas.append(f"{archivo}:{linea}: {tipo} «{m[0]}» en: {contexto}")
    # Paso fijo: el código se ejecuta y los resultados se recalculan.
    problemas += verificar.problemas(base, [
        p for n in sorted(unidades) if temas_de(base, n)
        for p in [*temas_de(base, n), base / rutas.LIBRO / f"U{n}" / "resumen.md",
                  base / rutas.LIBRO / f"U{n}" / "repaso.md"] if p.exists()])
    if problemas:
        extra = f"\n… y {len(problemas) - 20} más" if len(problemas) > 20 else ""
        raise ErrorContenido("\n".join(problemas[:20]) + extra)


# ── HTML, PDF y Markdown ─────────────────────────────────────────────────────

def render(md: str, carpeta: Path) -> str:
    guardado: list[str] = []

    def guardar(m):
        guardado.append(m.group(0))
        return f"@@M{len(guardado) - 1}@@"

    t = re.sub(r"\$\$[\s\S]+?\$\$", guardar, md)
    t = re.sub(r"\$[^$\n]+?\$", guardar, t)
    t = re.sub(r"^::: (\w+(?: \w+)?)[ \t]*\n([\s\S]*?)\n:::\s*$",
               lambda m: f'<div class="caja {m[1]}" markdown="1">\n\n{m[2]}\n\n</div>',
               t, flags=re.M)

    def figura(m):
        src = (carpeta / m[2]).resolve()
        return (f'<figure><img src="{src.as_uri()}">'
                f"<figcaption>{html.escape(m[1])}</figcaption></figure>")

    t = re.sub(r"!\[(.*?)\]\((.*?)\)", figura, t)
    t = t.replace("<!--resoluciones-->", '<div class="resoluciones"></div>')
    h = markdown.markdown(t, extensions=["tables", "fenced_code", "sane_lists", "md_in_html"])
    return re.sub(r"@@M(\d+)@@",
                  lambda m: html.escape(guardado[int(m[1])], quote=False), h)


def _unidad(base: Path, n: int, titulo: str) -> tuple[str, list]:
    """(HTML de la unidad, entradas del índice)."""
    carpeta = base / rutas.LIBRO / f"U{n}"
    indice = [("u", f"Unidad {n} · {titulo}", f"u{n}")]

    def ancla(m):
        nivel, texto = len(m[1]), m[2]
        ident = "t" + texto.split()[0].replace(".", "-")
        indice.append(("sub" if nivel == 3 else "", texto, ident))
        return f'<h{nivel} id="{ident}">{html.escape(texto)}</h{nivel}>'

    md = "\n\n".join(p.read_text(encoding="utf-8") for p in temas_de(base, n))
    md = re.sub(r"^(##|###) (\d+\.\d+.*)$", ancla, md, flags=re.M)
    cuerpo = (f'<section class="unidad-portada"><h1 id="u{n}">Unidad {n} · '
              f"{html.escape(titulo)}</h1></section><section>{render(md, carpeta)}</section>")
    for nombre, archivo, ident in (("Glosario", "resumen.md", f"r{n}"),
                                   ("Repaso", "repaso.md", f"p{n}")):
        f = carpeta / archivo
        if not f.exists():
            continue
        md = f.read_text(encoding="utf-8")
        md = re.sub(r"^## (.+)$", rf'<h2 id="{ident}">\1</h2>', md, count=1, flags=re.M)
        indice.append(("", f"{nombre} de la Unidad {n}", ident))
        if "## Respuestas" in md:
            md = md.replace("## Respuestas",
                            f'<h2 id="s{n}">Respuestas de la Unidad {n}</h2>', 1)
            indice.append(("", f"Respuestas de la Unidad {n}", f"s{n}"))
        cuerpo += f"<section>{render(md, carpeta)}</section>"
    return cuerpo, indice


def exportar_md(base: Path, salida: Path, titulo: str, subtitulo: str, unidades: dict):
    partes = [f"# {titulo}\n\nLibro de estudio · {subtitulo}\n"]
    for n in sorted(unidades):
        if not temas_de(base, n):
            continue
        partes.append(f"\n---\n\n# Unidad {n} · {unidades[n]}\n")
        carpeta = base / rutas.LIBRO / f"U{n}"
        for f in temas_de(base, n) + [carpeta / "resumen.md", carpeta / "repaso.md"]:
            if f.exists():
                t = f.read_text(encoding="utf-8").strip()
                t = t.replace("](../fig/", f"]({rutas.FIG}/").replace(
                    "<!--resoluciones-->", "\n---\n")
                # En el .md no hay estilos: el origen del ejemplo va escrito.
                t = re.sub(r"^::: ejemplo (clase|ilustrativo)[ \t]*$", lambda m: m[0] + "\n"
                           + f"**{ORIGEN[m[1]]}**\n", t, flags=re.M)
                partes.append(f"\n{t}\n")
    salida.write_text("\n".join(partes), encoding="utf-8")


def _permitida(url: str, base: Path) -> bool:
    if url.startswith(MATHJAX):
        return True
    p = urlsplit(url)
    return p.scheme == "file" and base in Path(unquote(p.path)).resolve().parents


def _imprimir(documento: str, base: Path, salida: Path, titulo: str):
    from playwright.sync_api import sync_playwright

    temporal = base / rutas.LIBRO / "_libro.html"
    temporal.write_text(documento, encoding="utf-8")
    try:
        with sync_playwright() as p:
            navegador = p.chromium.launch()
            pagina = navegador.new_page()
            pagina.route("**/*", lambda r: r.continue_()
                         if _permitida(r.request.url, base) else r.abort())
            pagina.goto(temporal.as_uri())
            pagina.wait_for_function("window.MathJax && MathJax.typesetPromise", timeout=60000)
            pagina.evaluate("MathJax.typesetPromise()")
            pagina.wait_for_timeout(1500)

            def pdf():
                pagina.pdf(
                    path=str(salida), format="A4", print_background=True,
                    margin=dict(top="20mm", bottom="20mm", left="22mm", right="22mm"),
                    display_header_footer=True,
                    header_template='<div style="font:8pt Helvetica;color:#777;width:100%;'
                    f'text-align:right;padding-right:22mm">{html.escape(titulo)}</div>',
                    footer_template='<div style="font:8pt Helvetica;color:#777;width:100%;'
                    'text-align:center"><span class="pageNumber"></span></div>')

            pdf()  # primera pasada, para saber en qué página cae cada título
            textos = texto_pdf(salida).split("\f")

            entradas = pagina.evaluate(
                "[...document.querySelectorAll('.indice .dots')].map("
                "d=>[d.classList.contains('u'),d.querySelector('a').textContent])")
            numeros = numeros_de_pagina(textos, entradas)
            pagina.evaluate("n=>document.querySelectorAll('.indice .pg')"
                            ".forEach((e,i)=>e.textContent=n[i])", numeros)
            pdf()
            navegador.close()
    finally:
        temporal.unlink(missing_ok=True)


def numeros_de_pagina(textos: list[str], entradas: list) -> list[str]:
    """Página de cada entrada `(es_unidad, título)` del índice, que empieza en la 2."""
    normales = [" ".join(t.split()) for t in textos]

    def buscar(titulo: str, desde: int):
        norma = " ".join(titulo.split())
        return next((i for i, t in enumerate(normales[desde - 1:], desde) if norma in t), 0)

    # El índice puede ocupar varias páginas: el contenido empieza después de la
    # primera aparición de su última entrada.
    inicio = contenido = (buscar(entradas[-1][1], 2) or 2) + 1 if entradas else 3
    numeros = []
    for es_unidad, titulo in entradas:
        if es_unidad:
            inicio = buscar(titulo, inicio) or inicio
            numeros.append(str(inicio))
        else:
            numeros.append(str(buscar(titulo, max(inicio, contenido)) or ""))
    return numeros


def texto_pdf(pdf: Path) -> str:
    return subprocess.run(["pdftotext", str(pdf), "-"], check=True, capture_output=True,
                          text=True, timeout=120).stdout


def construir(base: Path, nombre: str | None = None) -> Path:
    """Valida, genera figuras, PDF y .md dentro de `base`. Devuelve el PDF."""
    base = base.resolve()
    nombre = nombre or nombre_de(base)
    titulo, subtitulo, unidades = leer_config(base)
    validar(base)
    figuras(base)
    presentes = [n for n in sorted(unidades) if temas_de(base, n)]
    if not presentes:
        raise ErrorContenido("El libro no tiene ningún tema")
    control_de_calidad(base, titulo, subtitulo, unidades)
    cuerpos, indice = [], ""
    for n in presentes:
        cuerpo, entradas = _unidad(base, n, unidades[n])
        cuerpos.append(cuerpo)
        for clase, texto, ident in entradas:
            indice += (f'<div class="dots {clase}"><a href="#{ident}">{html.escape(texto)}</a>'
                       f'<span class="fill"></span><a class="pg" href="#{ident}"></a></div>')
    documento = f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><style>{CSS}</style>
<script>window.MathJax={{tex:{{inlineMath:[['$','$']],displayMath:[['$$','$$']]}}}}</script>
<script src="{MATHJAX}es5/tex-chtml.js"></script></head><body>
<section class="portada"><h1>{html.escape(titulo)}</h1><p>Libro de estudio</p><p>{html.escape(subtitulo)}</p></section>
<section class="unidad-portada indice"><h1>Índice</h1>{indice}</section>
{''.join(cuerpos)}</body></html>"""
    pdf = base / f"{nombre}.pdf"
    try:
        _imprimir(documento, base, pdf, titulo)
    except ErrorLibro:
        raise
    except Exception as e:            # navegador, red o herramientas de PDF
        raise ErrorLibro(f"No se pudo generar el PDF: {str(e).splitlines()[0][:200]}") from None
    texto = texto_pdf(pdf)
    if restos := [r for r in RESTOS if r in texto]:
        raise ErrorContenido(f"Quedaron marcas internas en el PDF: {', '.join(restos)}")
    exportar_md(base, pdf.with_suffix(".md"), titulo, subtitulo, unidades)
    return pdf


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    import publicar
    import vigilante

    carpeta = Path(sys.argv[1]).expanduser().resolve()
    try:
        pdf = construir(carpeta)
        print("PDF:", pdf)
        config = vigilante.cargar_config()
        entrega = publicar.publicar_libro(carpeta, publicar.carpeta_destino(config))
        print(f"Drive: {len(entrega.archivos)} archivos. {entrega.resumen()}")
        carpetas.escribir_leeme(carpeta)
    except (ErrorLibro, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
