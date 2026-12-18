"""Etapa 4: procesa localmente los videos descargados. No usa Claude.

Uso (desde ~/sistema-estudio):
  ../.venv/bin/python -m pipeline.procesar --materia "Data Analytics" --clase C01
  ../.venv/bin/python -m pipeline.procesar --materia "Data Analytics"    # todas las pendientes

Genera en <materia>/2_procesamiento/<ID>/: audio.wav, transcripcion.txt y .srt, capturas/,
transcripcion_limpia.md, secciones.md y capturas_utiles.txt.
Si se corta, al repetir el comando sigue desde el paso que faltaba.
"""

import argparse
import fcntl
import logging
import sys
import time
from pathlib import Path

import aprobaciones
import carpetas
import cola
import rutas
import vigilante
from pipeline import texto, video

log = logging.getLogger("procesar")


def clases_descargadas(db, materia: dict, ruta: Path, solo: str | None) -> list[tuple]:
    """(id de la clase, video, ids en la cola). Con `solo`, aunque ya esté procesada."""
    estados = ("descargado", "procesado_local") if solo else ("descargado",)
    clases: dict[str, tuple[Path, list[int]]] = {}
    for estado in estados:
        for n in cola.en_estado(db, estado):
            if (n["campus"], n["curso_id"]) != (materia["campus"], materia["curso_id"]):
                continue
            archivo = Path(n["ruta_local"] or "")
            if archivo.stem != "video" or archivo.parent.parent != ruta / rutas.CLASES:
                continue
            ident = archivo.parent.name
            if not solo or ident == solo:
                clases.setdefault(ident, (archivo, []))[1].append(n["id"])
    return [(ident, *datos) for ident, datos in sorted(clases.items())]


def procesar_clase(carpeta: Path, archivo: Path, materia: str) -> None:
    if not archivo.exists() and not (carpeta / "capturas.done").exists():
        raise video.ErrorProceso(f"Falta el video {archivo}")
    pasos = [
        ("audio y transcripción", lambda: None if video.listo(
            carpeta / "transcripcion.txt", carpeta / "transcripcion.srt")
            else video.transcribir(carpeta, video.extraer_audio(carpeta, archivo))),
        ("capturas", lambda: video.capturar(carpeta, archivo)),
        ("limpieza", lambda: texto.limpiar(carpeta, materia)),
        ("secciones", lambda: texto.secciones(carpeta, materia)),
        ("capturas útiles", lambda: texto.clasificar_capturas(carpeta, materia)),
    ]
    for nombre, paso in pasos:
        inicio = time.time()
        paso()
        log.info("  %s: %.1f min", nombre, (time.time() - inicio) / 60)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--materia", required=True)
    p.add_argument("--clase", help="solo esta clase (ej: C01)")
    args = p.parse_args()

    rutas.registrar_en("procesar")
    try:
        candado = rutas.candado("procesar")
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.error("Ya hay otro procesamiento en curso")
            return 3
        config = vigilante.cargar_config()
        materia = next((m for m in config["materias"] if m["nombre"] == args.materia), None)
        if not materia:
            raise ValueError(f"No existe la materia {args.materia!r} en materias.yaml")
        db = cola.abrir(rutas.BASE_DE_DATOS)
        ruta = carpetas.carpeta_de(materia, config)
        clases = clases_descargadas(db, materia, ruta, args.clase)
        if not clases:
            log.info("No hay videos descargados para procesar")
            return 1 if args.clase else 0
        texto.comprobar_ollama()
        bien = True
        for ident, archivo, ids in clases:
            log.info("%s · %s", args.materia, ident)
            try:
                with rutas.registro_de_materia(args.materia):
                    procesar_clase(ruta / rutas.CLASES / ident, archivo, args.materia)
                with db:
                    for i in ids:
                        cola.marcar_procesado(db, i)
                log.info("%s · %s: procesada", args.materia, ident)
            except Exception as e:
                bien = False
                log.error("%s · %s: %s", args.materia, ident, e)
                with db:
                    for i in ids:
                        cola.anotar_error(db, i, str(e))
        aprobaciones.pedir_sin_fallar(db)
        return 0 if bien else 1
    except Exception as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
