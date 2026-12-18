"""Prepara documentos para la redacción: Claude no puede abrir pptx ni docx.

Todo local y sin ejecutar nada de los archivos.
"""

import posixpath
import re
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import rutas

# Preferencia del usuario: solo las clases. Sin consignas, actividades ni guías.
EXCLUIR = re.compile(r"ejercitaci|consigna|actividad|gu[ií]a|complementari", re.I)
MAXIMO_MIEMBRO = 15 * 1024 * 1024
IMAGENES = (".png", ".jpg", ".jpeg")
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
ID_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def excluido(nombre: str) -> bool:
    return bool(EXCLUIR.search(Path(nombre).name))


# Lecturas complementarias: lo dice el nombre, o es un documento de texto que no se
# presenta como material de una clase. Presentaciones, planillas y videos entran.
DICE_LECTURA = re.compile(
    r"complementari|bibliograf|lecturas?[\s_-]+(recomendad|sugerid|opcional|adicional)", re.I)
DE_CLASE = re.compile(r"clase[\s_]*(n[º°.]\s*)?#?\s*\d"
                      r"|^\W*(presentaci[oó]n|diapositivas|filminas|apunte)", re.I)
TEXTO = (".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md", ".epub")


def es_lectura(titulo: str, ruta: str, categoria: str | None = None) -> bool:
    archivo = Path(ruta or "")
    if categoria == "video" or archivo.stem == "video":
        return False
    nombres = [titulo or "", archivo.name]
    if any(DICE_LECTURA.search(n) for n in nombres):
        return True
    return archivo.suffix.lower() in TEXTO and not any(DE_CLASE.search(n) for n in nombres)


def _leer(z: zipfile.ZipFile, miembro: str) -> bytes:
    if z.getinfo(miembro).file_size > MAXIMO_MIEMBRO:
        raise ValueError(f"{miembro} es demasiado grande")
    return z.read(miembro)


def _relaciones(z, parte: str) -> dict[str, str]:
    carpeta, nombre = posixpath.split(parte)
    ruta = posixpath.join(carpeta, "_rels", f"{nombre}.rels")
    if ruta not in z.namelist():
        return {}
    return {r.get("Id"): posixpath.normpath(posixpath.join(carpeta, r.get("Target")))
            .lstrip("/") for r in ElementTree.fromstring(_leer(z, ruta))
            if r.get("TargetMode") != "External"}


def _parrafos(xml: bytes, ns: str) -> list[str]:
    lineas = []
    for p in ElementTree.fromstring(xml).iter(f"{{{NS[ns]}}}p"):
        texto = "".join(t.text or "" for t in p.iter(f"{{{NS[ns]}}}t")).strip()
        if texto:
            lineas.append(texto)
    return lineas


def pptx(origen: Path, destino: Path, base: Path) -> Path:
    """texto.md con cada diapositiva y sus imágenes."""
    destino.mkdir(parents=True, exist_ok=True)
    lineas = [f"# {origen.name}", ""]
    with zipfile.ZipFile(origen) as z:
        presentacion = "ppt/presentation.xml"
        relaciones = _relaciones(z, presentacion)
        orden = [relaciones[s.get(ID_REL)] for s in
                 ElementTree.fromstring(_leer(z, presentacion)).iter(f"{{{NS['p']}}}sldId")]
        for i, diapositiva in enumerate(orden, 1):
            lineas += [f"## Diapositiva {i}", *_parrafos(_leer(z, diapositiva), "a")]
            n = 0
            for parte in _relaciones(z, diapositiva).values():
                extension = posixpath.splitext(parte)[1].lower()
                if (extension not in IMAGENES or parte not in z.namelist()
                        or z.getinfo(parte).file_size > MAXIMO_MIEMBRO):
                    continue
                n += 1
                imagen = destino / f"d{i:03d}-{n}{extension}"
                imagen.write_bytes(z.read(parte))
                lineas.append(f"[imagen: {imagen.relative_to(base)}]")
            lineas.append("")
    salida = destino / "texto.md"
    salida.write_text("\n".join(lineas), encoding="utf-8")
    return salida


def docx(origen: Path, destino: Path) -> Path:
    destino.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(origen) as z:
        lineas = _parrafos(_leer(z, "word/document.xml"), "w")
    salida = destino / "texto.md"
    salida.write_text("\n\n".join([f"# {origen.name}", *lineas]), encoding="utf-8")
    return salida


def preparar(pdfs: Path, trabajo: Path, omitidos: set = frozenset(),
             elegidos: set = frozenset()) -> dict[str, str]:
    """Copia a `trabajo` lo que Claude puede leer: {ruta original: ruta preparada}."""
    preparados = {}
    for origen in sorted(pdfs.rglob("*")) if pdfs.is_dir() else []:
        relativa = origen.relative_to(pdfs)
        if (not origen.is_file() or origen.is_symlink()
                or (excluido(origen.name) and str(relativa) not in elegidos)
                or str(relativa) in omitidos
                or any(p.startswith(".") for p in relativa.parts)):
            continue
        extension = origen.suffix.lower()
        carpeta = trabajo / rutas.MATERIAL / "__".join(relativa.parts)
        try:
            if extension in (".pdf", ".md", ".txt", *IMAGENES):
                salida = trabajo / rutas.PDFS / relativa
                salida.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(origen, salida)
            elif extension == ".pptx":
                salida = pptx(origen, carpeta, trabajo)
            elif extension == ".docx":
                salida = docx(origen, carpeta)
            elif extension == ".csv":
                carpeta.mkdir(parents=True, exist_ok=True)
                salida = carpeta / "primeras-filas.txt"
                with open(origen, encoding="utf-8", errors="replace") as f:
                    salida.write_text("".join(f.readline() for _ in range(15)), "utf-8")
            else:
                continue             # planillas y binarios: no aportan texto
        except (zipfile.BadZipFile, KeyError, ValueError, ElementTree.ParseError):
            continue                 # archivo dañado: se informa como no preparado
        preparados[str(relativa)] = str(salida.relative_to(trabajo))
    return preparados
