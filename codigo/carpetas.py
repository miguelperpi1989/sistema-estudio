"""Carpetas de materia en el árbol de estudio (nunca dentro del sistema).

Uso:  ../.venv/bin/python carpetas.py "<carpeta de la materia>"
      regenera su LEEME.md y muestra lo que esté fuera de la estructura.
"""

import re
import sys
from pathlib import Path

import rutas

SUBCARPETAS = (rutas.PDFS, rutas.CLASES, rutas.APUNTES, rutas.LIBRO, rutas.ARCHIVO)

EN_LA_RAIZ = ("materia.md", "LEEME.md", ".DS_Store")
DESCRIPCIONES = {
    rutas.CATEDRA: "Lo que viene del campus: documentos (`pdfs/`), programa, cronograma, "
                   "links y `clases.txt` (la lista de clases).",
    rutas.CLASES: "Una carpeta por clase: video, audio, transcripciones y capturas.",
    rutas.APUNTES: "Apuntes por clase, con referencias a la fuente; imágenes, ejercicios, "
                   "resúmenes y anexos.",
    rutas.LIBRO: "El libro por partes: temario, fuentes, temas por unidad y figuras. En "
                 "`scripts/`, los programas propios de la materia.",
    rutas.ARCHIVO: "Versiones viejas y respaldos. No se usa para armar nada.",
}

CLASES_TXT = "# Una clase por línea: ID | Unidad | Tema | URL\n"

PLANTILLA_MATERIA = """# {nombre}

> Plantilla creada automáticamente. Completar lo marcado con (completar).

- Carrera / universidad / cuatrimestre: (completar)
- Campus y curso: {campus} · {curso}
- Bibliografía de referencia: (completar)
- Materia prima: `3_apuntes/`, `1_catedra/pdfs/`, `2_procesamiento/`
- Programa: (completar). Cronograma: (completar)
- Libros de referencia de formato: (completar)

## Notación y convenciones de la cátedra

- (completar)

## Alcance (lo que efectivamente se dio)

- (completar)

## Preferencias del estudiante

- (completar)

## Build

El armador común del sistema lee `4_libro/` y genera el libro; su último paso, fijo, es
publicarlo en Drive con `~/sistema-estudio/codigo/publicar.py <carpeta de la materia>`.
"""


def nombre_seguro(nombre: str) -> str:
    limpio = re.sub(r'[/\\:*?"<>|\x00-\x1f]+', " - ", nombre)
    limpio = " ".join(limpio.split()).strip(" .-")[:100].strip(" .-")
    return limpio or "Curso sin nombre"


def carpeta_de(materia: dict, config: dict) -> Path:
    """La carpeta declarada o, si falta, la que corresponde por campus."""
    if materia.get("carpeta"):
        return Path(materia["carpeta"]).expanduser()
    campus = config["campus"][materia["campus"]]
    base = campus.get("carpeta_base") or (
        config["cuatrimestre_actual_ugr"] if materia["campus"] == "ugr" else None)
    if not base:
        raise ValueError(f"Falta 'carpeta' para {materia['nombre']}")
    return Path(base).expanduser() / nombre_seguro(materia["nombre"])


def asegurar_carpeta(ruta: Path, raiz: Path, nombre: str, campus: str, curso: str) -> bool:
    """Crea la carpeta con su estructura si no existe. No toca carpetas existentes."""
    ruta, raiz = ruta.resolve(), raiz.expanduser().resolve()
    if raiz not in ruta.parents:
        raise ValueError(f"La carpeta {ruta} está fuera de {raiz}")
    if ruta.exists():
        if not ruta.is_dir():
            raise ValueError(f"{ruta} existe y no es una carpeta")
        return False
    if not raiz.is_dir():
        raise ValueError(f"No existe la raíz del material: {raiz}")
    for sub in SUBCARPETAS:
        (ruta / sub).mkdir(parents=True, exist_ok=True)
    (ruta / rutas.CLASES_TXT).write_text(CLASES_TXT, encoding="utf-8")
    (ruta / "materia.md").write_text(
        PLANTILLA_MATERIA.format(nombre=nombre, campus=campus, curso=curso),
        encoding="utf-8")
    escribir_leeme(ruta)
    return True


# ── LEEME.md ─────────────────────────────────────────────────────────────────

def _contenido(carpeta: Path) -> str:
    if not carpeta.is_dir():
        return "no existe"
    partes = []
    for p in sorted(carpeta.iterdir(), key=lambda p: p.name.lower()):
        if p.name.startswith("."):
            continue
        if p.is_dir():
            n = sum(1 for x in p.rglob("*")
                    if x.is_file() and not any(s.startswith(".") for s in x.relative_to(p).parts))
            partes.append(f"`{p.name}/` ({n})")
        else:
            partes.append(f"`{p.name}`")
    return ", ".join(partes) or "vacía"


def texto_leeme(ruta: Path) -> str:
    lineas = [f"# {ruta.name}: qué hay en cada carpeta", "",
              "_Generado automáticamente: lo que se edite acá se pierde._", "", "## En la raíz", ""]
    libros = sorted(p.name for p in ruta.glob("*_Libro.*") if p.suffix in (".pdf", ".md"))
    lineas.append(("- " + " y ".join(f"`{n}`" for n in libros) + ": el libro para estudiar.")
                  if libros else "- El libro para estudiar todavía no está.")
    lineas.append("- `materia.md`: la ficha de la materia.")
    for carpeta, descripcion in DESCRIPCIONES.items():
        lineas += ["", f"## `{carpeta}/`", "", descripcion, "",
                   f"Hoy: {_contenido(ruta / carpeta)}"]
    return "\n".join(lineas) + "\n"


def escribir_leeme(ruta: Path) -> bool:
    """True si cambió."""
    destino = ruta / "LEEME.md"
    texto = texto_leeme(ruta)
    if destino.is_file() and destino.read_text(encoding="utf-8") == texto:
        return False
    destino.write_text(texto, encoding="utf-8")
    return True


def fuera_de_lugar(ruta: Path) -> list[str]:
    """Lo que hay en la raíz de la materia y no es parte de la estructura."""
    def admitido(p: Path) -> bool:
        if p.is_dir():
            return p.name in rutas.CARPETAS_DE_MATERIA
        return p.name in EN_LA_RAIZ or bool(re.fullmatch(r".+_Libro\.(pdf|md)", p.name))
    return sorted(p.name + ("/" if p.is_dir() else "")
                  for p in ruta.iterdir() if not admitido(p))


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    ruta = Path(sys.argv[1]).expanduser().resolve()
    if not (ruta / "materia.md").is_file():
        print(f"{ruta} no parece una carpeta de materia (falta materia.md)")
        return 1
    escribir_leeme(ruta)
    sueltos = fuera_de_lugar(ruta)
    print("LEEME.md al día. " + (f"Fuera de la estructura: {', '.join(sueltos)}"
                                 if sueltos else "Nada fuera de la estructura."))
    return 1 if sueltos else 0


if __name__ == "__main__":
    sys.exit(main())
