"""El material de una materia visto por clases, y las comprobaciones de cada paso.

Todo local: qué fuentes tiene cada clase, la copia aislada que ve Claude y la
lectura del temario y del mapa de fuentes.
"""

import hashlib
import json
import re
import shutil
from pathlib import Path

import aprobaciones
import rutas
from aprobaciones import es_video
from pipeline import extraer

GENERAL = "G00"                  # documentos que no son de ninguna clase en particular
TEXTOS_DE_CLASE = ("transcripcion_limpia.md", "secciones.md", "capturas_utiles.txt")
UNIDAD = re.compile(r"^##\s+Unidad\s+(\d+)\s*[·.:—–-]\s*(.+?)\s*$")
TEMA = re.compile(r"^\s*-\s+(\d+)\.(\d+)\s+(.+?)\s*$")
IDENTIFICADOR = re.compile(r"\b(?:C\d{2}(?:-\d+)?|G00|V-[\w-]{8})(?![\w])")


class ErrorRedaccion(Exception):
    motivo = ""                  # limite | sesion | tiempo | error


def huella(*partes) -> str:
    h = hashlib.sha256()
    for p in partes:
        h.update(p if isinstance(p, bytes) else str(p).encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


# ── Clases y fuentes ─────────────────────────────────────────────────────────

def numero_de_clase(texto: str) -> str | None:
    m = re.search(r"clase\s*(?:n[º°.]\s*)?#?\s*0*(\d+)", texto or "", re.I)
    return f"C{int(m[1]):02d}" if m else None


def _relativa(ruta: str | None, base: Path) -> str | None:
    try:
        return str(Path(ruta or "").relative_to(base))
    except ValueError:
        return None


def clase_de_item(materia_dir: Path, n) -> str:
    if es_video(n):
        return Path(n["ruta_local"] or "").parent.name
    relativa = _relativa(n["ruta_local"], materia_dir / rutas.PDFS) or n["titulo"]
    return numero_de_clase(relativa) or numero_de_clase(n["seccion"]) or GENERAL


def inventario(db, materia_dir: Path, materia: dict) -> tuple[dict, set]:
    """({clase: {"video": carpeta|None, "propios": [...], "otros": [...]}}, omitidos).

    `propios` nombran su clase; `otros` se asignan por la sección del campus. Lo
    rechazado, excluido o todavía sin respuesta no se usa, ni las lecturas
    complementarias (salvo las pedidas con `aprobaciones.py --incluir`)."""
    filas = [n for n in db.execute(
        "SELECT * FROM novedades WHERE campus=? AND curso_id=? AND ruta_local IS NOT NULL "
        "ORDER BY id", (materia["campus"], materia["curso_id"]))]
    por_ruta = {n["ruta_local"]: n for n in filas}
    frenados = {r for r, n in por_ruta.items()
                if n["estado"] in ("rechazado", "excluido", "pendiente_aprobacion")}
    incluidas = aprobaciones.incluidas(db)
    clases: dict[str, dict] = {}

    def clase(ident):
        return clases.setdefault(ident, {"video": None, "propios": [], "otros": []})

    for carpeta in sorted((materia_dir / rutas.CLASES).glob("*")):
        video = any(Path(r).parent == carpeta for r in frenados)
        if (carpeta / "transcripcion_limpia.md").is_file() and not video:
            clase(carpeta.name)["video"] = carpeta

    pdfs, omitidos = materia_dir / rutas.PDFS, set()
    for ruta in sorted(pdfs.rglob("*")) if pdfs.is_dir() else []:
        relativa = ruta.relative_to(pdfs)
        if (not ruta.is_file() or ruta.is_symlink()
                or any(p.startswith(".") for p in relativa.parts)):
            continue
        fila = por_ruta.get(str(ruta))
        descartada = str(ruta) not in incluidas and (
            extraer.excluido(ruta.name)
            # Lo que ya está en el libro no se saca solo.
            or (not (fila and fila["estado"] in ("redactado", "publicado"))
                and extraer.es_lectura(fila["titulo"] if fila else "", str(ruta),
                                       fila["categoria"] if fila else None)))
        if str(ruta) in frenados or descartada:
            omitidos.add(str(relativa))
            continue
        propia = numero_de_clase(str(relativa))
        ident = propia or numero_de_clase(fila["seccion"] if fila else "") or GENERAL
        clase(ident)["propios" if propia else "otros"].append(str(relativa))
    return dict(sorted(clases.items())), omitidos


def huella_de_clase(materia_dir: Path, fuentes: dict) -> str:
    partes = []
    if fuentes["video"]:
        partes.append((fuentes["video"] / "transcripcion_limpia.md").read_bytes())
    for relativa in fuentes["propios"] + fuentes["otros"]:
        partes += [relativa, (materia_dir / rutas.PDFS / relativa).read_bytes()]
    return huella(*partes)


# ── Copia aislada ────────────────────────────────────────────────────────────

def preparar(materia_dir: Path, clases: dict, omitidos: set, skill: Path,
             obra: Path) -> dict[str, str]:
    """Pone en `obra` lo que Claude puede leer, sin tocar obra/4_libro.
    Devuelve {documento original: documento preparado}."""
    obra.mkdir(parents=True, exist_ok=True)
    for nombre in (rutas.CATEDRA, rutas.CLASES, rutas.APUNTES, "referencia"):
        shutil.rmtree(obra / nombre, ignore_errors=True)
    (obra / rutas.LIBRO).mkdir(exist_ok=True)
    (obra / rutas.APUNTES).mkdir()
    shutil.copy(skill, obra / "SKILL.md")
    shutil.copy(materia_dir / "materia.md", obra / "materia.md")
    elegidos = {r for f in clases.values() for r in f["propios"] + f["otros"]}
    preparados = extraer.preparar(materia_dir / rutas.PDFS, obra, omitidos, elegidos)
    for ident, f in clases.items():
        apunte = materia_dir / rutas.APUNTES / f"{ident}.md"
        if apunte.is_file():
            shutil.copy(apunte, obra / rutas.APUNTES / apunte.name)
        if not f["video"]:
            continue
        origen, destino = f["video"], obra / rutas.CLASES / ident
        (destino / "capturas").mkdir(parents=True)
        for nombre in TEXTOS_DE_CLASE:
            if not (origen / nombre).is_file():
                raise ErrorRedaccion(f"Falta {nombre} de la clase {ident}")
            shutil.copy(origen / nombre, destino / nombre)
        for linea in (origen / "capturas_utiles.txt").read_text("utf-8").splitlines():
            partes = [p.strip() for p in linea.split("|")]
            captura = origen / "capturas" / Path(partes[0]).name
            if len(partes) > 1 and partes[1] == "UTIL" and captura.is_file():
                shutil.copy(captura, destino / "capturas" / captura.name)
    return preparados


def lineas_de_material(ident: str, fuentes: dict, preparados: dict) -> str:
    lineas = []
    if fuentes["video"]:
        lineas.append(f"- Clase en video: {rutas.CLASES}/{ident}/ (transcripción automática, secciones "
                      "y capturas)")
    lineas += [f"- {preparados[r]}" for r in fuentes["propios"] if r in preparados]
    otros = [preparados[r] for r in fuentes["otros"] if r in preparados]
    if otros:
        lineas.append("Otros archivos de la misma sección del campus (usalos solo si son "
                      "material de la clase):")
        lineas += [f"- {r}" for r in otros]
    return "\n".join(lineas)


# ── Temario y fuentes ────────────────────────────────────────────────────────

def leer_temario(texto: str) -> dict[int, dict]:
    """{unidad: {"nombre": ..., "temas": {"1.1": línea}, "bloque": texto}}."""
    unidades: dict[int, dict] = {}
    actual = None
    for linea in texto.splitlines():
        if m := UNIDAD.match(linea):
            actual = int(m[1])
            if actual in unidades:
                raise ErrorRedaccion(f"El temario repite la Unidad {actual}")
            unidades[actual] = {"nombre": m[2], "temas": {}, "bloque": linea}
            continue
        if linea.startswith("## "):
            actual = None
        if actual is None:
            continue
        unidades[actual]["bloque"] += "\n" + linea
        if m := TEMA.match(linea):
            numero = f"{m[1]}.{m[2]}"
            if int(m[1]) != actual or numero in unidades[actual]["temas"]:
                raise ErrorRedaccion(f"Tema {numero} repetido o fuera de su unidad")
            unidades[actual]["temas"][numero] = linea.strip()
    if not unidades or any(not u["temas"] for u in unidades.values()):
        raise ErrorRedaccion('El temario no respeta el formato "## Unidad n · Nombre" '
                             'con temas "- n.m Título"')
    return unidades


def filas_de_fuentes(texto: str) -> dict[str, str]:
    filas: dict[str, str] = {}
    for linea in texto.split("\n## ")[0].splitlines():
        if m := re.match(r"\|\s*(\d+\.\d+)\s*\|(.*)\|\s*$", linea):
            filas[m[1]] = filas.get(m[1], "") + m[2]
    return filas


def firma_de_unidad(unidad: dict, filas: dict, apuntes: Path) -> str:
    propias = [f"{t}{filas.get(t, '')}" for t in unidad["temas"]]
    citados = sorted(set(IDENTIFICADOR.findall(" ".join(propias))))
    contenidos = [(apuntes / f"{c}.md").read_bytes() for c in citados
                  if (apuntes / f"{c}.md").is_file()]
    return huella(unidad["bloque"].strip(), *propias, *contenidos)


def controlar_temario(libro: Path, apuntes: set, publicados: set) -> None:
    for nombre in ("temario.md", "fuentes.md", "libro.json"):
        if not (libro / nombre).is_file():
            raise ErrorRedaccion(f"Falta {rutas.LIBRO}/{nombre}")
    unidades = leer_temario((libro / "temario.md").read_text("utf-8"))
    filas = filas_de_fuentes((libro / "fuentes.md").read_text("utf-8"))
    temas = {t for u in unidades.values() for t in u["temas"]}
    if sin := sorted(t for t in temas
                     if not set(IDENTIFICADOR.findall(filas.get(t, ""))) & apuntes):
        raise ErrorRedaccion(f"En fuentes.md faltan filas con su apunte para: {', '.join(sin)}")
    if faltan := sorted(publicados - temas):
        raise ErrorRedaccion(f"El temario quitó temas que ya están en el libro: {', '.join(faltan)}")
    try:
        declaradas = {int(k) for k in
                      json.loads((libro / "libro.json").read_text("utf-8"))["unidades"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ErrorRedaccion("4_libro/libro.json está mal formado") from None
    if declaradas != set(unidades):
        raise ErrorRedaccion("Las unidades de libro.json no coinciden con las del temario")


def temas_escritos(libro: Path, n: int | str = "*") -> dict[str, Path]:
    return {m[1]: p for p in sorted(libro.glob(f"U{n}/*.md"))
            if (m := re.match(r"(\d+\.\d+)-", p.name))}


def palabras(archivos) -> int:
    return sum(len(p.read_text("utf-8").split()) for p in archivos)


def controlar_unidad(libro: Path, n: int, unidad: dict, antes: int) -> None:
    escritos = temas_escritos(libro, n)
    if faltan := sorted(set(unidad["temas"]) - set(escritos)):
        raise ErrorRedaccion(f"Faltan los temas {', '.join(faltan)} de la Unidad {n}")
    if sobran := sorted(set(escritos) - set(unidad["temas"])):
        raise ErrorRedaccion(f"Hay temas que no están en el temario: {', '.join(sobran)}")
    if len(list(libro.glob(f"U{n}/[0-9]*.md"))) != len(escritos):
        raise ErrorRedaccion(f"Hay dos archivos para un mismo tema en la Unidad {n}")
    for numero, ruta in escritos.items():
        texto = ruta.read_text("utf-8")
        if not re.match(rf"\s*## {re.escape(numero)}\s", texto):
            raise ErrorRedaccion(f'{ruta.name} tiene que empezar con "## {numero} Nombre"')
        if "::: ejemplo" not in texto:
            raise ErrorRedaccion(f"El tema {numero} no tiene ningún recuadro ::: ejemplo")
        if re.search(r"^::: ejemplo(?![ \t]+(?:clase|ilustrativo)[ \t]*$)", texto, re.M):
            raise ErrorRedaccion(f'En el tema {numero} cada ejemplo tiene que ser '
                                 '"::: ejemplo clase" o "::: ejemplo ilustrativo"')
    for nombre in ("resumen.md", "repaso.md"):
        if not (libro / f"U{n}" / nombre).is_file():
            raise ErrorRedaccion(f"Falta U{n}/{nombre}")
    if palabras(escritos.values()) < 0.8 * antes:
        raise ErrorRedaccion(f"La Unidad {n} quedó con mucho menos contenido que antes")
