"""Limpieza de la transcripción, secciones y clasificación de capturas con Ollama.

Adaptado de preprocesar.py de Cálculo. No usa Claude ni ninguna API externa.
"""

import base64
import hashlib
import json
import logging
import re
import shutil
import urllib.request
from pathlib import Path

from pipeline.video import ErrorProceso, escribir, listo

log = logging.getLogger("procesar")

OLLAMA = "http://localhost:11434/api"
MODELO_TEXTO = "qwen3:14b"
MODELO_VISION = "gemma3:12b"
BLOQUE_S = 300            # ~5 minutos por bloque
PALABRAS_MINIMAS = 20     # se unen segmentos hasta tener este mínimo
CONSERVAR = 0.6           # si la limpieza deja menos palabras que esto, resumió
VENTANA_REPETIDAS_S = 10
UMBRAL_REPETIDAS = 15

PROMPT_LIMPIAR = """\
Sos un editor de transcripciones académicas. Limpiá el siguiente fragmento de una clase de {materia} en español.

REGLAS OBLIGATORIAS:
1. NO resumir ni condensar: todo el contenido de la clase debe quedar
2. NO agregar información que no esté en el original
3. NO corregir ni modificar código, fórmulas, números, nombres de funciones, columnas o herramientas
4. SÍ: eliminar muletillas ("eh", "este", "bueno entonces", repeticiones inmediatas)
5. SÍ: unir frases en párrafos coherentes de 3 a 6 oraciones
6. SÍ: si algo suena dudoso, dejarlo literal y agregar [?]
7. CONSERVAR la marca de tiempo [hh:mm:ss] al inicio de cada párrafo (la de su primer segmento)
8. Si hay un cambio claro de tema, agregá antes del párrafo un título que empiece con ## y nombre el tema

Fragmento:
{bloque}

Devolvé SOLO el texto limpio en markdown. Sin comentarios ni explicaciones."""

PROMPT_SECCIONES = """\
Identificá entre 4 y 10 secciones temáticas en esta clase de {materia}.
Devolvé SOLO líneas con este formato exacto (sin nada más):
HH:MM:SS|Título breve

Comienzos de párrafo disponibles:
{lista}"""

PROMPT_CAPTURA = """\
Describí esta captura de pantalla de una clase de {materia}.

Respondé EXACTAMENTE en este formato (dos líneas):
CLASIFICACION: UTIL
DESCRIPCION: descripción breve del contenido visible

Usá DESCARTABLE solo si la pantalla está vacía o en transición, o muestra únicamente personas o la sala de la videollamada sin diapositivas, código, datos, gráficos ni programas. En cualquier otro caso: UTIL."""


def ollama(modelo: str, prompt: str, imagen: bytes | None = None, espera: int = 900) -> str:
    mensaje = {"role": "user", "content": prompt}
    if imagen:
        mensaje["images"] = [base64.b64encode(imagen).decode()]
    pedido = {
        "model": modelo, "stream": False, "messages": [mensaje],
        # num_ctx amplio: con el valor por defecto un bloque largo se recorta.
        "options": {"temperature": 0.1, "num_predict": 4096, "num_ctx": 8192},
    }
    if modelo.startswith("qwen"):
        pedido["think"] = False
    req = urllib.request.Request(f"{OLLAMA}/chat", data=json.dumps(pedido).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=espera) as r:
            return json.load(r)["message"]["content"].strip()
    except (OSError, ValueError, KeyError) as e:
        raise ErrorProceso(f"Ollama ({modelo}): {e}") from None


def comprobar_ollama() -> None:
    try:
        with urllib.request.urlopen(f"{OLLAMA}/tags", timeout=5) as r:
            instalados = {m["name"] for m in json.load(r)["models"]}
    except (OSError, ValueError, KeyError):
        raise ErrorProceso("Ollama no responde. Ejecutá: brew services start ollama") from None
    faltan = {MODELO_TEXTO, MODELO_VISION} - instalados
    if faltan:
        raise ErrorProceso(f"Faltan modelos de Ollama: {', '.join(sorted(faltan))}")


def segundos(marca: str) -> int:
    h, m, s = map(int, marca.replace("-", ":").split(":"))
    return h * 3600 + m * 60 + s


# ── Transcripción limpia ─────────────────────────────────────────────────────

def leer_segmentos(texto: str) -> list[dict]:
    return [{"marca": m[1], "s": segundos(m[1]), "texto": m[2].strip()}
            for m in re.finditer(r"^\[(\d{2}:\d{2}:\d{2})\][ \t]*(\S.*)$", texto, re.M)]


def armar_bloques(segmentos: list[dict]) -> list[list[dict]]:
    """Une segmentos cortos y los agrupa en bloques de unos 5 minutos."""
    unidos, junta = [], []
    for seg in segmentos:
        junta.append(seg)
        if (sum(len(s["texto"].split()) for s in junta) >= PALABRAS_MINIMAS
                or seg["texto"].endswith((".", "?", "!"))):
            unidos.append({**junta[0], "texto": " ".join(s["texto"] for s in junta)})
            junta = []
    if junta:
        unidos.append({**junta[0], "texto": " ".join(s["texto"] for s in junta)})
    bloques: list[list[dict]] = []
    for seg in unidos:
        if not bloques or seg["s"] - bloques[-1][0]["s"] >= BLOQUE_S:
            bloques.append([])
        bloques[-1].append(seg)
    return bloques


def _palabras(texto: str) -> int:
    sin_titulos = "\n".join(l for l in texto.split("\n") if not l.startswith("#"))
    return len(re.sub(r"\[\d{1,2}:\d{2}:\d{2}\]", " ", sin_titulos).split())


def limpiar(clase: Path, materia: str, modelo=ollama) -> None:
    destino = clase / "transcripcion_limpia.md"
    if listo(destino):
        log.info("  [limpia] ya existe")
        return
    bloques = armar_bloques(leer_segmentos(
        (clase / "transcripcion.txt").read_text(encoding="utf-8")))
    if not bloques:
        raise ErrorProceso("transcripcion.txt está vacía")
    cache = clase / ".bloques"   # permite retomar sin rehacer lo ya limpiado
    cache.mkdir(exist_ok=True)
    partes, sin_limpiar = [], 0
    for i, bloque in enumerate(bloques, 1):
        original = "\n".join(f"[{s['marca']}] {s['texto']}" for s in bloque)
        guardado = cache / f"{hashlib.sha256(original.encode()).hexdigest()[:16]}.md"
        if not listo(guardado):
            log.info("  [limpia] bloque %d/%d (%s)", i, len(bloques), bloque[0]["marca"])
            limpio = modelo(MODELO_TEXTO,
                            PROMPT_LIMPIAR.format(materia=materia, bloque=original))
            if _palabras(limpio) < CONSERVAR * _palabras(original):
                log.warning("  [limpia] bloque %d: el modelo recortó contenido; "
                            "queda el original", i)
                limpio, sin_limpiar = original, sin_limpiar + 1
            escribir(guardado, limpio)
        partes.append(guardado.read_text(encoding="utf-8").strip())
    escribir(destino, "\n\n".join(partes) + "\n")
    shutil.rmtree(cache)
    log.info("  [limpia] listo (%d bloques, %d sin limpiar)", len(bloques), sin_limpiar)


# ── Secciones ────────────────────────────────────────────────────────────────

def titulos_de(texto: str) -> list[tuple[str, str]]:
    """(marca, título) de cada ## seguido o precedido por una marca de tiempo."""
    marca = r"\[?(\d{1,2}:\d{2}:\d{2})\]?"
    secciones, pendiente = [], None
    for linea in (l.strip() for l in texto.split("\n")):
        if m := re.match(rf"^{marca}\s*##+\s+(.+)", linea) or re.match(
                rf"^##+\s+{marca}\s*(.+)", linea):
            secciones.append((m[1], m[2]))
            pendiente = None
        elif m := re.match(r"^##+\s+(.+)", linea):
            pendiente = m[1]
        elif pendiente and (m := re.match(r"^\[(\d{1,2}:\d{2}:\d{2})\]", linea)):
            secciones.append((m[1], pendiente))
            pendiente = None
    return sorted(((m, " ".join(t.split()[:10])) for m, t in secciones),
                  key=lambda x: segundos(x[0]))


def secciones(clase: Path, materia: str, modelo=ollama) -> None:
    destino = clase / "secciones.md"
    if listo(destino):
        log.info("  [secciones] ya existe")
        return
    texto = (clase / "transcripcion_limpia.md").read_text(encoding="utf-8")
    marcas = re.findall(r"\[(\d{1,2}:\d{2}:\d{2})\]", texto)
    final = max(marcas, key=segundos, default="00:00:00")
    lista = titulos_de(texto)
    # Una clase larga admite más secciones que los microvideos de Cálculo.
    maximo = max(10, segundos(final) // 360)
    if not 3 <= len(lista) <= maximo or any(t.lower() == "título" for _, t in lista):
        comienzos = [f"{m[1]} — {' '.join(m[2].split()[:10])}" for m in
                     re.finditer(r"^\[(\d{1,2}:\d{2}:\d{2})\]\s*(.*)", texto, re.M)]
        paso = max(1, len(comienzos) / 120)
        comienzos = [comienzos[int(i * paso)] for i in range(min(120, len(comienzos)))]
        respuesta = modelo(MODELO_TEXTO, PROMPT_SECCIONES.format(
            materia=materia, lista="\n".join(comienzos)))
        lista = sorted(
            ((m[1], m[2].strip()) for m in re.finditer(
                r"(\d{1,2}:\d{2}:\d{2})\s*\|\s*(?:\d{1,2}:\d{2}:\d{2}\s*\|)?\s*(.+)",
                respuesta) if segundos(m[1]) <= segundos(final)),
            key=lambda x: segundos(x[0]))
    if not lista:
        raise ErrorProceso("No se pudieron identificar secciones")
    capturas = sorted((clase / "capturas").glob("*.jpg"))
    lineas = []
    for i, (inicio, titulo) in enumerate(lista):
        es_ultima = i + 1 == len(lista)
        fin = final if es_ultima else lista[i + 1][0]
        # La primera sección incluye lo anterior; la última, hasta el final del video.
        desde = 0 if i == 0 else segundos(inicio)
        hasta = float("inf") if es_ultima else segundos(fin)
        dentro = [c.name for c in capturas if desde <= segundos(c.stem) < hasta]
        lineas += [f"## [{inicio}] – [{fin}] | {titulo}",
                   f"Capturas: {', '.join(dentro) or 'ninguna'}", ""]
    escribir(destino, "\n".join(lineas))
    log.info("  [secciones] listo (%d)", len(lista))


# ── Capturas útiles ──────────────────────────────────────────────────────────

def repetidas(capturas: list[Path]) -> dict[str, str]:
    """{anterior: posterior} para pantallas casi iguales y cercanas en el tiempo."""
    import imagehash
    from PIL import Image

    hashes = {}
    for c in capturas:
        with Image.open(c) as img:
            hashes[c.name] = imagehash.phash(img)
    resultado = {}
    for a, b in zip(capturas, capturas[1:]):
        if (segundos(b.stem) - segundos(a.stem) <= VENTANA_REPETIDAS_S
                and hashes[a.name] - hashes[b.name] <= UMBRAL_REPETIDAS):
            resultado[a.name] = b.name
    return resultado


def clasificar_capturas(clase: Path, materia: str, modelo=ollama) -> None:
    destino = clase / "capturas_utiles.txt"
    if listo(destino):
        log.info("  [utiles] ya existe")
        return
    capturas = sorted((clase / "capturas").glob("*.jpg"))
    if not capturas:
        raise ErrorProceso("No hay capturas")
    dobles = repetidas(capturas)
    parcial = clase / ".capturas_utiles.parcial"
    hechas = {}
    if parcial.exists():
        hechas = {l.split("|")[0].strip(): l for l in
                  parcial.read_text(encoding="utf-8").splitlines() if l.count("|") >= 2}
    lineas = []
    with open(parcial, "a", encoding="utf-8") as avance:
        for i, c in enumerate(capturas, 1):
            if c.name in dobles:
                lineas.append(f"{c.name} | REPETIDA | duplicado de {dobles[c.name]} (hash)")
                continue
            if c.name not in hechas:
                if i % 25 == 1:
                    log.info("  [utiles] captura %d/%d", i, len(capturas))
                r = modelo(MODELO_VISION, PROMPT_CAPTURA.format(materia=materia),
                           c.read_bytes())
                clasificacion = re.search(r"CLASIFICACION:\W*(UTIL|DESCARTABLE)", r, re.I)
                descripcion = re.search(r"DESCRIPCION:\s*(.+)", r, re.I)
                hechas[c.name] = (
                    f"{c.name} | {clasificacion[1].upper() if clasificacion else 'UTIL'} | "
                    f"{' '.join((descripcion[1] if descripcion else r).split())}")
                avance.write(hechas[c.name] + "\n")
                avance.flush()
            lineas.append(hechas[c.name])
    escribir(destino, "\n".join(lineas) + "\n")
    parcial.unlink()
    cuenta = {k: sum(f"| {k} |" in l for l in lineas)
              for k in ("UTIL", "REPETIDA", "DESCARTABLE")}
    log.info("  [utiles] listo: %s", ", ".join(f"{k} {v}" for k, v in cuenta.items()))
