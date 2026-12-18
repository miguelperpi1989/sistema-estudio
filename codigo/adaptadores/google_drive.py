"""Lee carpetas públicas de Google Drive con una API key.

El vigilante solo pide metadatos (nombre, tipo, tamaño, fecha); las descargas
las pide pipeline/descarga.py. La clave viaja en un encabezado, así no aparece
en direcciones ni en errores, y no se reenvía a otros servidores.
"""

import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, urljoin, urlsplit

import requests

import llavero

SERVICIO_GOOGLE = "sistema-estudio-google"
CUENTA = "drive_api_key"
API = "https://www.googleapis.com/drive/v3"
TIPO_CARPETA = "application/vnd.google-apps.folder"
TIPO_ATAJO = "application/vnd.google-apps.shortcut"
CAMPOS = ("id,name,mimeType,size,modifiedTime,md5Checksum,resourceKey,"
          "shortcutDetails,capabilities(canDownload)")
PROFUNDIDAD = 5
INTENTOS = 3

EXTENSIONES = {
    "video": "mp4 mkv mov avi webm m4v wmv",
    "audio": "mp3 m4a wav ogg",
    "PDF": "pdf",
    "presentación": "ppt pptx odp key",
    "documento": "doc docx odt txt md rtf",
    "planilla": "xls xlsx xlsm csv ods",
    "Power BI": "pbix pbit",
    "comprimido": "zip rar 7z gz",
    "imagen": "png jpg jpeg gif svg webp",
}
TIPOS_GOOGLE = {
    "application/vnd.google-apps.document": "documento de Google",
    "application/vnd.google-apps.presentation": "presentación de Google",
    "application/vnd.google-apps.spreadsheet": "planilla de Google",
}


class ErrorDrive(Exception):
    def __init__(self, mensaje: str, motivo: str = ""):
        super().__init__(mensaje)
        self.motivo = motivo     # código de Google, p. ej. exportSizeLimitExceeded


@dataclass
class Archivo:
    id: str
    nombre: str
    ruta: str                    # subcarpetas dentro de la carpeta enlazada + nombre
    mime: str
    tamano: int | None           # los archivos nativos de Google pueden no informarlo
    modificado: str | None       # ISO 8601
    md5: str | None = None
    descargable: bool | None = None

    @property
    def huella(self) -> str:
        """Cambia si cambia el contenido (o el nombre)."""
        return f"{self.ruta}|{self.md5 or self.modificado}"

    @property
    def enlace(self) -> str:
        return f"https://drive.google.com/file/d/{self.id}/view"

    enlace_tipo = "google_drive"

    @property
    def categoria(self) -> str:
        return categoria(self.nombre, self.mime)


def categoria(nombre: str, mime: str) -> str:
    if mime in TIPOS_GOOGLE:
        return TIPOS_GOOGLE[mime]
    extension = PurePosixPath(nombre).suffix.lower().lstrip(".")
    for tipo, lista in EXTENSIONES.items():
        if extension in lista.split():
            return tipo
    if mime.startswith(("video/", "audio/", "image/")):
        return {"video": "video", "audio": "audio", "image": "imagen"}[mime.split("/")[0]]
    if mime == "application/pdf":
        return "PDF"
    return "otro"


def tamano_legible(n: int | None) -> str:
    if n is None:
        return "sin tamaño"
    for unidad in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unidad}"
        n /= 1024
    return f"{n:.2f} GB"


def archivo_del_enlace(url: str | None) -> tuple[str, str | None] | None:
    """(id de archivo, resourcekey) si el enlace apunta a un archivo de Drive."""
    if not url:
        return None
    p = urlsplit(url)
    if (p.hostname or "").lower() not in ("drive.google.com", "docs.google.com"):
        return None
    consulta = dict(parse_qsl(p.query))
    partes = [x for x in p.path.split("/") if x]
    archivo = None
    if "d" in partes[:-1]:
        archivo = partes[partes.index("d") + 1]
    elif partes and partes[-1] in ("open", "uc"):
        archivo = consulta.get("id")
    if not archivo or not archivo.replace("-", "").replace("_", "").isalnum():
        return None
    return archivo, consulta.get("resourcekey")


def carpeta_del_enlace(url: str | None) -> tuple[str, str | None] | None:
    """(id de carpeta, resourcekey) si el enlace apunta a una carpeta de Drive."""
    if not url:
        return None
    p = urlsplit(url)
    if (p.hostname or "").lower() != "drive.google.com":
        return None
    consulta = dict(parse_qsl(p.query))
    partes = [x for x in p.path.split("/") if x]
    carpeta = None
    if "folders" in partes[:-1]:
        carpeta = partes[partes.index("folders") + 1]
    elif partes and partes[-1] in ("folderview", "embeddedfolderview"):
        carpeta = consulta.get("id")
    if not carpeta or not carpeta.replace("-", "").replace("_", "").isalnum():
        return None
    return carpeta, consulta.get("resourcekey")


class Drive:
    def __init__(self, clave: str | None = None, pausa: float = 0.2):
        self._clave = clave
        self.pausa = pausa
        self.sesion = requests.Session()

    def _encabezados(self, claves: dict) -> dict:
        if not self._clave:
            self._clave = llavero.leer(SERVICIO_GOOGLE, CUENTA)
        if not self._clave:
            raise ErrorDrive("Falta la API key de Drive. Corré en la Terminal: "
                             "cd ~/sistema-estudio/codigo && ../.venv/bin/python configurar_credenciales.py drive")
        encabezados = {"X-goog-api-key": self._clave}
        if claves:  # enlaces compartidos antiguos
            encabezados["X-Goog-Drive-Resource-Keys"] = ",".join(
                f"{i}/{k}" for i, k in claves.items())
        return encabezados

    def _error(self, estado: int, cuerpo) -> ErrorDrive:
        error = (cuerpo or {}).get("error") or {}
        motivo = next((e.get("reason", "") for e in error.get("errors") or []), "")
        texto = f"Drive: {estado} {error.get('message', '')}".strip()
        return ErrorDrive(texto.replace(self._clave or "\0", "***"), motivo)

    def _pedir(self, ruta: str, params: dict, claves: dict) -> dict:
        encabezados = self._encabezados(claves)
        ultimo = ErrorDrive("Drive: sin respuesta")
        for intento in range(INTENTOS):
            time.sleep(self.pausa + 3 * intento)
            try:
                r = self.sesion.get(f"{API}{ruta}", params=params,
                                    headers=encabezados, timeout=30)
                cuerpo = r.json()
            except (requests.RequestException, ValueError) as e:
                ultimo = ErrorDrive(f"Drive: fallo de red ({type(e).__name__})")
                continue
            if r.status_code == 200:
                return cuerpo
            ultimo = self._error(r.status_code, cuerpo)
            if r.status_code != 429 and r.status_code < 500:
                break
        raise ultimo

    # ── Contenido ────────────────────────────────────────────────────────────

    def metadatos(self, archivo_id: str, claves: dict | None = None) -> dict:
        campos = ("id,name,mimeType,size,md5Checksum,modifiedTime,createdTime,"
                  "capabilities(canDownload),videoMediaMetadata(durationMillis),exportLinks")
        return self._pedir(f"/files/{archivo_id}",
                           {"fields": campos, "supportsAllDrives": "true"}, claves or {})

    def _abrir(self, url: str, params: dict | None, encabezados: dict, extra: dict):
        """Respuesta en flujo. En las redirecciones no se reenvía la clave."""
        for _ in range(6):
            r = self.sesion.get(url, params=params, headers={**encabezados, **extra},
                                stream=True, timeout=120, allow_redirects=False)
            if not r.is_redirect:
                return r
            url, params, encabezados = urljoin(url, r.headers["Location"]), None, {}
            r.close()
        raise ErrorDrive("Drive: demasiadas redirecciones")

    def _volcar(self, r, destino: Path, modo: str, avance=None) -> None:
        with r, open(destino, modo) as f:
            escrito = f.tell()
            for bloque in r.iter_content(chunk_size=1024 * 1024):
                f.write(bloque)
                escrito += len(bloque)
                if avance:
                    avance(escrito)

    def _fallo(self, r) -> ErrorDrive:
        with r:
            try:
                cuerpo = r.json()
            except (requests.RequestException, ValueError):
                cuerpo = None
        return self._error(r.status_code, cuerpo)

    def descargar(self, archivo_id: str, parcial: Path, claves: dict | None = None,
                  avance=None) -> None:
        """Baja un archivo a `parcial`; si ya hay una parte, continúa desde ahí."""
        hecho = parcial.stat().st_size if parcial.exists() else 0
        extra = {"Range": f"bytes={hecho}-"} if hecho else {}
        try:
            r = self._abrir(f"{API}/files/{archivo_id}",
                            {"alt": "media", "supportsAllDrives": "true"},
                            self._encabezados(claves or {}), extra)
            if r.status_code not in (200, 206):
                raise self._fallo(r)
            self._volcar(r, parcial, "ab" if r.status_code == 206 else "wb", avance)
        except requests.RequestException as e:
            raise ErrorDrive(f"Drive: se cortó la descarga ({type(e).__name__})") from None

    def exportar(self, meta: dict, mime: str, parcial: Path,
                 claves: dict | None = None) -> None:
        """Convierte un archivo nativo de Google (presentación, documento…)."""
        try:
            r = self._abrir(f"{API}/files/{meta['id']}/export", {"mimeType": mime},
                            self._encabezados(claves or {}), {})
            if r.status_code != 200:
                error = self._fallo(r)
                enlace = (meta.get("exportLinks") or {}).get(mime)
                # La API corta en 10 MB; Drive ofrece un enlace de exportación propio.
                if error.motivo != "exportSizeLimitExceeded" or not enlace:
                    raise error
                r = self._abrir(enlace, None, {}, {})
                if r.status_code != 200 or mime not in r.headers.get("Content-Type", ""):
                    r.close()
                    raise ErrorDrive(f"Drive: no se pudo exportar (HTTP {r.status_code})")
            self._volcar(r, parcial, "wb")
        except requests.RequestException as e:
            raise ErrorDrive(f"Drive: se cortó la descarga ({type(e).__name__})") from None

    def listar_carpeta(self, carpeta_id: str, resource_key: str | None = None) -> list[Archivo]:
        """Todos los archivos de la carpeta y sus subcarpetas."""
        claves = {carpeta_id: resource_key} if resource_key else {}
        # Sin permiso, el listado puede volver vacío: primero se comprueba el acceso.
        self._pedir(f"/files/{carpeta_id}",
                    {"fields": "id", "supportsAllDrives": "true"}, claves)
        archivos: dict[str, Archivo] = {}
        self._recorrer(carpeta_id, "", claves, set(), archivos, 0)
        return sorted(archivos.values(), key=lambda a: a.ruta.lower())

    def _recorrer(self, carpeta_id, prefijo, claves, vistas, archivos, nivel):
        vistas.add(carpeta_id)
        pagina = None
        while True:
            params = {
                "q": f"'{carpeta_id}' in parents and trashed = false",
                "fields": f"nextPageToken,incompleteSearch,files({CAMPOS})",
                "pageSize": 1000, "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if pagina:
                params["pageToken"] = pagina
            r = self._pedir("/files", params, claves)
            for f in r.get("files", []):
                f = self._destino(f, claves)
                if f.get("resourceKey"):
                    claves[f["id"]] = f["resourceKey"]
                ruta = prefijo + f["name"]
                if f["mimeType"] == TIPO_CARPETA:
                    if f["id"] not in vistas:
                        if nivel >= PROFUNDIDAD:
                            raise ErrorDrive(f"Demasiadas subcarpetas en {ruta}")
                        self._recorrer(f["id"], ruta + "/", claves, vistas,
                                       archivos, nivel + 1)
                    continue
                archivos[f["id"]] = Archivo(
                    id=f["id"], nombre=f["name"], ruta=ruta, mime=f["mimeType"],
                    tamano=int(f["size"]) if f.get("size") is not None else None,
                    modificado=f.get("modifiedTime"), md5=f.get("md5Checksum"),
                    descargable=(f.get("capabilities") or {}).get("canDownload"))
            pagina = r.get("nextPageToken")
            if not pagina:
                return

    def _destino(self, f: dict, claves: dict) -> dict:
        """Un acceso directo se reemplaza por el archivo al que apunta."""
        if f.get("mimeType") != TIPO_ATAJO:
            return f
        d = f.get("shortcutDetails") or {}
        if not d.get("targetId"):
            return f
        if d.get("targetResourceKey"):
            claves[d["targetId"]] = d["targetResourceKey"]
        try:
            destino = self._pedir(f"/files/{d['targetId']}",
                                  {"fields": CAMPOS, "supportsAllDrives": "true"}, claves)
        except ErrorDrive:
            return f  # destino privado: queda anotado el acceso directo
        return {**destino, "name": f["name"]}
