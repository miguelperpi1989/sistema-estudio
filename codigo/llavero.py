"""Secretos en el Llavero de macOS, mediante el comando `security`.

Los valores se guardan en base64: `security ... -w` devuelve hexadecimal cuando
hay caracteres no ASCII (por ejemplo, una ñ) y así se evita la ambigüedad.
Al guardar, el secreto viaja por la entrada estándar, no por los argumentos
del proceso.
"""

import base64
import subprocess

SECURITY = "/usr/bin/security"

SERVICIO_TELEGRAM = "sistema-estudio-telegram"


class ErrorLlavero(Exception):
    pass


def _validar(nombre: str) -> str:
    if not nombre or any(c in nombre for c in '"\\\n\r'):
        raise ErrorLlavero(f"Nombre de llavero no válido: {nombre!r}")
    return nombre


def guardar(servicio: str, cuenta: str, valor: str) -> None:
    dato = base64.b64encode(valor.encode("utf-8"))
    hexa = dato.hex()
    orden = (
        f'add-generic-password -U -s "{_validar(servicio)}" '
        f'-a "{_validar(cuenta)}" -X {hexa}\n'
    )
    subprocess.run([SECURITY, "-i"], input=orden, text=True, capture_output=True)
    # `security -i` no siempre informa fallos con el código de salida: se relee.
    if leer(servicio, cuenta) != valor:
        raise ErrorLlavero(f"No se pudo guardar {servicio}/{cuenta} en el Llavero")


def leer(servicio: str, cuenta: str) -> str | None:
    r = subprocess.run(
        [SECURITY, "find-generic-password", "-s", _validar(servicio),
         "-a", _validar(cuenta), "-w"],
        text=True, capture_output=True,
    )
    if r.returncode == 44:  # no existe
        return None
    if r.returncode != 0:
        raise ErrorLlavero(
            f"No se pudo leer {servicio}/{cuenta} del Llavero (código {r.returncode}). "
            "¿Está desbloqueado?"
        )
    try:
        return base64.b64decode(r.stdout.strip(), validate=True).decode("utf-8")
    except ValueError:
        raise ErrorLlavero(
            f"{servicio}/{cuenta} tiene un formato inesperado: "
            "volvé a correr configurar_credenciales.py"
        ) from None


def exigir(servicio: str, cuenta: str) -> str:
    valor = leer(servicio, cuenta)
    if not valor:
        raise ErrorLlavero(
            f"Falta {servicio}/{cuenta} en el Llavero. "
            "Corré en la Terminal: cd ~/sistema-estudio/codigo && ../.venv/bin/python configurar_credenciales.py"
        )
    return valor


def borrar(servicio: str, cuenta: str) -> None:
    subprocess.run(
        [SECURITY, "delete-generic-password", "-s", _validar(servicio),
         "-a", _validar(cuenta)],
        capture_output=True,
    )
