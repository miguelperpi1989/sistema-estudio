#!/usr/bin/env python
"""Servicios automáticos de macOS (LaunchAgents).

Uso (desde ~/sistema-estudio/codigo):
  ../.venv/bin/python launchd/servicios.py instalar | estado | desinstalar

  vigilante  ciclo.py (vigilar, descargar, procesar y pedir aprobación) al iniciar
             sesión y a las 12:30 (hora de la Mac)
  noche      lo mismo a las 21:30, y además redacta con Claude lo aprobado
  reanudar   cada 30 min: sigue las reconstrucciones sin terminar
  telegram   siempre activo: manda pedidos pendientes y escucha los botones

Después de cambiar el código, repetir "instalar" reinicia todos los servicios.
"""

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rutas  # noqa: E402

AGENTES = Path.home() / "Library" / "LaunchAgents"
PREFIJO = "local.sistema-estudio."
MEDIODIA, NOCHE = (12, 30), (21, 30)
RUTAS = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def definiciones() -> dict[str, dict]:
    python = str(rutas.PYTHON)

    def hora(h_m):
        return {"Hour": h_m[0], "Minute": h_m[1]}

    def servicio(nombre: str, argumentos: list[str], **extra) -> dict:
        return {
            "Label": PREFIJO + nombre,
            "ProgramArguments": [python, *argumentos],
            "WorkingDirectory": str(rutas.CODIGO),
            # ffmpeg vive en Homebrew, que launchd no incluye en el PATH.
            "EnvironmentVariables": {"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
                                     "PATH": RUTAS},
            "RunAtLoad": True,
            "StandardOutPath": str(rutas.LOGS_SISTEMA / f"launchd-{nombre}.log"),
            "StandardErrorPath": str(rutas.LOGS_SISTEMA / f"launchd-{nombre}.log"),
            **extra,
        }

    return {
        "vigilante": servicio(
            "vigilante", [str(rutas.CODIGO / "ciclo.py"), "--esperar-red"],
            StartCalendarInterval=hora(MEDIODIA)),
        "noche": servicio(
            "noche", [str(rutas.CODIGO / "ciclo.py"), "--esperar-red", "--redactar"],
            RunAtLoad=False, StartCalendarInterval=hora(NOCHE)),
        # Sigue una reconstrucción cortada (p. ej., por el límite de uso). Sin nada
        # pendiente no hace nada.
        "reanudar": servicio(
            "reanudar", ["-m", "pipeline.redactar", "--reanudar"], StartInterval=1800),
        "telegram": servicio(
            "telegram", [str(rutas.CODIGO / "aprobaciones.py"), "--escuchar"],
            KeepAlive=True, ThrottleInterval=30),
    }


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)


def dominio() -> str:
    return f"gui/{os.getuid()}"


def quitar(nombre: str) -> None:
    etiqueta = f"{dominio()}/{PREFIJO}{nombre}"
    launchctl("bootout", etiqueta)
    for _ in range(50):          # bootout termina en segundo plano
        if launchctl("print", etiqueta).returncode != 0:
            return
        time.sleep(0.2)


def instalar() -> int:
    AGENTES.mkdir(parents=True, exist_ok=True)
    rutas.LOGS_SISTEMA.mkdir(parents=True, exist_ok=True)
    bien = True
    for nombre, definicion in definiciones().items():
        destino = AGENTES / f"{PREFIJO}{nombre}.plist"
        quitar(nombre)
        destino.write_bytes(plistlib.dumps(definicion))
        r = launchctl("bootstrap", dominio(), str(destino))
        if r.returncode != 0:
            print(f"✗ {nombre}: {r.stderr.strip()}")
            bien = False
        else:
            print(f"✓ {nombre} instalado ({destino})")
    return 0 if bien else 1


def desinstalar() -> int:
    for nombre in definiciones():
        quitar(nombre)
        (AGENTES / f"{PREFIJO}{nombre}.plist").unlink(missing_ok=True)
        print(f"{nombre}: quitado")
    return 0


def estado() -> int:
    for nombre in definiciones():
        r = launchctl("print", f"{dominio()}/{PREFIJO}{nombre}")
        if r.returncode != 0:
            print(f"{nombre}: no instalado")
            continue
        datos = {}
        for linea in r.stdout.splitlines():
            clave, igual, valor = linea.strip().partition(" = ")
            if igual and clave in ("state", "pid", "runs", "last exit code"):
                datos.setdefault(clave, valor)
        print(f"{nombre}: " + ", ".join(f"{k} = {v}" for k, v in datos.items()))
    return 0


if __name__ == "__main__":
    acciones = {"instalar": instalar, "estado": estado, "desinstalar": desinstalar}
    if len(sys.argv) != 2 or sys.argv[1] not in acciones:
        print(__doc__)
        sys.exit(2)
    sys.exit(acciones[sys.argv[1]]())
