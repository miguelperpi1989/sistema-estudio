"""Llama a Claude Code sin interfaz (`claude -p`) con la sesión del usuario.

El material de los cursos es contenido de terceros, así que Claude corre acotado:
modo restringido (sin comandos ni web, sin ajustes ni complementos del usuario,
archivos solo dentro de la carpeta de trabajo), sin servidores MCP y solo con
herramientas de lectura y edición.
"""

import json
import os
import pwd
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

HERRAMIENTAS = "Read,Glob,Grep,Edit,Write"
RUTAS = f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

LIMITE = re.compile(r"usage limit|hit your .{0,20}limit|rate.?limit|limit (will )?resets?|"
                    r"out of (extra )?usage|overloaded", re.I)
SESION = re.compile(r"/login|not logged in|authentication|oauth|invalid api key|"
                    r"\b401\b|credentials", re.I)


@dataclass
class Resultado:
    ok: bool
    texto: str = ""
    motivo: str = ""             # limite | sesion | tiempo | error
    denegados: list = field(default_factory=list)


def entorno() -> dict:
    """Entorno mínimo: sin ANTHROPIC_API_KEY (cobraría por API) ni restos de otra sesión."""
    usuario = pwd.getpwuid(os.getuid()).pw_name
    return {"HOME": str(Path.home()), "PATH": RUTAS, "USER": usuario, "LOGNAME": usuario,
            "LANG": "es_AR.UTF-8", "TMPDIR": os.environ.get("TMPDIR", "/tmp")}


def clasificar(texto: str) -> str:
    if LIMITE.search(texto):
        return "limite"
    return "sesion" if SESION.search(texto) else "error"


def interpretar(salida: str, error: str, codigo: int) -> Resultado:
    try:
        datos = json.loads(salida)
        if isinstance(datos, list):
            datos = next(d for d in reversed(datos) if d.get("type") == "result")
        texto = str(datos.get("result") or datos.get("subtype") or "")
    except (ValueError, StopIteration, AttributeError):
        texto = (error or salida).strip()[-600:] or f"claude terminó con código {codigo}"
        return Resultado(False, texto, clasificar(texto))
    denegados = datos.get("permission_denials") or []
    if codigo == 0 and not datos.get("is_error") and datos.get("subtype") == "success":
        return Resultado(True, texto, denegados=denegados)
    return Resultado(False, texto[-600:], clasificar(f"{texto}\n{error}"), denegados)


def ejecutar(pedido: str, carpeta: Path, modelo: str = "sonnet",
             minutos: float = 45) -> Resultado:
    claude = shutil.which("claude", path=RUTAS)
    if not claude:
        return Resultado(False, "No se encontró el comando claude", "error")
    orden = [claude, "-p", "--restricted", "--strict-mcp-config", "--disable-slash-commands",
             "--no-session-persistence", "--tools", HERRAMIENTAS,
             "--permission-mode", "acceptEdits", "--permission-prompts", "none",
             "--model", modelo, "--output-format", "json"]
    try:
        r = subprocess.run(orden, input=pedido, cwd=carpeta, env=entorno(),
                           capture_output=True, text=True, timeout=minutos * 60)
    except subprocess.TimeoutExpired:
        return Resultado(False, f"Superó los {minutos:g} minutos", "tiempo")
    except OSError as e:
        return Resultado(False, str(e), "error")
    return interpretar(r.stdout, r.stderr, r.returncode)
