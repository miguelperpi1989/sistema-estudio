#!/usr/bin/env python
"""Una pasada completa: vigilar → descargar → procesar → pedir aprobación.

Uso:  ciclo.py [--esperar-red] [--redactar]

Corre solo al iniciar sesión, a las 12:30 y a las 21:30. Únicamente la corrida de
las 21:30 lleva --redactar: es la única que usa Claude, y solo para lo aprobado.
Cada paso es un proceso aparte: si uno falla, los demás siguen.
"""

import argparse
import fcntl
import logging
import subprocess
import sys

import aprobaciones
import carpetas
import cola
import resumen
import rutas
import salud
import telegram_bot
import vigilante

log = logging.getLogger("ciclo")

OCUPADO = 3                      # el paso ya está corriendo (a mano, por ejemplo)
LIMITES = {"vigilar": 15 * 60, "descargar": 3 * 3600, "procesar": 6 * 3600,
           "redactar": 5 * 3600}


def correr(paso: str, *argumentos: str) -> int:
    try:
        return subprocess.run([sys.executable, *argumentos], cwd=rutas.CODIGO,
                              timeout=LIMITES[paso]).returncode
    except subprocess.TimeoutExpired:
        log.error("%s: superó el tiempo máximo y se cortó", paso)
        return 1


def pendientes(db, materia: dict, estado: str) -> list:
    return [n for n in cola.en_estado(db, estado)
            if (n["campus"], n["curso_id"]) == (materia["campus"], materia["curso_id"])]


def anotar_paso(db, paso: str, materia: dict, estado: str, ok: bool) -> None:
    errores = [] if ok else [n["error"] for n in pendientes(db, materia, estado) if n["error"]]
    with db:
        salud.registrar(db, f"{paso}:{materia['nombre']}",
                        f"{paso} el material de {materia['nombre']}", ok,
                        errores[0] if errores else f"Detalle en logs/{materia['nombre']}/")


def revisar_estructura(db, config: dict) -> None:
    """Pone al día cada LEEME.md y avisa si algo quedó fuera de la estructura."""
    for m in config["materias"]:
        try:
            ruta = carpetas.carpeta_de(m, config)
            if not ruta.is_dir():
                continue
            carpetas.escribir_leeme(ruta)
            sueltos = carpetas.fuera_de_lugar(ruta)
        except (OSError, ValueError) as e:
            log.error("%s: no se pudo revisar su carpeta: %s", m["nombre"], e)
            continue
        if sueltos:
            log.warning("%s: fuera de la estructura: %s", m["nombre"], ", ".join(sueltos))
            with db:
                cola.agregar_aviso(
                    db, f"sueltos:{m['nombre']}:{'|'.join(sueltos)}",
                    f"{m['nombre']}: hay cosas fuera de la estructura de carpetas: "
                    f"{', '.join(sueltos)}. No toqué nada.")


def ciclo(db, config: dict, esperar_red: bool = False, redactar: bool = False,
          correr=correr, enviar=telegram_bot.enviar,
          pedir=aprobaciones.pedir_sin_fallar) -> bool:
    argumentos = ["vigilante.py"] + (["--esperar-red"] if esperar_red else [])
    # Aunque la detección falle en parte, se sigue con lo que ya estaba pendiente.
    # El vigilante anota él mismo qué campus o carpeta falló.
    bien = correr("vigilar", *argumentos) in (0, OCUPADO)

    activas = [m for m in config["materias"] if m.get("activo")]
    pasos = (("descargar", "pipeline.descarga", "detectado"),
             ("procesar", "pipeline.procesar", "descargado"))
    # Primero todas las descargas: son rápidas al lado del procesamiento.
    for paso, modulo, estado in pasos:
        for m in activas:
            if not any(paso == "descargar" or aprobaciones.es_video(n)
                       for n in pendientes(db, m, estado)):
                continue
            log.info("%s: %s", paso, m["nombre"])
            codigo = correr(paso, "-m", modulo, "--materia", m["nombre"])
            if codigo != OCUPADO:
                anotar_paso(db, paso, m, estado, codigo == 0)
                bien = bien and codigo == 0

    pedir(db)
    if redactar:                 # anota por materia sus fallos y avisos
        codigo = correr("redactar", "-m", "pipeline.redactar")
        bien = bien and codigo in (0, OCUPADO)
    revisar_estructura(db, config)
    resumen.anotar_si_toca(db)
    vigilante.avisar(db, config, enviar)
    return bien


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--esperar-red", action="store_true")
    p.add_argument("--redactar", action="store_true")
    args = p.parse_args()

    rutas.registrar_en("ciclo")
    try:
        candado = rutas.candado("ciclo")
        try:
            # La corrida de la noche espera a que termine la anterior; las otras no.
            fcntl.flock(candado, fcntl.LOCK_EX | (0 if args.redactar else fcntl.LOCK_NB))
        except BlockingIOError:
            log.info("Ya hay un ciclo en curso")
            return 0
        log.info("Inicio del ciclo%s", " (con redacción)" if args.redactar else "")
        bien = ciclo(cola.abrir(rutas.BASE_DE_DATOS), vigilante.cargar_config(),
                     args.esperar_red, args.redactar)
        log.info("Fin del ciclo%s", "" if bien else " (con errores)")
        return 0 if bien else 1
    except Exception as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
