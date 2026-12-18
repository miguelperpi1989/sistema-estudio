"""Acceso a un Moodle con la API de la app oficial (servicio moodle_mobile_app).

El vigilante lee listados y metadatos; pipeline/descarga.py baja los archivos
subidos directamente al campus.
"""

import hashlib
import html
import json
import mimetypes
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import requests

import llavero
from adaptadores import google_drive

SERVICIO = "moodle_mobile_app"
AGENTE = "sistema-estudio/0.1"
INTENTOS = 3
HOSTS_YOUTUBE = {"youtube.com", "youtu.be", "youtube-nocookie.com"}
HOSTS_DRIVE = {"drive.google.com", "docs.google.com"}


class ErrorCampus(Exception):
    pass


class ErrorCredenciales(ErrorCampus):
    pass


@dataclass
class ArchivoCampus:
    """Un archivo de un módulo con varios (carpetas). Misma forma que los de Drive."""
    id: str
    ruta: str
    mime: str
    tamano: int | None
    modificado: str | None
    enlace: str
    descargable: bool = True
    enlace_tipo: str = "campus_archivo"

    @property
    def huella(self) -> str:
        return f"{self.ruta}|{self.tamano}|{self.modificado}"

    @property
    def categoria(self) -> str:
        return google_drive.categoria(self.ruta.rsplit("/", 1)[-1], self.mime)


def _archivos(contenidos: list) -> list[ArchivoCampus]:
    resultado = []
    for c in contenidos:
        if c.get("type") != "file" or not c.get("fileurl"):
            continue
        url = sin_token(c["fileurl"])
        nombre = c.get("filename") or unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        ruta = f"{(c.get('filepath') or '/').strip('/')}/{nombre}".lstrip("/")
        fecha = c.get("timemodified")
        resultado.append(ArchivoCampus(
            id=f"campus:{ruta}", ruta=ruta,
            mime=c.get("mimetype") or mimetypes.guess_type(nombre)[0] or "",
            tamano=c.get("filesize"),
            modificado=datetime.fromtimestamp(fecha, timezone.utc).isoformat() if fecha else None,
            enlace=url))
    return resultado


@dataclass
class Modulo:
    id: int
    titulo: str
    seccion: str
    tipo: str                    # url, resource, page, folder, forum, assign...
    modificado: int | None       # época Unix, si Moodle la informa
    huella: str                  # cambia si cambia el contenido
    url_campus: str | None = None
    url_externa: str | None = None   # destino declarado de un recurso URL
    archivo: str | None = None       # fileurl del primer archivo (resource)
    archivos: tuple = ()             # ArchivoCampus subidos directamente


# ── Enlaces ──────────────────────────────────────────────────────────────────

def _host(url: str) -> str:
    h = (urlsplit(url).hostname or "").lower()
    return re.sub(r"^(www|m)\.", "", h)


def clasificar(url: str, content_type: str = "") -> str | None:
    """'youtube', 'pdf', 'google_drive' o None si no se reconoce."""
    host = _host(url)
    if host in HOSTS_YOUTUBE:
        return "youtube"
    if urlsplit(url).path.lower().endswith(".pdf") or "application/pdf" in content_type.lower():
        return "pdf"
    if host in HOSTS_DRIVE:
        return "google_drive"
    return None


def sin_token(url: str) -> str:
    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if k not in ("token", "forcedownload")]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), p.fragment))


class _TextoYEnlaces(HTMLParser):
    """Texto y destinos de un HTML; ignora atributos que cambian en cada carga."""

    def __init__(self):
        super().__init__()
        self.partes: list[str] = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("href", "src") and v:
                self.partes.append(sin_token(v))

    def handle_data(self, data):
        if data.strip():
            self.partes.append(" ".join(data.split()))


def _normalizar_html(texto: str) -> str:
    p = _TextoYEnlaces()
    p.feed(texto or "")
    p.close()
    return " ".join(p.partes)


# ── Adaptador ────────────────────────────────────────────────────────────────

class MoodleAPI:
    def __init__(self, url: str, credencial: str, pausa: float = 1.0):
        self.url = url.rstrip("/")
        self.credencial = credencial
        self.pausa = pausa
        self.sesion = requests.Session()
        self.sesion.headers["User-Agent"] = AGENTE
        self._token: str | None = None
        self._userid: int | None = None

    # Los errores no incluyen datos enviados (contraseña o token).
    def _post(self, ruta: str, datos: dict):
        ultimo = ""
        for intento in range(INTENTOS):
            if intento:
                time.sleep(5 * intento)
            try:
                r = self.sesion.post(f"{self.url}{ruta}", data=datos, timeout=60,
                                     allow_redirects=False)
                if r.status_code != 200:
                    ultimo = f"HTTP {r.status_code}"
                    if r.status_code < 500:
                        break
                    continue
                return r.json()
            except requests.RequestException as e:
                ultimo = type(e).__name__
            except ValueError:
                ultimo = "respuesta que no es JSON"
        raise ErrorCampus(f"{ruta}: {ultimo}")

    def iniciar_sesion(self) -> None:
        """Pide un token nuevo con usuario y contraseña. Un solo intento si son malos."""
        r = self._post("/login/token.php", {
            "username": llavero.exigir(self.credencial, "usuario"),
            "password": llavero.exigir(self.credencial, "password"),
            "service": SERVICIO,
        })
        if not r.get("token"):
            codigo = r.get("errorcode", "")
            mensaje = f"No se pudo entrar: {r.get('error', 'sin detalle')} ({codigo})"
            if codigo == "invalidlogin":
                raise ErrorCredenciales(mensaje)
            raise ErrorCampus(mensaje)
        self._token = r["token"]
        llavero.guardar(self.credencial, "token", self._token)

    def llamar(self, funcion: str, reintentar_sesion: bool = True, **params):
        if not self._token:
            self._token = llavero.leer(self.credencial, "token")
        if not self._token:
            self.iniciar_sesion()
        r = self._post("/webservice/rest/server.php", {
            "wstoken": self._token, "wsfunction": funcion,
            "moodlewsrestformat": "json", **params,
        })
        if isinstance(r, dict) and "exception" in r:
            if r.get("errorcode") == "invalidtoken" and reintentar_sesion:
                self.iniciar_sesion()
                return self.llamar(funcion, reintentar_sesion=False, **params)
            raise ErrorCampus(f"{funcion}: {r.get('message')} ({r.get('errorcode')})")
        return r

    def descargar_archivo(self, url: str, parcial: Path, reintentar_sesion: bool = True):
        """Baja un archivo del campus. El token viaja en el cuerpo y solo al campus."""
        p = urlsplit(url)
        base = urlsplit(self.url)
        if (p.scheme, p.netloc) != (base.scheme, base.netloc) or "/pluginfile.php/" not in p.path:
            raise ErrorCampus("El enlace no es un archivo de este campus")
        if "/webservice/pluginfile.php/" not in p.path:
            url = urlunsplit(p._replace(
                path=p.path.replace("/pluginfile.php/", "/webservice/pluginfile.php/", 1)))
        if not self._token:
            self._token = llavero.leer(self.credencial, "token")
        if not self._token:
            self.iniciar_sesion()
        try:
            with self.sesion.post(url, data={"token": self._token}, stream=True,
                                  timeout=120, allow_redirects=False) as r:
                if r.status_code != 200:
                    raise ErrorCampus(f"El campus respondió HTTP {r.status_code} al bajar")
                es_json = "application/json" in r.headers.get("Content-Type", "")
                if es_json and not p.path.lower().endswith(".json"):
                    codigo = (r.json() or {}).get("errorcode", "")
                    if codigo == "invalidtoken" and reintentar_sesion:
                        self.iniciar_sesion()
                        return self.descargar_archivo(url, parcial, reintentar_sesion=False)
                    raise ErrorCampus(f"El campus no entregó el archivo ({codigo})")
                escrito = 0
                with open(parcial, "wb") as f:
                    for bloque in r.iter_content(chunk_size=1024 * 1024):
                        f.write(bloque)
                        escrito += len(bloque)
                esperado = r.headers.get("Content-Length")
                if (esperado and not r.headers.get("Content-Encoding")
                        and escrito != int(esperado)):
                    raise ErrorCampus("La descarga del campus quedó incompleta")
        except (requests.RequestException, ValueError) as e:
            raise ErrorCampus(f"Falló la descarga del campus ({type(e).__name__})") from None

    def listar_cursos(self) -> list[dict]:
        if self._userid is None:
            self._userid = self.llamar("core_webservice_get_site_info")["userid"]
        cursos = self.llamar("core_enrol_get_users_courses", userid=self._userid)
        return [{
            "id": c["id"],
            "nombre": html.unescape(c.get("fullname", "")).strip(),
            "nombre_corto": html.unescape(c.get("shortname", "")).strip(),
            "oculto": bool(c.get("hidden")) or c.get("visible", 1) == 0,
            "inicio": c.get("startdate") or None,
            "fin": c.get("enddate") or None,
        } for c in cursos]

    def listar_modulos(self, curso_id: int) -> list[Modulo]:
        time.sleep(self.pausa)
        secciones = self.llamar("core_course_get_contents", courseid=curso_id)
        modulos = []
        for s in secciones:
            seccion = html.unescape(s.get("name", "")).strip()
            for m in s.get("modules", []):
                # Un módulo todavía no disponible se registra recién cuando se abre.
                if m.get("uservisible") is False:
                    continue
                modulos.append(self._modulo(m, seccion))
        return modulos

    def _modulo(self, m: dict, seccion: str) -> Modulo:
        tipo = m.get("modname", "")
        titulo = html.unescape(m.get("name", "")).strip()
        contenidos = m.get("contents") or []

        fechas = [c.get(k) or 0 for c in contenidos
                  for k in ("timecreated", "timemodified")]
        fechas.append((m.get("contentsinfo") or {}).get("lastmodified") or 0)

        firma = {
            "titulo": titulo,
            "tipo": tipo,
            "descripcion": _normalizar_html(m.get("description", "")),
            "contenidos": sorted(
                [c.get("type"), c.get("filename"), c.get("filepath"),
                 c.get("filesize"), c.get("timemodified"),
                 sin_token(c.get("fileurl") or ""), c.get("content")]
                for c in contenidos
            ) if contenidos else [],
        }
        huella = hashlib.sha256(
            json.dumps(firma, sort_keys=True, ensure_ascii=False, default=str).encode()
        ).hexdigest()

        externa = archivo = None
        archivos = tuple(_archivos(contenidos)) if tipo in ("resource", "folder") else ()
        if tipo == "url":
            externa = next((c.get("fileurl") for c in contenidos
                            if c.get("type") == "url" and c.get("fileurl")), None)
        else:
            archivo = next((sin_token(c["fileurl"]) for c in contenidos
                            if c.get("type") == "file" and c.get("fileurl")), None)

        return Modulo(
            id=m["id"], titulo=titulo, seccion=seccion, tipo=tipo,
            modificado=max(fechas) or None, huella=huella,
            url_campus=m.get("url"), url_externa=externa, archivo=archivo,
            archivos=archivos,
        )

    def resolver_enlace(self, modulo: Modulo, indice: dict[int, Modulo]) -> tuple[str | None, str | None]:
        """Destino de un recurso URL o de un archivo subido al campus: (enlace, tipo).

        Tipos: youtube, pdf, google_drive, web, campus, campus_archivo,
        campus_carpeta (varios archivos), sin_resolver.
        `indice` son los módulos del mismo curso, para seguir los enlaces internos.
        """
        if modulo.archivos:
            if modulo.tipo == "resource" and len(modulo.archivos) == 1:
                return modulo.archivos[0].enlace, "campus_archivo"
            return None, "campus_carpeta"
        if modulo.tipo != "url":
            return None, None
        if not modulo.url_externa:
            return None, "sin_resolver"
        url, vistos = modulo.url_externa, {modulo.id}

        # Enlaces a otra página del mismo campus: se resuelven con el índice.
        while _host(url) == _host(self.url):
            p = urlsplit(url)
            ids = dict(parse_qsl(p.query)).get("id", "")
            destino = indice.get(int(ids)) if (
                re.search(r"/mod/\w+/view\.php$", p.path) and ids.isdigit()) else None
            if destino and destino.id not in vistos:
                vistos.add(destino.id)
                if destino.tipo == "url" and destino.url_externa:
                    url = destino.url_externa
                    continue
                if destino.archivo:
                    return destino.archivo, "campus_archivo"
            return sin_token(url), clasificar(url) or "campus"

        return self._seguir_redirecciones(url)

    def _seguir_redirecciones(self, url: str) -> tuple[str, str]:
        """Sigue redirecciones externas leyendo solo encabezados. Sin token ni cookies."""
        for _ in range(6):
            tipo = clasificar(url)
            if tipo:
                return url, tipo
            if urlsplit(url).scheme not in ("http", "https"):
                return url, "web"
            try:
                with requests.get(url, stream=True, allow_redirects=False, timeout=20,
                                  headers={"User-Agent": AGENTE}) as r:
                    if r.is_redirect:
                        url = urljoin(url, r.headers["Location"])
                        continue
                    if r.status_code == 429 or r.status_code >= 500:
                        return url, "sin_resolver"
                    return url, clasificar(url, r.headers.get("Content-Type", "")) or "web"
            except requests.RequestException:
                return url, "sin_resolver"
        return url, "sin_resolver"
