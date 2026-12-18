"""Alertas: 3 fallos seguidos de una misma parte, o una sesión vencida."""

import cola

UMBRAL = 3


def registrar(db, clave: str, nombre: str, ok: bool, detalle: str = "",
              sesion: bool = False) -> None:
    """Llamar dentro de una transacción. Un éxito reinicia la cuenta."""
    if ok:
        db.execute("DELETE FROM salud WHERE clave=?", (clave,))
        return
    previo = db.execute("SELECT * FROM salud WHERE clave=?", (clave,)).fetchone()
    fallos = (previo["fallos"] if previo else 0) + 1
    desde = previo["desde"] if previo else cola.ahora()
    avisado = bool(previo and previo["avisado"])
    detalle = " ".join(str(detalle).split())[:300]
    if not avisado and (sesion or fallos >= UMBRAL):
        titulo = (f"Sesión vencida o rechazada: {nombre}" if sesion
                  else f"Falló {fallos} veces seguidas: {nombre}")
        cola.agregar_aviso(db, f"salud:{clave}:{desde}:{fallos}",
                           f"⚠️ {titulo}\n{detalle}".rstrip())
        avisado = True
    db.execute("INSERT OR REPLACE INTO salud VALUES (?,?,?,?,?)",
               (clave, fallos, desde, f"{nombre}: {detalle}", int(avisado)))


def activos(db) -> list:
    return db.execute("SELECT * FROM salud ORDER BY desde").fetchall()
