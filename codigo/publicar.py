"""Entrega en Google Drive: novedades.md y los libros de estudio.

Uso (lo llama el build de cada materia):  publicar.py <carpeta de la materia>
Copia <Algo>_Libro.pdf, <Algo>_Libro.md y las figuras que usa el .md a
Estudio/<carpeta de la materia>/ (el `destino` de materias.yaml), relee cada copia
y espera a que la app de Drive informe que terminó de subirla.
"""

import filecmp
import glob
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import yaml

import rutas
from adaptadores import google_drive

ETIQUETAS_ENLACE = {
    "youtube": "YouTube", "pdf": "PDF", "google_drive": "Google Drive",
    "web": "web", "campus": "página del campus", "sin_resolver": "sin resolver",
}


def descripcion_tipo(n) -> str:
    if n["archivo_id"]:  # archivo dentro de una carpeta de Drive
        tamano = f" · {google_drive.tamano_legible(n['tamano'])}" if n["tamano"] else ""
        bloqueo = " · requiere autorización" if n["estado"] == "requiere_autorizacion" else ""
        return (f"{n['categoria']}{tamano} · en la carpeta "
                f"«{_en_linea(n['carpeta'])}»{bloqueo}")
    etiqueta = ETIQUETAS_ENLACE.get(n["enlace_tipo"])
    return f"{n['tipo']} · {etiqueta}" if etiqueta else n["tipo"]


def _en_linea(texto: str) -> str:
    """Un texto del campus no debe romper el formato del archivo."""
    return " ".join((texto or "").split()).replace("[", "(").replace("]", ")")


def texto_novedades(novedades, nombres_campus: dict) -> str:
    lineas = ["# Novedades", "",
              "_Archivo generado automáticamente: lo que se edite acá se pierde._", ""]
    if not novedades:
        lineas.append("Todavía no hay novedades.")
    dia = grupo = None
    for n in novedades:  # de la más reciente a la más antigua
        fecha = n["detectado_en"][:10]
        if fecha != dia:
            dia, grupo = fecha, None
            lineas += [f"## {fecha}", ""]
        actual = (n["campus"], n["materia"])
        if actual != grupo:
            if grupo:
                lineas.append("")
            grupo = actual
            lineas += [f"### {nombres_campus.get(n['campus'], n['campus'])} · "
                       f"{_en_linea(n['materia'])}", ""]
        enlace = n["enlace"] or n["url_campus"]
        titulo = _en_linea(n["titulo"])
        if enlace:
            enlace = enlace.replace(" ", "%20").replace(")", "%29")
            titulo = f"[{titulo}]({enlace})"
        seccion = f" — {_en_linea(n['seccion'])}" if n["seccion"] else ""
        lineas.append(f"- **{n['clase']}** · {titulo} ({descripcion_tipo(n)}){seccion}")
    return "\n".join(lineas).rstrip() + "\n"


# ── Destino ──────────────────────────────────────────────────────────────────

ESPERA_SUBIDA = 180          # segundos que se espera a que Drive termine de subir
PAUSA_SUBIDA = 5


def carpeta_destino(config: dict) -> Path:
    """La carpeta `destino` de materias.yaml, con el * resuelto."""
    patron = os.path.expanduser(config["destino"])
    if "*" not in patron:
        return Path(patron)
    # Se busca la carpeta que contiene a la de entrega: esta puede no existir aún.
    madre, nombre = os.path.split(patron.rstrip("/"))
    halladas = sorted(glob.glob(madre))
    if len(halladas) != 1:
        raise OSError(f"Se esperaba una sola carpeta {madre} y hay {len(halladas)} "
                      "(¿Google Drive está abierto y con la sesión iniciada?)")
    return Path(halladas[0]) / nombre


def _exigir_drive(carpeta: Path) -> None:
    if not carpeta.parent.is_dir():
        raise OSError(f"No se encuentra la carpeta de Drive {carpeta.parent}")


def escribir_novedades(carpeta: Path, texto: str) -> Path:
    carpeta = carpeta.expanduser()
    _exigir_drive(carpeta)
    carpeta.mkdir(exist_ok=True)
    destino = carpeta / "novedades.md"
    if destino.is_file() and destino.read_text(encoding="utf-8") == texto:
        return destino               # sin cambios: no se vuelve a subir
    temporal = carpeta / ".novedades.md.tmp"
    temporal.write_text(texto, encoding="utf-8")
    os.replace(temporal, destino)
    if destino.read_text(encoding="utf-8") != texto:
        raise OSError(f"{destino.name} no quedó bien escrito en {carpeta}")
    return destino


# ── Sincronización ───────────────────────────────────────────────────────────

def estado_de_subida(ruta: Path) -> bool | None:
    """True: subido. False: todavía no. None: no se puede saber.

    Usa `fileproviderctl evaluate`, una herramienta de diagnóstico de macOS: si su
    salida cambia, el resultado es None, nunca un "subido" supuesto."""
    try:
        r = subprocess.run(["/usr/bin/fileproviderctl", "evaluate", str(ruta)],
                           capture_output=True, text=True, timeout=30)
        tamano = ruta.stat().st_size
    except (OSError, subprocess.SubprocessError):
        return None
    campos = dict(re.findall(r"^\s*(isUploaded|isUploading|documentSize) = (\d+);",
                             r.stdout, re.MULTILINE))
    if r.returncode or len(campos) != 3:
        return None
    return (campos["isUploaded"], campos["isUploading"],
            int(campos["documentSize"])) == ("1", "0", tamano)


def esperar_subida(archivos: list[Path], espera: float = ESPERA_SUBIDA,
                   consultar=estado_de_subida) -> tuple[str, list[Path]]:
    """("subido" | "pendiente" | "sin_comprobar", archivos sin confirmar)."""
    limite = time.monotonic() + espera
    faltan = list(archivos)
    while True:
        estados = {}
        for archivo in faltan:
            estados[archivo] = consultar(archivo)
            if estados[archivo] is None:      # no tiene sentido seguir esperando
                return "sin_comprobar", faltan
        faltan = [a for a in faltan if not estados[a]]
        if not faltan:
            return "subido", []
        if time.monotonic() >= limite:
            return "pendiente", faltan
        time.sleep(PAUSA_SUBIDA)


# ── Libros ───────────────────────────────────────────────────────────────────

@dataclass
class Entrega:
    carpeta: Path
    archivos: list[Path]
    subida: str                 # subido | pendiente | sin_comprobar
    faltan: list[Path]

    def resumen(self) -> str:
        if self.subida == "subido":
            return "PDF en Drive (subida confirmada)"
        if self.subida == "pendiente":
            return (f"PDF copiado a la carpeta de Drive, pero {len(self.faltan)} de "
                    f"{len(self.archivos)} archivos todavía no terminaron de subir")
        return "PDF copiado a la carpeta de Drive; no se pudo comprobar si se subió"


def _copiar(origen: Path, destino: Path) -> None:
    """Copia completa o nada, para que Drive no sincronice archivos a medias.
    Después la relee: tiene que ser idéntica al original."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporal = destino.with_name(f".{destino.name}.tmp")
    shutil.copyfile(origen, temporal)
    os.replace(temporal, destino)
    if not destino.is_file() or not filecmp.cmp(origen, destino, shallow=False):
        raise OSError(f"{destino.name} no quedó bien copiado en {destino.parent}")


def publicar_libro(materia: Path, entrega: Path) -> Entrega:
    materia, entrega = materia.resolve(), entrega.expanduser()
    _exigir_drive(entrega)
    libros = sorted(materia.glob("*_Libro.pdf"))
    if len(libros) != 1:
        raise OSError(f"Se esperaba un solo *_Libro.pdf en {materia} y hay {len(libros)}")
    pdf, md = libros[0], libros[0].with_suffix(".md")
    if not md.is_file():
        raise OSError(f"Falta {md.name}")

    # Las figuras van con la misma ruta relativa, así el .md se ve completo.
    figuras = []
    for ruta in re.findall(r"!\[[^\n]*?\]\(([^)\s]+)\)", md.read_text(encoding="utf-8")):
        if "://" in ruta:
            continue
        figura = (materia / unquote(ruta)).resolve()
        if materia not in figura.parents or not figura.is_file():
            raise OSError(f"{md.name} usa una figura que no está en la materia: {ruta}")
        if figura not in figuras:
            figuras.append(figura)

    destino = entrega / materia.name
    copiados = []
    for origen in [*figuras, pdf, md]:
        copia = destino / origen.relative_to(materia)
        _copiar(origen, copia)
        copiados.append(copia)
    # Las figuras que el libro dejó de usar no quedan en Drive.
    for vieja in (destino / rutas.FIG).glob("*"):
        if vieja.suffix.lower() in (".png", ".jpg", ".jpeg", ".svg") and vieja not in copiados:
            vieja.unlink()
    return Entrega(destino, copiados, *esperar_subida(copiados))


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    config = yaml.safe_load(rutas.CONFIG.read_text(encoding="utf-8"))
    try:
        entrega = publicar_libro(Path(sys.argv[1]), carpeta_destino(config))
    except OSError as e:
        print(f"No se pudo publicar en Drive: {e}", file=sys.stderr)
        return 1
    print(f"Drive: {len(entrega.archivos)} archivos en {entrega.carpeta}")
    print(entrega.resumen())
    return 0


if __name__ == "__main__":
    sys.exit(main())
