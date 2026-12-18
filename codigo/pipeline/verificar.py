"""Ejecuta y comprueba el código de los libros. Paso fijo del control de calidad.

- Todo bloque ```python se ejecuta.
- En un libro con DAX, cada tema (y repaso) que usa funciones DAX tiene un script
  de pandas, 4_libro/scripts/verificacion/U<n>/verificar_<n.m>.py (o
  verificar_repaso.py), que recalcula
  cada resultado sobre los datos del ejemplo y lo compara con lo que dice el libro:
      comprobar("500", ventas["Monto"].sum())
      comprobar_fila(1, "Norte", 50, 2, precio * cantidad)

El código sale de material de terceros y de Claude, así que corre encerrado
(sandbox de macOS): sin red, sin otros programas, sin leer la carpeta personal y
escribiendo solo en una carpeta temporal.
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import rutas

PYTHON = rutas.PYTHON_VERIFICACION
SEGUNDOS = 120
LENGUAJES = ("python", "dax", "sql", "json", "text", "bash", "r", "m", "xml", "yaml", "csv")
BLOQUE = re.compile(r"^[ \t]*```([^\n`]*)\n([\s\S]*?)^[ \t]*```[ \t]*$", re.M)
DAX = re.compile(
    r"(?<![\w.])(SUMX?|AVERAGEX?|MIN|MAX|CALCULATE|COUNT(?:A|BLANK|ROWS|X)?|DISTINCTCOUNT(?:NOBLANK)?|"
    r"DIVIDE|IF|IFERROR|AND|OR|NOT|IS(?:BLANK|NUMBER|TEXT|ERROR)|CONCATENATE|REPLACE|LEFT|RIGHT|"
    r"UPPER|LOWER|DATE|HOUR|NOW|WEEKDAY|YEAR)\(")

# Lo que ven los scripts: comparar un resultado escrito en el libro con el calculado.
ARNES = r'''
import math, re, datetime
HECHAS = []

def _numero(escrito):
    t = escrito.strip().replace("%", "").replace(" ", "").replace(" ", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    return float(t), (len(t.split(".")[1]) if "." in t else 0)

def _coincide(escrito, valor):
    if hasattr(valor, "item"):
        valor = valor.item()
    if isinstance(valor, str) and escrito == valor:
        return True
    limpio = escrito.strip().strip('"“”')
    vacio = limpio.lower() in ("(en blanco)", "en blanco", "blanco")
    nulo = valor is None or type(valor).__name__ in ("NAType", "NaTType") or (
        isinstance(valor, float) and math.isnan(valor))
    if vacio or nulo:
        return vacio and nulo
    if isinstance(valor, bool):
        return limpio.upper() == ("VERDADERO" if valor else "FALSO")
    if isinstance(valor, (datetime.date, datetime.datetime)):
        return limpio == valor.strftime("%d/%m/%Y")
    if isinstance(valor, (int, float)):
        if math.isinf(valor):
            return limpio.lower() in ("infinito", "-infinito", "∞", "-∞")
        numero, decimales = _numero(limpio)
        return abs(numero - valor) <= 0.5 * 10 ** -decimales + 1e-9
    return limpio == str(valor)

def comprobar(escrito, calculado):
    """`escrito` es el resultado tal como figura en el libro."""
    assert isinstance(escrito, str) and escrito, "comprobar() recibe el texto del libro"
    assert escrito in TEXTO, f"«{escrito}» no figura en el texto"
    assert _coincide(escrito, calculado), (
        f"el libro dice «{escrito}» y el cálculo da {calculado!r}")
    HECHAS.append(escrito)

def _escrito(celda):
    if hasattr(celda, "item"):
        celda = celda.item()
    if celda is None or type(celda).__name__ == "NAType" or (
            isinstance(celda, float) and math.isnan(celda)):
        return "(en blanco)"
    if isinstance(celda, bool):
        return "VERDADERO" if celda else "FALSO"
    if isinstance(celda, float) and celda.is_integer():
        return str(int(celda))
    return str(celda)

def comprobar_fila(*celdas):
    """Una fila de tabla armada con los valores calculados tiene que estar en el libro."""
    fila = "| " + " | ".join(_escrito(c) for c in celdas) + " |"
    assert fila in TEXTO, f"el libro no tiene la fila calculada: {fila}"
    HECHAS.append(fila)

def sin_resultados(motivo):
    """Para código que no muestra ningún resultado que se pueda recalcular."""
    assert motivo.strip()
    HECHAS.append(None)
'''


class ErrorVerificacion(Exception):
    pass


def _perfil(trabajo: Path) -> str:
    entorno = PYTHON.parent.parent.resolve()
    interprete = PYTHON.resolve()
    instalacion = interprete.parents[4]          # …/Cellar/python@3.12/<versión>
    texto = lambda p: str(p).replace("\\", "\\\\").replace('"', '\\"')
    return f'''(version 1)
(allow default)
(deny network*)
(deny mach-lookup)
(deny process-exec*)
(allow process-exec* (subpath "{texto(instalacion)}") (subpath "{texto(entorno)}"))
(deny process-fork)
(deny file-write*)
(allow file-write* (subpath "{texto(trabajo)}") (literal "/dev/null"))
(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/Library/Keychains")
      (subpath "/private/var/folders") (subpath "/private/tmp"))
(allow file-read-data (subpath "{texto(entorno)}") (subpath "{texto(trabajo)}"))
'''


def ejecutar(codigo: str, texto: str = "", exigir: bool = False) -> None:
    """Corre `codigo` encerrado. Con `exigir`, tiene que haber comprobado algo."""
    if not PYTHON.exists():
        raise ErrorVerificacion(
            "Falta el entorno de verificación: python3.12 -m venv .venv-verificacion && "
            ".venv-verificacion/bin/pip install -r config/requirements-verificacion.txt")
    with tempfile.TemporaryDirectory() as tmp:
        trabajo = Path(tmp).resolve()
        final = ('\nassert HECHAS, "el script no comprobó ningún resultado"\n' if exigir else "")
        programa = (f"TEXTO = {texto!r}\n{ARNES}\n"
                    f"exec(compile({codigo!r}, 'codigo', 'exec'), globals())\n{final}")
        (trabajo / "programa.py").write_text(programa, encoding="utf-8")
        entorno = {"HOME": str(trabajo), "TMPDIR": str(trabajo), "MPLCONFIGDIR": str(trabajo),
                   "MPLBACKEND": "Agg", "PATH": "", "LANG": "es_AR.UTF-8"}
        try:
            r = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", _perfil(trabajo), str(PYTHON), "-I", "-B",
                 str(trabajo / "programa.py")], cwd=trabajo, env=entorno,
                capture_output=True, text=True, timeout=SEGUNDOS)
        except subprocess.TimeoutExpired:
            raise ErrorVerificacion(f"superó los {SEGUNDOS} s") from None
        if r.returncode != 0:
            lineas = [l for l in r.stderr.strip().split("\n") if l.strip()]
            donde = next((l.strip() for l in reversed(lineas) if '"codigo"' in l), "")
            final_ = lineas[-1] if lineas else f"terminó con código {r.returncode}"
            raise ErrorVerificacion(f"{final_} {donde}".strip()[:300])


def bloques(texto: str) -> list[tuple[str, str]]:
    """[(lenguaje, código)] de cada bloque cercado."""
    return [(m[1].strip().lower(), m[2]) for m in BLOQUE.finditer(texto)]


def usa_dax(texto: str) -> bool:
    cercados = [c for l, c in bloques(texto) if l == "dax"]
    en_linea = re.findall(r"`([^`\n]+)`", BLOQUE.sub("", texto))
    return bool(cercados) or any(DAX.search(c) for c in en_linea)


def nombre_script(md: Path) -> str:
    return "verificar_repaso.py" if md.name == "repaso.md" else (
        f"verificar_{md.name.split('-')[0]}.py")


def ruta_script(md: Path) -> Path:
    """Dónde va el script que verifica `md` (que está en 4_libro/U<n>/)."""
    libro = md.parent.parent
    return libro.parent / rutas.VERIFICACION / md.parent.name / nombre_script(md)


def problemas(base: Path, archivos: list[Path]) -> list[str]:
    """Lo que falla al ejecutar y recalcular `archivos` (temas, glosarios y repasos)."""
    textos = {p: p.read_text(encoding="utf-8") for p in archivos}
    libro_dax = any(l == "dax" for t in textos.values() for l, _ in bloques(t))
    fallas = []
    for md, texto in textos.items():
        donde = f"{md.parent.name}/{md.name}"
        propios = bloques(texto)
        if sueltos := [l for l, _ in propios if l not in LENGUAJES]:
            fallas.append(f"{donde}: {len(sueltos)} bloque(s) de código sin lenguaje; "
                          "empezalos con ```dax, ```python, etc.")
            continue
        python = [c for l, c in propios if l == "python"]
        script = ruta_script(md)
        necesita = libro_dax and md.name != "resumen.md" and usa_dax(texto)
        if necesita and not script.is_file():
            fallas.append(f"{donde}: falta {rutas.VERIFICACION}/{md.parent.name}/{script.name}, que recalcule "
                          "con pandas sus resultados")
            continue
        if not python and not script.is_file():
            continue
        previo = script.read_text(encoding="utf-8") if script.is_file() else ""
        try:
            ejecutar("\n".join([previo, *python]), texto, exigir=script.is_file())
        except ErrorVerificacion as e:
            fallas.append(f"{donde} ({'script ' + script.name if previo else 'código'}): {e}")
    return fallas


def main() -> int:
    if len(sys.argv) != 2:
        print("Uso: python -m pipeline.verificar \"<carpeta de la materia>\"")
        return 2
    base = Path(sys.argv[1]).expanduser().resolve()
    archivos = sorted((base / rutas.LIBRO).glob("U*/*.md"))
    fallas = problemas(base, archivos)
    scripts = len(list((base / rutas.VERIFICACION).glob("U*/verificar_*.py")))
    print("\n".join(fallas) if fallas else f"Código verificado ({scripts} scripts)")
    return 1 if fallas else 0


if __name__ == "__main__":
    sys.exit(main())
