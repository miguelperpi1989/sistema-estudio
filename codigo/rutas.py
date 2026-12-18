"""Dónde está cada cosa: en el motor y dentro de la carpeta de una materia.

Es el único lugar donde se definen nombres de carpetas.
"""

import contextlib
import logging
import re
from pathlib import Path

# ── Motor ────────────────────────────────────────────────────────────────────

CODIGO = Path(__file__).resolve().parent
MOTOR = CODIGO.parent
CONFIG = MOTOR / "config" / "materias.yaml"
ESTADO = MOTOR / "estado"
BASE_DE_DATOS = ESTADO / "estado.sqlite"
CANDADOS = ESTADO / "locks"
LOGS = MOTOR / "logs"
LOGS_SISTEMA = LOGS / "_sistema"
PYTHON = MOTOR / ".venv" / "bin" / "python"
PYTHON_VERIFICACION = MOTOR / ".venv-verificacion" / "bin" / "python"

# ── Materia (relativas a su carpeta) ─────────────────────────────────────────

CATEDRA = "1_catedra"
PDFS = "1_catedra/pdfs"
CLASES_TXT = "1_catedra/clases.txt"
CLASES = "2_procesamiento"
MATERIAL = "2_procesamiento/_material"     # documentos convertidos para la redacción
APUNTES = "3_apuntes"
LIBRO = "4_libro"
FIG = "4_libro/fig"
VERIFICACION = "4_libro/scripts/verificacion"
REDACCION = "4_libro/.redaccion"
ARCHIVO = "_archivo"
ANTERIOR = "_archivo/libro_anterior"

CARPETAS_DE_MATERIA = (CATEDRA, CLASES, APUNTES, LIBRO, ARCHIVO)

# ── Registros ────────────────────────────────────────────────────────────────

_FORMATO = "%(asctime)s %(levelname)s %(message)s"
_proceso: str | None = None


def candado(nombre: str):
    CANDADOS.mkdir(parents=True, exist_ok=True)
    return open(CANDADOS / f"{nombre}.lock", "w")


def registrar_en(proceso: str) -> None:
    """Salida a la pantalla y a logs/_sistema/<proceso>.log."""
    global _proceso
    _proceso = proceso
    LOGS_SISTEMA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format=_FORMATO,
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(LOGS_SISTEMA / f"{proceso}.log", encoding="utf-8")])


@contextlib.contextmanager
def registro_de_materia(materia: str):
    """Lo que se registre adentro va además a logs/<materia>/<proceso>.log.

    Sin `registrar_en` (en las pruebas) no escribe nada."""
    if not _proceso:
        yield
        return
    carpeta = LOGS / (re.sub(r'[/\\:*?"<>|\x00-\x1f]+', "-", materia).strip(" .-") or "materia")
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = logging.FileHandler(carpeta / f"{_proceso}.log", encoding="utf-8", delay=True)
    destino.setFormatter(logging.Formatter(_FORMATO))
    logging.getLogger().addHandler(destino)
    try:
        yield
    finally:
        logging.getLogger().removeHandler(destino)
        destino.close()
