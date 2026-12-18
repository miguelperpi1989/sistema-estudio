"""Resumen semanal (domingos): qué se detectó, procesó y redactó."""

from datetime import datetime, timedelta

import cola
import salud

HORA = 21


def ultimo_domingo(ahora: datetime) -> datetime:
    dia = ahora - timedelta(days=(ahora.weekday() - 6) % 7)
    corte = dia.replace(hour=HORA, minute=0, second=0, microsecond=0)
    return corte if corte <= ahora else corte - timedelta(days=7)


def _por_materia(db, condicion: str, params=()) -> str:
    filas = db.execute(f"SELECT materia, count(*) n FROM novedades WHERE {condicion} "
                       "GROUP BY materia ORDER BY materia", params).fetchall()
    return ", ".join(f"{f['materia']} {f['n']}" for f in filas) or "nada"


def texto(db, ahora: datetime) -> str:
    desde = (ahora - timedelta(days=7)).isoformat(timespec="seconds")
    lineas = [
        f"🗓 Resumen semanal ({(ahora - timedelta(days=7)):%d/%m} a {ahora:%d/%m})",
        "Detectado: " + _por_materia(
            db, "clase IN ('nuevo','modificado') AND detectado_en >= ?", (desde,)),
        "Procesado (videos): " + _por_materia(db, "procesado_en >= ?", (desde,)),
        "Redactado (elementos): " + _por_materia(db, "redactado_en >= ?", (desde,)),
        "",
        "Esperando tu respuesta: " + _por_materia(db, "estado='pendiente_aprobacion'"),
        "Aprobado sin redactar: " + _por_materia(db, "estado='aprobado'"),
        "Requiere autorización: " + _por_materia(db, "estado='requiere_autorizacion'"),
    ]
    fallas = salud.activos(db)
    lineas.append("Fallas activas: " + ("ninguna" if not fallas else ""))
    lineas += [f"- {f['detalle']} ({f['fallos']} seguidas)" for f in fallas]
    return "\n".join(lineas)


def anotar_si_toca(db, ahora: datetime | None = None) -> None:
    """Si la Mac estaba apagada el domingo, sale en la primera corrida que haya."""
    ahora = ahora or datetime.now()
    corte = ultimo_domingo(ahora)
    with db:  # la clave evita repetirlo
        cola.agregar_aviso(db, f"resumen:{corte:%Y-%m-%d}", texto(db, ahora))
