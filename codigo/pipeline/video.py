"""De un video a audio, transcripción y capturas. Todo local.

Adaptado de procesar.py de Cálculo. Cada paso se saltea si ya está hecho y
escribe su resultado recién al terminar, así que se puede cortar y repetir.
"""

import json
import logging
import shutil
import subprocess
import tempfile
from itertools import groupby
from pathlib import Path

log = logging.getLogger("procesar")

MODELO_WHISPER = "mlx-community/whisper-large-v3-turbo"
INTERVALO_S = 5          # segundos entre fotogramas muestreados
UMBRAL_HASH = 8          # distancia de phash a partir de la cual hubo un cambio
REPETICIONES = 3         # tantas frases cortas iguales seguidas son relleno


class ErrorProceso(Exception):
    pass


def hms(segundos: float) -> str:
    s = int(segundos)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def escribir(destino: Path, texto: str) -> None:
    """Escritura completa o nada."""
    parcial = destino.with_name(f".{destino.name}.tmp")
    parcial.write_text(texto, encoding="utf-8")
    parcial.replace(destino)


def listo(*rutas: Path) -> bool:
    return all(r.exists() and r.stat().st_size > 0 for r in rutas)


def _ffmpeg(*args: str) -> None:
    r = subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", *args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise ErrorProceso(f"ffmpeg: {r.stderr.strip()[-300:]}")


def duracion(video: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(video)], capture_output=True, text=True)
    try:
        return float(json.loads(r.stdout)["format"]["duration"])
    except (ValueError, KeyError):
        raise ErrorProceso(f"No se pudo leer la duración de {video.name}") from None


def extraer_audio(clase: Path, video: Path) -> Path:
    destino = clase / "audio.wav"
    if listo(destino):
        log.info("  [audio] ya existe")
        return destino
    parcial = clase / ".audio.parcial.wav"
    _ffmpeg("-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(parcial))
    parcial.replace(destino)
    log.info("  [audio] listo (%.0f MB)", destino.stat().st_size / 1e6)
    return destino


def sin_relleno(segmentos: list[dict]) -> list[dict]:
    """Quita las frases cortas repetidas en serie que Whisper inventa en los silencios."""
    resultado = []
    for texto, grupo in groupby(segmentos, key=lambda s: s["text"].strip().lower()):
        grupo = list(grupo)
        if texto and not (len(grupo) >= REPETICIONES and len(texto.split()) <= 3):
            resultado += grupo
    return resultado


def formatear_transcripcion(segmentos: list[dict]) -> tuple[str, str]:
    """(transcripcion.txt, transcripcion.srt)"""
    def srt(s: float) -> str:
        return f"{hms(s)},{int(s % 1 * 1000):03d}"

    segmentos = sin_relleno([s for s in segmentos if s["text"].strip()])
    txt = "".join(f"[{hms(s['start'])}] {s['text'].strip()}\n" for s in segmentos)
    subs = "".join(
        f"{i}\n{srt(s['start'])} --> {srt(s['end'])}\n{s['text'].strip()}\n\n"
        for i, s in enumerate(segmentos, 1))
    return txt, subs


def transcribir(clase: Path, audio: Path) -> None:
    txt, subs = clase / "transcripcion.txt", clase / "transcripcion.srt"
    if listo(txt, subs):
        log.info("  [transcripcion] ya existe")
        return
    log.info("  [transcripcion] con %s…", MODELO_WHISPER)
    import mlx_whisper

    # Sin arrastrar el texto anterior: en clases largas evita frases repetidas en bucle.
    r = mlx_whisper.transcribe(str(audio), path_or_hf_repo=MODELO_WHISPER,
                               language="es", word_timestamps=False,
                               condition_on_previous_text=False)
    texto, srt = formatear_transcripcion(r.get("segments", []))
    if not texto:
        raise ErrorProceso("La transcripción salió vacía")
    escribir(subs, srt)
    escribir(txt, texto)
    log.info("  [transcripcion] listo (%d palabras)", len(r.get("text", "").split()))


def capturar(clase: Path, video: Path) -> None:
    """Guarda el último fotograma de cada pantalla, justo antes de que cambie."""
    destino, hecho = clase / "capturas", clase / "capturas.done"
    if hecho.exists():
        log.info("  [capturas] ya hechas")
        return
    import imagehash
    from PIL import Image

    if destino.exists():
        shutil.rmtree(destino)   # restos de una corrida cortada
    destino.mkdir()
    with tempfile.TemporaryDirectory(dir=clase) as tmp:
        # Una sola pasada: mucho más rápido que buscar cada fotograma por separado.
        _ffmpeg("-i", str(video), "-an",
                "-vf", f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{INTERVALO_S})'",
                "-fps_mode", "vfr", "-q:v", "2", str(Path(tmp) / "%06d.jpg"))
        cuadros = sorted(Path(tmp).glob("*.jpg"))
        if not cuadros:
            raise ErrorProceso("No se pudo extraer ningún fotograma")
        previo = hash_previo = None
        guardadas = 0
        for i, cuadro in enumerate(cuadros):
            with Image.open(cuadro) as img:
                h = imagehash.phash(img)
            if hash_previo is not None and hash_previo - h > UMBRAL_HASH:
                shutil.copy(previo[1], destino / f"{hms(previo[0]).replace(':', '-')}.jpg")
                guardadas += 1
            previo, hash_previo = (i * INTERVALO_S, cuadro), h
        shutil.copy(previo[1], destino / f"{hms(previo[0]).replace(':', '-')}.jpg")
        guardadas += 1
    hecho.touch()
    log.info("  [capturas] %d guardadas de %d fotogramas", guardadas, len(cuadros))
