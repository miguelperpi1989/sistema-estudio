"""Etapa 3: baja lo pendiente a la carpeta de cada materia.

Uso (desde ~/sistema-estudio/codigo):
  ../.venv/bin/python -m pipeline.descarga --materia "Data Analytics" --simular
  ../.venv/bin/python -m pipeline.descarga --materia "Data Analytics" --sin-videos
  ../.venv/bin/python -m pipeline.descarga --materia "Data Analytics" --id 12

Videos     → <materia>/2_procesamiento/<ID>/video.mp4  (y una línea en 1_catedra/clases.txt)
Lo demás   → <materia>/1_catedra/pdfs/

Respeta el bloqueo de descarga del dueño del archivo. Nunca pisa un archivo.
Si se corta, al repetir el comando continúa donde quedó.
"""

import argparse
import fcntl
import hashlib
import logging
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
import mimetypes

import aprobaciones
import carpetas
import cola
import llavero
import rutas
import vigilante
from adaptadores import google_drive, moodle_api

log = logging.getLogger("descarga")

MARGEN_DISCO = 5 * 1024**3
INTENTOS = 3
EXPORTAR = {
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
}
EXTENSION_VIDEO = {"video/mp4": ".mp4", "video/quicktime": ".mov",
                   "video/x-matroska": ".mkv", "video/webm": ".webm"}


class Omitido(Exception):
    def __init__(self, motivo: str, permanente: bool = False):
        super().__init__(motivo)
        self.permanente = permanente     # no se va a poder bajar sin cambiar el código


def nombre_archivo(nombre: str) -> str:
    """Un nombre de Drive no puede salirse de la carpeta ni quedar oculto."""
    limpio = re.sub(r'[/\\:\x00-\x1f]+', "-", nombre).strip().lstrip(".")
    base, punto, ext = limpio.rpartition(".")
    if len(limpio.encode()) > 180:
        base, ext = (base, ext) if punto and len(ext) <= 8 else (limpio, "")
        limpio = base.encode()[:170].decode(errors="ignore") + (f".{ext}" if ext else "")
    return limpio or "sin nombre"


def md5_de(ruta: Path) -> str:
    h = hashlib.md5()
    with open(ruta, "rb") as f:
        while bloque := f.read(1024 * 1024):
            h.update(bloque)
    return h.hexdigest()


def destino_libre(ruta: Path, md5: str | None) -> tuple[Path, bool]:
    """(ruta a usar, si ya está descargado). No pisa archivos distintos."""
    candidato, n = ruta, 1
    while candidato.exists():
        if md5 and md5_de(candidato) == md5:
            return candidato, True
        n += 1
        candidato = ruta.with_name(f"{ruta.stem} ({n}){ruta.suffix}")
    return candidato, False


def carpeta_de_clase(clases: Path, nombre: str, archivo_id: str,
                     extension: str, md5: str | None) -> tuple[str, Path, bool]:
    m = re.search(r"clase\s*#?\s*0*(\d+)", nombre, re.IGNORECASE)
    base = f"C{int(m.group(1)):02d}" if m else f"V-{archivo_id[:8]}"
    ident, n = base, 1
    while True:
        destino = clases / ident / f"video{extension}"
        if not destino.exists():
            return ident, destino, False
        if md5 and md5_de(destino) == md5:
            return ident, destino, True
        n += 1
        ident = f"{base}-{n}"


def anotar_clase(materia: Path, ident: str, nombre: str, meta: dict,
                 url: str | None = None) -> None:
    """Deja clases.txt e info.txt como los esperan los scripts de procesamiento."""
    url = url or f"https://drive.google.com/file/d/{meta['id']}/view"
    tema = " ".join(nombre.replace("|", "-").split())
    lista = materia / rutas.CLASES_TXT
    texto = lista.read_text(encoding="utf-8") if lista.exists() else carpetas.CLASES_TXT
    if not any(l.split("|")[0].strip() == ident for l in texto.splitlines()):
        numero = re.sub(r"\D", "", ident.split("-")[0])
        unidad = f"Clase {numero}" if ident.startswith("C") else "Video"
        if texto and not texto.endswith("\n"):
            texto += "\n"
        lista.parent.mkdir(parents=True, exist_ok=True)
        lista.write_text(f"{texto}{ident} | {unidad} | {tema} | {url}\n", encoding="utf-8")
    info = materia / rutas.CLASES / ident / "info.txt"
    if not info.exists():
        ms = int((meta.get("videoMediaMetadata") or {}).get("durationMillis") or 0)
        duracion = f"{ms // 3600000}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}" if ms else ""
        info.write_text(
            f"Título:      {tema}\nDuración:    {duracion}\n"
            f"Fecha:       {(meta.get('createdTime') or '')[:10]}\nURL:         {url}\n",
            encoding="utf-8")


def barra(nombre: str, total: int):
    marca = [0]

    def avance(hecho: int):
        decima = hecho * 10 // total if total else 0
        if decima > marca[0]:
            marca[0] = decima
            log.info("  %s: %d%% (%s)", nombre, decima * 10,
                     google_drive.tamano_legible(hecho))
    return avance


def bajar_binario(drive, meta: dict, destino: Path, claves: dict, pausa: float) -> None:
    total = int(meta.get("size") or 0)
    md5 = meta.get("md5Checksum")
    parcial = destino.parent / f".{meta['id']}.{(md5 or 'x')[:8]}.part"
    hecho = parcial.stat().st_size if parcial.exists() else 0
    if shutil.disk_usage(destino.parent).free < total - hecho + MARGEN_DISCO:
        raise google_drive.ErrorDrive("No hay espacio suficiente en el disco")
    for intento in range(INTENTOS):
        try:
            if not (total and parcial.exists() and parcial.stat().st_size == total):
                drive.descargar(meta["id"], parcial, claves, barra(destino.name, total))
            tamano = parcial.stat().st_size
            if total and tamano < total:
                raise google_drive.ErrorDrive(f"Descarga incompleta: {tamano} de {total} bytes")
            if (total and tamano != total) or (md5 and md5_de(parcial) != md5):
                parcial.unlink()
                raise google_drive.ErrorDrive("El archivo bajado no coincide con el de Drive")
            parcial.replace(destino)
            return
        except google_drive.ErrorDrive as e:
            if intento == INTENTOS - 1:
                raise
            log.warning("  %s. Reintento…", e)
            time.sleep(pausa * (intento + 1))


def bajar(drive, item, materia: Path, sin_videos: bool, pausa: float = 5) -> Path | None:
    """Descarga un pendiente. Devuelve la ruta, o None si está bloqueado."""
    if item["archivo_id"]:
        archivo_id, resource_key = item["archivo_id"], None
    else:
        enlace = google_drive.archivo_del_enlace(item["enlace"])
        if not enlace:
            if google_drive.carpeta_del_enlace(item["enlace"]):
                raise Omitido("es una carpeta que el vigilante todavía no leyó")
            raise Omitido(f"todavía no sé descargar este enlace ({item['enlace_tipo']})",
                          permanente=True)
        archivo_id, resource_key = enlace
    claves = {archivo_id: resource_key} if resource_key else {}
    meta = drive.metadatos(archivo_id, claves)
    mime = meta["mimeType"]
    es_video = mime.startswith("video/")
    if es_video and sin_videos:
        raise Omitido("es un video")
    if (meta.get("capabilities") or {}).get("canDownload") is not True:
        return None

    # Para archivos de una carpeta, `titulo` es la ruta dentro de ella.
    partes = item["titulo"].split("/")[:-1] if item["archivo_id"] else []
    nombre = meta["name"]

    if es_video:
        extension = EXTENSION_VIDEO.get(mime) or Path(nombre).suffix.lower() or ".video"
        ident, destino, ya = carpeta_de_clase(
            materia / rutas.CLASES, nombre, archivo_id, extension, meta.get("md5Checksum"))
        destino.parent.mkdir(parents=True, exist_ok=True)
        if not ya:
            bajar_binario(drive, meta, destino, claves, pausa)
        anotar_clase(materia, ident, nombre, meta)
        return destino

    carpeta = (materia / rutas.PDFS).joinpath(*(nombre_archivo(p) for p in partes))
    carpeta.mkdir(parents=True, exist_ok=True)

    if mime in EXPORTAR:
        formato, extension = EXPORTAR[mime]
        if not nombre.lower().endswith(extension):
            nombre += extension
        parcial = carpeta / f".{archivo_id}.part"
        drive.exportar(meta, formato, parcial, claves)
        cabecera = b"%PDF" if extension == ".pdf" else b"PK"
        with open(parcial, "rb") as f:
            if f.read(len(cabecera)) != cabecera:
                parcial.unlink()
                raise google_drive.ErrorDrive(f"La exportación no es un archivo {extension}")
        destino, ya = destino_libre(carpeta / nombre_archivo(nombre), md5_de(parcial))
        if ya:
            parcial.unlink()
        else:
            parcial.replace(destino)
        return destino

    if mime.startswith("application/vnd.google-apps."):
        raise Omitido(f"tipo de Google sin descarga: {mime.rsplit('.', 1)[-1]}",
                      permanente=True)
    destino, ya = destino_libre(carpeta / nombre_archivo(nombre), meta.get("md5Checksum"))
    if not ya:
        bajar_binario(drive, meta, destino, claves, pausa)
    return destino


def bajar_del_campus(campus, item, materia: Path, sin_videos: bool) -> Path:
    """Un archivo subido directamente a Moodle."""
    url = item["enlace"]
    nombre = nombre_archivo(unquote(urlsplit(url).path.rsplit("/", 1)[-1]))
    mime = mimetypes.guess_type(nombre)[0] or ""
    es_video = mime.startswith("video/")
    if es_video and sin_videos:
        raise Omitido("es un video")
    partes = item["titulo"].split("/")[:-1] if item["archivo_id"] else []
    carpeta = materia / rutas.CLASES if es_video else (materia / rutas.PDFS).joinpath(
        *(nombre_archivo(p) for p in partes))
    carpeta.mkdir(parents=True, exist_ok=True)
    parcial = carpeta / f".campus-{hashlib.sha256(url.encode()).hexdigest()[:12]}.part"
    try:
        campus.descargar_archivo(url, parcial)
        if item["tamano"] and parcial.stat().st_size != item["tamano"]:
            raise moodle_api.ErrorCampus("El tamaño no coincide con el que informa el campus")
        md5 = md5_de(parcial)
        if es_video:
            extension = EXTENSION_VIDEO.get(mime) or Path(nombre).suffix.lower()
            ident, destino, ya = carpeta_de_clase(
                materia / rutas.CLASES, nombre, md5, extension, md5)
            destino.parent.mkdir(parents=True, exist_ok=True)
        else:
            destino, ya = destino_libre(carpeta / nombre, md5)
        if not ya:
            parcial.replace(destino)
        if es_video:
            anotar_clase(materia, ident, Path(nombre).stem, {"id": md5}, url)
        return destino
    finally:
        parcial.unlink(missing_ok=True)


def descargar_pendientes(db, config: dict, drive, nombre: str, ids=None,
                         sin_videos=False, simular=False, pausa: float = 5,
                         campus_adaptador=None) -> bool:
    materia = next((m for m in config["materias"] if m["nombre"] == nombre), None)
    if not materia:
        raise ValueError(f"No existe la materia {nombre!r} en materias.yaml")
    items = [n for n in cola.en_estado(db)
             if n["campus"] == materia["campus"] and n["curso_id"] == materia["curso_id"]
             and (not ids or n["id"] in ids)]
    if simular:
        for n in items:
            tamano = google_drive.tamano_legible(n["tamano"]) if n["tamano"] else "?"
            print(f"  {n['id']:>4}  {n['categoria'] or n['tipo']:<13} {tamano:>9}  {n['titulo']}")
        print(f"{len(items)} pendiente(s)")
        return True

    ruta = carpetas.carpeta_de(materia, config)
    campus = config["campus"][materia["campus"]].get("nombre", materia["campus"])
    carpetas.asegurar_carpeta(ruta, Path(config["raiz_material"]), nombre, campus, nombre)
    bien = True
    for n in items:
        try:
            log.info("%s", n["titulo"])
            if n["enlace_tipo"] == "campus_archivo":
                campus_adaptador = campus_adaptador or vigilante.crear_adaptador(
                    config["campus"][materia["campus"]])
                destino = bajar_del_campus(campus_adaptador, n, ruta, sin_videos)
            else:
                destino = bajar(drive, n, ruta, sin_videos, pausa)
            with db:
                if destino:
                    cola.marcar_descargado(db, n["id"], str(destino))
                    log.info("  ✓ %s (%s)", destino.relative_to(ruta),
                             google_drive.tamano_legible(destino.stat().st_size))
                else:
                    cola.marcar_bloqueado(db, n["id"])
                    log.warning("  descarga bloqueada por el dueño: no se baja")
        except Omitido as e:
            log.info("  se omite: %s", e)
            if e.permanente:
                with db:
                    cola.anotar_error(db, n["id"], str(e))
        except (google_drive.ErrorDrive, moodle_api.ErrorCampus, llavero.ErrorLlavero,
                OSError) as e:
            bien = False
            log.error("  %s", e)
            with db:
                cola.anotar_error(db, n["id"], str(e))
    return bien


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--materia", required=True)
    p.add_argument("--id", type=int, action="append", help="solo este pendiente (repetible)")
    p.add_argument("--sin-videos", action="store_true")
    p.add_argument("--simular", action="store_true", help="solo listar, con sus id")
    args = p.parse_args()

    rutas.registrar_en("descarga")
    try:
        candado = rutas.candado("descarga")
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.error("Ya hay otra descarga en curso")
            return 3
        db = cola.abrir(rutas.BASE_DE_DATOS)
        with rutas.registro_de_materia(args.materia):
            bien = descargar_pendientes(
                db, vigilante.cargar_config(), google_drive.Drive(), args.materia, args.id,
                args.sin_videos, args.simular)
        if not args.simular:
            aprobaciones.pedir_sin_fallar(db)
        return 0 if bien else 1
    except Exception as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
