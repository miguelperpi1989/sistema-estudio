"""Estado del sistema en SQLite: qué se vio, qué es novedad y qué falta avisar."""

import sqlite3
from datetime import datetime
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT);

-- Cursos en los que está inscripto el usuario.
CREATE TABLE IF NOT EXISTS cursos (
    campus TEXT, curso_id INTEGER, nombre TEXT,
    registrado_en TEXT,          -- primera lectura de sus módulos (línea de base)
    PRIMARY KEY (campus, curso_id)
);

CREATE TABLE IF NOT EXISTS modulos (
    campus TEXT, curso_id INTEGER, modulo_id INTEGER,
    titulo TEXT, seccion TEXT, tipo TEXT, modificado INTEGER, huella TEXT,
    url_campus TEXT, enlace TEXT, enlace_tipo TEXT,
    primera_vez TEXT, ultima_vez TEXT,
    PRIMARY KEY (campus, curso_id, modulo_id)
);

CREATE TABLE IF NOT EXISTS novedades (
    id INTEGER PRIMARY KEY,
    campus TEXT, curso_id INTEGER, modulo_id INTEGER, materia TEXT,
    clase TEXT,                  -- nuevo | modificado | existente (sin aviso)
    titulo TEXT, seccion TEXT, tipo TEXT, enlace TEXT, enlace_tipo TEXT,
    url_campus TEXT, detectado_en TEXT,
    -- detectado = pendiente de descarga; descargado; requiere_autorizacion = el dueño no permite
    -- descargarlo; expandido = carpeta ya desglosada en archivos;
    -- reemplazado = hay una versión más nueva; informativo = se avisa y nada más
    -- (foros, tareas, etiquetas);
    -- excluido = consignas y guías, que no se redactan;
    -- no_disponible = se sabe que no se va a poder bajar: definitivo, no se avisa más.
    -- El resto, en el PLAN.
    estado TEXT NOT NULL DEFAULT 'detectado',
    avisado_en TEXT,             -- enviado por Telegram
    archivo_id TEXT,             -- archivo de Drive; vacío si es el módulo entero
    categoria TEXT, tamano INTEGER, modificado TEXT,
    carpeta TEXT,                -- título del módulo que enlaza la carpeta
    ruta_local TEXT,             -- dónde quedó al descargarlo
    error TEXT,                  -- último fallo; se reintenta
    aprobacion_id INTEGER,       -- pedido de aprobación que lo incluye
    procesado_en TEXT, redactado_en TEXT
);

-- Fallos seguidos de cada parte del sistema.
CREATE TABLE IF NOT EXISTS salud (
    clave TEXT PRIMARY KEY, fallos INTEGER, desde TEXT, detalle TEXT, avisado INTEGER
);

-- Un mensaje con botones Sí / No / Más tarde.
CREATE TABLE IF NOT EXISTS aprobaciones (
    id INTEGER PRIMARY KEY, token TEXT UNIQUE, materia TEXT,
    estado TEXT NOT NULL DEFAULT 'pendiente',  -- pendiente|mas_tarde|aprobado|rechazado
    creado_en TEXT, enviado_en TEXT, mensaje_id INTEGER,
    recordar_en TEXT, respondido_en TEXT
);

-- Carpetas de Drive enlazadas desde un módulo.
CREATE TABLE IF NOT EXISTS carpetas_drive (
    campus TEXT, curso_id INTEGER, modulo_id INTEGER, carpeta_id TEXT,
    avisar INTEGER NOT NULL,     -- 1: apareció después de la línea de base
    leida_en TEXT,               -- primera lectura correcta
    PRIMARY KEY (campus, curso_id, modulo_id, carpeta_id)
);

CREATE TABLE IF NOT EXISTS archivos_drive (
    campus TEXT, curso_id INTEGER, modulo_id INTEGER, carpeta_id TEXT,
    archivo_id TEXT, ruta TEXT, categoria TEXT, tamano INTEGER, modificado TEXT,
    huella TEXT, primera_vez TEXT, ultima_vez TEXT,
    descargable INTEGER,         -- 0: descarga deshabilitada por el dueño
    enlace TEXT, enlace_tipo TEXT,
    PRIMARY KEY (campus, curso_id, modulo_id, carpeta_id, archivo_id)
);

-- Avisos que no son material nuevo (carpeta creada, curso nuevo).
CREATE TABLE IF NOT EXISTS avisos (
    id INTEGER PRIMARY KEY, clave TEXT UNIQUE, texto TEXT,
    creado_en TEXT, enviado_en TEXT
);
"""


TIPOS_MATERIAL = ("url", "resource", "folder", "page")   # lo que se descarga


def ahora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def abrir(ruta: Path) -> sqlite3.Connection:
    db = sqlite3.connect(ruta, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(ESQUEMA)
    _migrar(db)
    return db


def _migrar(db) -> None:
    columnas = {r["name"] for r in db.execute("PRAGMA table_info(novedades)")}
    with db:
        for nombre, tipo in (("archivo_id", "TEXT"), ("categoria", "TEXT"),
                             ("tamano", "INTEGER"), ("modificado", "TEXT"),
                             ("carpeta", "TEXT"), ("ruta_local", "TEXT"),
                             ("error", "TEXT"), ("aprobacion_id", "INTEGER"),
                             ("procesado_en", "TEXT"), ("redactado_en", "TEXT")):
            if nombre not in columnas:
                db.execute(f"ALTER TABLE novedades ADD COLUMN {nombre} {tipo}")
        de_archivos = {r["name"] for r in db.execute("PRAGMA table_info(archivos_drive)")}
        for nombre, tipo in (("descargable", "INTEGER"), ("enlace", "TEXT"),
                             ("enlace_tipo", "TEXT")):
            if nombre not in de_archivos:
                db.execute(f"ALTER TABLE archivos_drive ADD COLUMN {nombre} {tipo}")
        db.execute("UPDATE novedades SET estado='requiere_autorizacion' "
                   "WHERE estado='bloqueado'")


# ── Cursos ───────────────────────────────────────────────────────────────────

def anotar_cursos(db, campus: str, cursos: list[dict]) -> list[dict]:
    """Guarda los cursos y devuelve los nuevos. La primera vez no devuelve ninguno."""
    clave = f"cursos_base:{campus}"
    habia_base = db.execute("SELECT 1 FROM meta WHERE clave=?", (clave,)).fetchone()
    conocidos = {r[0] for r in db.execute(
        "SELECT curso_id FROM cursos WHERE campus=?", (campus,))}
    nuevos = [c for c in cursos if c["id"] not in conocidos]
    for c in nuevos:
        db.execute("INSERT INTO cursos (campus, curso_id, nombre) VALUES (?,?,?)",
                   (campus, c["id"], c["nombre"]))
    db.execute("INSERT OR IGNORE INTO meta VALUES (?,?)", (clave, ahora()))
    return nuevos if habia_base else []


def curso_registrado(db, campus: str, curso_id: int) -> bool:
    r = db.execute("SELECT registrado_en FROM cursos WHERE campus=? AND curso_id=?",
                   (campus, curso_id)).fetchone()
    return bool(r and r[0])


def marcar_registrado(db, campus: str, curso_id: int) -> None:
    db.execute("UPDATE cursos SET registrado_en=? "
               "WHERE campus=? AND curso_id=? AND registrado_en IS NULL",
               (ahora(), campus, curso_id))


# ── Módulos y novedades ──────────────────────────────────────────────────────

def modulos_guardados(db, campus: str, curso_id: int) -> dict[int, sqlite3.Row]:
    return {r["modulo_id"]: r for r in db.execute(
        "SELECT * FROM modulos WHERE campus=? AND curso_id=?", (campus, curso_id))}


def guardar_modulo(db, campus: str, curso_id: int, m, enlace, enlace_tipo) -> None:
    t = ahora()
    db.execute(
        """INSERT INTO modulos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT (campus, curso_id, modulo_id) DO UPDATE SET
             titulo=excluded.titulo, seccion=excluded.seccion, tipo=excluded.tipo,
             modificado=excluded.modificado, huella=excluded.huella,
             url_campus=excluded.url_campus, enlace=excluded.enlace,
             enlace_tipo=excluded.enlace_tipo, ultima_vez=excluded.ultima_vez""",
        (campus, curso_id, m.id, m.titulo, m.seccion, m.tipo, m.modificado,
         m.huella, m.url_campus, enlace, enlace_tipo, t, t))


def agregar_novedad(db, campus, curso_id, materia, clase, m, enlace, enlace_tipo) -> None:
    db.execute(
        """INSERT INTO novedades (campus, curso_id, modulo_id, materia, clase,
             titulo, seccion, tipo, enlace, enlace_tipo, url_campus, detectado_en, estado)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (campus, curso_id, m.id, materia, clase, m.titulo, m.seccion, m.tipo,
         enlace, enlace_tipo, m.url_campus, ahora(),
         "detectado" if m.tipo in TIPOS_MATERIAL else "informativo"))


def novedades_sin_avisar(db) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM novedades WHERE avisado_en IS NULL "
                      "AND clase != 'existente' ORDER BY campus, materia, id").fetchall()


def todas_las_novedades(db) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM novedades WHERE clase != 'existente' "
                      "ORDER BY id DESC").fetchall()


def marcar_avisadas(db, ids: list[int]) -> None:
    db.executemany("UPDATE novedades SET avisado_en=? WHERE id=?",
                   [(ahora(), i) for i in ids])


# ── Carpetas de Drive ────────────────────────────────────────────────────────

def anotar_carpeta(db, campus, curso_id, modulo_id, carpeta_id, avisar: bool) -> None:
    db.execute("INSERT OR IGNORE INTO carpetas_drive VALUES (?,?,?,?,?,NULL)",
               (campus, curso_id, modulo_id, carpeta_id, int(avisar)))


def carpeta_drive(db, campus, curso_id, modulo_id, carpeta_id):
    return db.execute(
        "SELECT * FROM carpetas_drive WHERE campus=? AND curso_id=? AND modulo_id=? "
        "AND carpeta_id=?", (campus, curso_id, modulo_id, carpeta_id)).fetchone()


def marcar_carpeta_leida(db, campus, curso_id, modulo_id, carpeta_id) -> None:
    db.execute(
        "UPDATE carpetas_drive SET leida_en=? WHERE campus=? AND curso_id=? "
        "AND modulo_id=? AND carpeta_id=? AND leida_en IS NULL",
        (ahora(), campus, curso_id, modulo_id, carpeta_id))


def archivos_guardados(db, campus, curso_id, modulo_id, carpeta_id) -> dict:
    return {r["archivo_id"]: r for r in db.execute(
        "SELECT * FROM archivos_drive WHERE campus=? AND curso_id=? AND modulo_id=? "
        "AND carpeta_id=?", (campus, curso_id, modulo_id, carpeta_id))}


def guardar_archivo(db, campus, curso_id, modulo_id, carpeta_id, a) -> None:
    t = ahora()
    db.execute(
        """INSERT INTO archivos_drive (campus, curso_id, modulo_id, carpeta_id,
             archivo_id, ruta, categoria, tamano, modificado, huella, primera_vez,
             ultima_vez, descargable, enlace, enlace_tipo)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT (campus, curso_id, modulo_id, carpeta_id, archivo_id)
           DO UPDATE SET ruta=excluded.ruta, categoria=excluded.categoria,
             tamano=excluded.tamano, modificado=excluded.modificado,
             huella=excluded.huella, ultima_vez=excluded.ultima_vez,
             descargable=excluded.descargable, enlace=excluded.enlace,
             enlace_tipo=excluded.enlace_tipo""",
        (campus, curso_id, modulo_id, carpeta_id, a.id, a.ruta, a.categoria,
         a.tamano, a.modificado, a.huella, t, t, a.descargable, a.enlace, a.enlace_tipo))


def encolar_archivo(db, modulo, materia: str, clase: str, archivo: dict) -> None:
    """`modulo` es la fila guardada; `archivo`, los datos del archivo de Drive."""
    if no_disponible(db, modulo["campus"], modulo["curso_id"], archivo["id"]):
        return   # aunque cambie de nombre, de carpeta o de permiso
    clave = (modulo["campus"], modulo["curso_id"], modulo["modulo_id"], archivo["id"])
    db.execute("UPDATE novedades SET estado='reemplazado' WHERE campus=? AND curso_id=? "
               "AND modulo_id=? AND archivo_id=? AND estado IN ('detectado','requiere_autorizacion')",
               clave)
    db.execute(
        """INSERT INTO novedades (campus, curso_id, modulo_id, archivo_id, materia,
             clase, titulo, seccion, tipo, enlace, enlace_tipo, url_campus,
             categoria, tamano, modificado, carpeta, detectado_en)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (*clave, materia, clase, archivo["ruta"], modulo["seccion"], modulo["tipo"],
         archivo.get("enlace") or f"https://drive.google.com/file/d/{archivo['id']}/view",
         archivo.get("enlace_tipo") or "google_drive",
         modulo["url_campus"], archivo["categoria"], archivo["tamano"],
         archivo["modificado"], modulo["titulo"], ahora()))
    ajustar_bloqueo(db, *clave, archivo.get("descargable"))


def ajustar_bloqueo(db, campus, curso_id, modulo_id, archivo_id, descargable) -> None:
    """Pasa un pendiente a bloqueado, o al revés si el permiso cambió."""
    bloqueado = descargable is not None and not descargable
    antes, despues = (("detectado", "requiere_autorizacion") if bloqueado
                      else ("requiere_autorizacion", "detectado"))
    db.execute("UPDATE novedades SET estado=? WHERE campus=? AND curso_id=? "
               "AND modulo_id=? AND archivo_id=? AND estado=?",
               (despues, campus, curso_id, modulo_id, archivo_id, antes))


def no_disponible(db, campus, curso_id, archivo_id) -> bool:
    return db.execute(
        "SELECT 1 FROM novedades WHERE campus=? AND curso_id=? AND archivo_id=? "
        "AND estado='no_disponible'", (campus, curso_id, archivo_id)).fetchone() is not None


def en_cola(db, campus, curso_id, modulo_id, archivo_id=None) -> bool:
    return db.execute(
        "SELECT 1 FROM novedades WHERE campus=? AND curso_id=? AND modulo_id=? "
        "AND archivo_id IS ?", (campus, curso_id, modulo_id, archivo_id)).fetchone() is not None


def marcar_expandido(db, campus, curso_id, modulo_id) -> None:
    db.execute("UPDATE novedades SET estado='expandido' WHERE campus=? AND curso_id=? "
               "AND modulo_id=? AND archivo_id IS NULL AND estado='detectado'",
               (campus, curso_id, modulo_id))


def en_estado(db, estado: str = "detectado") -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM novedades WHERE estado=? "
                      "ORDER BY campus, materia, modulo_id, id", (estado,)).fetchall()


# ── Descarga ─────────────────────────────────────────────────────────────────

def marcar_descargado(db, novedad_id: int, ruta_local: str) -> None:
    db.execute("UPDATE novedades SET estado='descargado', ruta_local=?, error=NULL "
               "WHERE id=?", (ruta_local, novedad_id))


def marcar_procesado(db, novedad_id: int) -> None:
    db.execute("UPDATE novedades SET estado='procesado_local', error=NULL, procesado_en=? "
               "WHERE id=?", (ahora(), novedad_id))


def marcar_redactado(db, ids: list[int]) -> None:
    db.executemany("UPDATE novedades SET estado='redactado', error=NULL, redactado_en=? "
                   "WHERE id=?", [(ahora(), i) for i in ids])


def cambiar_estado(db, ids: list[int], estado: str) -> None:
    db.executemany("UPDATE novedades SET estado=? WHERE id=?", [(estado, i) for i in ids])


def marcar_bloqueado(db, novedad_id: int) -> None:
    db.execute("UPDATE novedades SET estado='requiere_autorizacion', error=NULL WHERE id=?",
               (novedad_id,))


def marcar_no_disponible(db, ids: list[int]) -> int:
    """Definitivo, y solo para lo que hoy está bloqueado. Devuelve cuántos cambió."""
    return db.executemany(
        "UPDATE novedades SET estado='no_disponible', error=NULL "
        "WHERE id=? AND estado='requiere_autorizacion'", [(i,) for i in ids]).rowcount


def anotar_error(db, novedad_id: int, error: str) -> None:
    db.execute("UPDATE novedades SET error=? WHERE id=?", (error, novedad_id))


# ── Aprobaciones ─────────────────────────────────────────────────────────────

def crear_aprobacion(db, token: str, materia: str) -> int:
    return db.execute("INSERT INTO aprobaciones (token, materia, creado_en) VALUES (?,?,?)",
                      (token, materia, ahora())).lastrowid


def asignar_aprobacion(db, aprobacion_id: int, ids: list[int]) -> None:
    db.executemany("UPDATE novedades SET estado='pendiente_aprobacion', aprobacion_id=? "
                   "WHERE id=?", [(aprobacion_id, i) for i in ids])


def items_de_aprobacion(db, aprobacion_id: int) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM novedades WHERE aprobacion_id=? AND "
                      "estado='pendiente_aprobacion' ORDER BY id", (aprobacion_id,)).fetchall()


def aprobaciones_por_enviar(db) -> list[sqlite3.Row]:
    """Los pedidos sin enviar y los de "más tarde" cuyo momento ya llegó."""
    return db.execute(
        "SELECT * FROM aprobaciones WHERE (estado='pendiente' AND mensaje_id IS NULL) "
        "OR (estado='mas_tarde' AND recordar_en <= ?) ORDER BY id", (ahora(),)).fetchall()


def marcar_aprobacion_enviada(db, aprobacion_id: int, mensaje_id: int) -> None:
    db.execute("UPDATE aprobaciones SET estado='pendiente', mensaje_id=?, enviado_en=?, "
               "recordar_en=NULL WHERE id=?", (mensaje_id, ahora(), aprobacion_id))


def responder_aprobacion(db, token: str, estado: str, estado_items: str, recordar_en):
    """Aplica la respuesta a un pedido abierto. Devuelve el pedido, o None si ya cerró."""
    p = db.execute("SELECT * FROM aprobaciones WHERE token=? AND estado IN "
                   "('pendiente','mas_tarde')", (token,)).fetchone()
    if not p:
        return None
    db.execute("UPDATE aprobaciones SET estado=?, recordar_en=?, respondido_en=? WHERE id=?",
               (estado, recordar_en, ahora(), p["id"]))
    db.execute("UPDATE novedades SET estado=? WHERE aprobacion_id=? AND "
               "estado='pendiente_aprobacion'", (estado_items, p["id"]))
    return p


def leer_meta(db, clave: str) -> str | None:
    r = db.execute("SELECT valor FROM meta WHERE clave=?", (clave,)).fetchone()
    return r[0] if r else None


def guardar_meta(db, clave: str, valor: str) -> None:
    db.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT (clave) "
               "DO UPDATE SET valor=excluded.valor", (clave, valor))


def metas(db, prefijo: str) -> list[sqlite3.Row]:
    return db.execute("SELECT clave, valor FROM meta WHERE clave LIKE ? ORDER BY clave",
                      (f"{prefijo}%",)).fetchall()


# ── Avisos ───────────────────────────────────────────────────────────────────

def agregar_aviso(db, clave: str, texto: str) -> None:
    db.execute("INSERT OR IGNORE INTO avisos (clave, texto, creado_en) VALUES (?,?,?)",
               (clave, texto, ahora()))


def avisos_sin_enviar(db) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM avisos WHERE enviado_en IS NULL ORDER BY id").fetchall()


def marcar_aviso_enviado(db, aviso_id: int) -> None:
    db.execute("UPDATE avisos SET enviado_en=? WHERE id=?", (ahora(), aviso_id))
