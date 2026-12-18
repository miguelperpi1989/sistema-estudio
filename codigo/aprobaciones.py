#!/usr/bin/env python
"""Pide por Telegram permiso para redactar con Claude lo que ya está listo.

Uso:
  aprobaciones.py              envía los pedidos pendientes y los recordatorios
  aprobaciones.py --escuchar   además queda esperando tus respuestas (Ctrl+C para salir)
  aprobaciones.py --prueba       manda un pedido de ejemplo, sin tocar el estado real.
                                 Lo responde el escuchador activo o, si no hay, este comando
  aprobaciones.py --incluir ID   recupera una lectura excluida: se vuelve a preguntar

"Listo" es un video procesado localmente, o un documento nuevo o modificado ya
descargado. Sí → aprobado · No → rechazado · Más tarde → vuelve a preguntar.
Este módulo no redacta: eso lo hace pipeline/redactar.py en la corrida de la noche.
"""

import argparse
import fcntl
import json
import logging
import re
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import cola
import rutas
import telegram_bot
import vigilante
from pipeline import extraer

log = logging.getLogger("aprobaciones")

RECORDAR_HORAS = 6
MAXIMO_EN_MENSAJE = 10
ARRANQUE = "✅ Mac encendida, sistema activo"
DECISIONES = {
    "si": ("aprobado", "aprobado", "✅ Aprobado. Se redacta en la corrida de las 21:30."),
    "no": ("rechazado", "rechazado", "❌ Rechazado. No se redacta."),
    "luego": ("mas_tarde", "pendiente_aprobacion", "🕒 Te vuelvo a preguntar en {horas} h."),
}
BOTONES = (("Sí", "si"), ("No", "no"), ("Más tarde", "luego"))


def es_video(n) -> bool:
    return n["categoria"] == "video" or Path(n["ruta_local"] or "").stem == "video"


# ── Lo que no entra en el libro ──────────────────────────────────────────────

AVISO_LECTURAS = "lecturas:"


def incluidas(db) -> set[str]:
    """Rutas de lecturas que se pidió usar igual."""
    return {f["clave"].split(":", 1)[1] for f in cola.metas(db, "incluir:")}


def excluir(db, items) -> list[int]:
    """Marca `excluido` las lecturas complementarias, consignas y guías, y deja
    anotado el aviso con las lecturas. Devuelve los ids excluidos."""
    pedidas = incluidas(db)
    fuera, lecturas = [], {}
    for n in items:
        ruta = n["ruta_local"] or ""
        if es_video(n) or ruta in pedidas:
            continue
        if extraer.es_lectura(n["titulo"], ruta, n["categoria"]):
            lecturas.setdefault(n["materia"], []).append(n)
        elif not extraer.excluido(ruta or n["titulo"]):
            continue
        fuera.append(n["id"])
    if fuera:
        with db:
            cola.cambiar_estado(db, fuera, "excluido")
            for materia, lista in lecturas.items():
                lineas = [f"• [{n['id']}] {' '.join(n['titulo'].split())[:150]}"
                          for n in lista]
                cola.agregar_aviso(
                    db, AVISO_LECTURAS + ",".join(str(n["id"]) for n in lista),
                    f"📕 {materia}: lecturas complementarias excluidas (no van al libro, "
                    "aunque apruebes la clase):\n" + "\n".join(lineas)
                    + "\n\nSi alguna era importante, pedí incluirla con su número: "
                    "aprobaciones.py --incluir NÚMERO")
    return fuera


def incluir(db, ident: int) -> str | None:
    """Recupera algo excluido o rechazado. Devuelve su título, o None si no se puede."""
    n = db.execute("SELECT * FROM novedades WHERE id=? AND ruta_local IS NOT NULL "
                   "AND estado IN ('excluido', 'rechazado')", (ident,)).fetchone()
    if not n or es_video(n):
        return None
    with db:
        cola.guardar_meta(db, f"incluir:{n['ruta_local']}", "1")
        db.execute("UPDATE novedades SET estado='descargado', clase='nuevo', "
                   "aprobacion_id=NULL WHERE id=?", (ident,))
    return n["titulo"]


def enviar_avisos_de_lecturas(db, bot) -> None:
    """Salen junto con el pedido, sin esperar a la próxima pasada del ciclo."""
    for a in cola.avisos_sin_enviar(db):
        if a["clave"].startswith(AVISO_LECTURAS):
            for parte in telegram_bot.partir(a["texto"]):
                bot.llamar("sendMessage", chat_id=bot.chat_id, text=parte)
            with db:
                cola.marcar_aviso_enviado(db, a["id"])


# ── Qué se pregunta ──────────────────────────────────────────────────────────

def crear_pedidos(db) -> int:
    """Agrupa por materia lo que está listo y todavía no se preguntó."""
    # Se espera mientras falte descargar o procesar algo, para preguntar todo junto.
    # Lo que falló no frena: se preguntará aparte cuando salga bien.
    sin_terminar = list(cola.en_estado(db, "detectado")) + [
        n for n in cola.en_estado(db, "descargado") if es_video(n)]
    en_espera = {(n["campus"], n["curso_id"]) for n in sin_terminar if not n["error"]}
    listos = list(cola.en_estado(db, "procesado_local")) + [
        n for n in cola.en_estado(db, "descargado")
        if n["clase"] in ("nuevo", "modificado") and not es_video(n)]
    grupos: dict[tuple, list] = {}
    # Lecturas, consignas y guías no se preguntan. Se avisa junto con el pedido.
    fuera = excluir(db, [n for n in listos
                         if (n["campus"], n["curso_id"]) not in en_espera])
    listos = [n for n in listos if n["id"] not in fuera]
    for n in listos:
        grupos.setdefault((n["campus"], n["curso_id"], n["materia"]), []).append(n["id"])
    creados = 0
    with db:
        for (campus, curso_id, materia), ids in grupos.items():
            if (campus, curso_id) in en_espera:
                continue
            pedido = cola.crear_aprobacion(db, secrets.token_hex(8), materia)
            cola.asignar_aprobacion(db, pedido, ids)
            creados += 1
    return creados


def _duracion(video: Path) -> str:
    try:
        texto = (video.parent / "info.txt").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^Duración:\s*(\d+):(\d{2}):\d{2}", texto, re.M)
    if not m:
        return ""
    horas, minutos = int(m[1]), int(m[2])
    return f"{horas} h {minutos} min" if horas else f"{minutos} min"


def mensaje(materia: str, items) -> str:
    videos = [n for n in items if es_video(n)]
    documentos = [n for n in items if not es_video(n)]
    partes = []
    if videos:
        partes.append(f"{len(videos)} video{'s' if len(videos) > 1 else ''} "
                      f"procesado{'s' if len(videos) > 1 else ''}")
    if documentos:
        partes.append(f"{len(documentos)} documento{'s' if len(documentos) > 1 else ''}")
    lineas = [f"{materia}: {' y '.join(partes)}", ""]
    for n in [*videos, *documentos][:MAXIMO_EN_MENSAJE]:
        titulo = " ".join(n["titulo"].split())[:150]
        if es_video(n):
            duracion = _duracion(Path(n["ruta_local"] or ""))
            lineas.append(f"🎬 {titulo}" + (f" ({duracion})" if duracion else ""))
        else:
            cambio = " (modificado)" if n["clase"] == "modificado" else ""
            lineas.append(f"📄 {titulo}{cambio}")
    if len(items) > MAXIMO_EN_MENSAJE:
        lineas.append(f"… y {len(items) - MAXIMO_EN_MENSAJE} más")
    lineas += ["", "¿Lo redacto con Claude?"]
    return "\n".join(lineas)


def enviar_pedidos(db, bot, prefijo: str = "") -> int:
    enviados = 0
    for p in cola.aprobaciones_por_enviar(db):
        items = cola.items_de_aprobacion(db, p["id"])
        if not items:
            continue
        teclado = {"inline_keyboard": [[
            {"text": texto, "callback_data": f"ap:{p['token']}:{d}"} for texto, d in BOTONES]]}
        r = bot.llamar("sendMessage", chat_id=bot.chat_id,
                       text=prefijo + mensaje(p["materia"], items),
                       reply_markup=json.dumps(teclado))
        with db:
            cola.marcar_aprobacion_enviada(db, p["id"], r["message_id"])
        enviados += 1
    return enviados


# ── Temarios ─────────────────────────────────────────────────────────────────

def _temarios(db) -> list[tuple[str, str, dict]]:
    """[(clave, materia, datos)] de cada temario que pasó por aprobación."""
    lista = []
    for fila in cola.metas(db, "temario:"):
        datos = json.loads(fila["valor"] or "{}")
        if datos:
            lista.append((fila["clave"], fila["clave"].split(":", 1)[1], datos))
    return lista


def enviar_temarios(db, bot) -> int:
    """Manda cada temario propuesto, entero, con los botones al final."""
    enviados = 0
    for clave, materia, datos in _temarios(db):
        if datos["estado"] != "propuesto" or datos.get("mensaje_id"):
            continue
        texto = Path(datos["ruta"]).read_text(encoding="utf-8").strip()
        partes = telegram_bot.partir(
            f"📚 {materia}: temario propuesto para el libro\n\n{texto}\n\n"
            "¿Lo apruebo? Antes podés editar 4_libro/temario.md.")
        teclado = {"inline_keyboard": [[
            {"text": "Aprobar", "callback_data": f"tm:{datos['token']}:si"},
            {"text": "Todavía no", "callback_data": f"tm:{datos['token']}:no"}]]}
        for parte in partes[:-1]:
            bot.llamar("sendMessage", chat_id=bot.chat_id, text=parte)
        r = bot.llamar("sendMessage", chat_id=bot.chat_id, text=partes[-1],
                       reply_markup=json.dumps(teclado))
        with db:
            cola.guardar_meta(db, clave, json.dumps({**datos, "mensaje_id": r["message_id"]}))
        enviados += 1
    return enviados


def aprobar_temario(db, materia: str) -> bool:
    for clave, nombre, datos in _temarios(db):
        if nombre == materia:
            with db:
                cola.guardar_meta(db, clave, json.dumps({**datos, "estado": "aprobado"}))
            return True
    return False


def pedir(db, bot, prefijo: str = "") -> int:
    """Crea y envía los pedidos. Un candado evita que dos procesos pregunten dos veces."""
    with rutas.candado("aprobaciones") as candado:
        fcntl.flock(candado, fcntl.LOCK_EX)
        crear_pedidos(db)
        enviados = enviar_pedidos(db, bot, prefijo)
        enviar_avisos_de_lecturas(db, bot)
        return enviados + enviar_temarios(db, bot)


def pedir_sin_fallar(db) -> None:
    """Para el final de otros procesos: si Telegram falla, queda para la próxima."""
    try:
        n = pedir(db, telegram_bot.Bot())
        if n:
            log.info("%d pedido(s) de aprobación enviados por Telegram", n)
    except Exception as e:
        log.error("No se pudo pedir aprobación: %s", e)


# ── Respuestas ───────────────────────────────────────────────────────────────

def _mostrar(bot, pulsado: dict, respuesta: str, editar: bool = True) -> None:
    """Cada llamada va por separado: el aviso emergente caduca, el mensaje se edita igual."""
    vistas = [("answerCallbackQuery", {"callback_query_id": pulsado["id"], "text": respuesta})]
    if editar:
        original = pulsado["message"].get("text", "")
        vistas.append(("editMessageText", {
            "chat_id": bot.chat_id, "message_id": pulsado["message"]["message_id"],
            "text": f"{original}\n\n{respuesta}"}))
    for metodo, datos in vistas:
        try:
            bot.llamar(metodo, **datos)
        except telegram_bot.ErrorTelegram as e:
            log.warning("%s", e)


def _atender_temario(db, bot, pulsado: dict, token: str, decision: str) -> str | None:
    materia = next((m for _, m, d in _temarios(db)
                    if d["token"] == token and d["estado"] == "propuesto"), None)
    if not materia:
        _mostrar(bot, pulsado, "Este temario ya no está abierto.", editar=False)
        return None
    if decision != "si":      # los botones quedan para aprobarlo después
        _mostrar(bot, pulsado, "Queda en espera. Podés editar 4_libro/temario.md y aprobarlo.",
                 editar=False)
        return None
    aprobar_temario(db, materia)
    _mostrar(bot, pulsado, "✅ Temario aprobado. El libro se arma en la próxima corrida.")
    log.info("%s: temario aprobado", materia)
    return "aprobado"


def atender(db, bot, update: dict, horas: float) -> str | None:
    """Aplica un botón. Ignora todo lo que no venga de mi chat. Devuelve la decisión."""
    pulsado = update.get("callback_query")
    if not pulsado:
        return None
    chat = ((pulsado.get("message") or {}).get("chat") or {}).get("id")
    quien = (pulsado.get("from") or {}).get("id")
    if str(chat) != str(bot.chat_id) or str(quien) != str(bot.chat_id):
        log.warning("Respuesta ignorada: no viene de tu chat")
        return None
    partes = (pulsado.get("data") or "").split(":")
    if len(partes) == 2 and partes[0] == "prueba" and partes[1] in DECISIONES:
        respuesta = DECISIONES[partes[1]][2].format(horas=f"{horas:g}")
        _mostrar(bot, pulsado, f"{respuesta}\n(prueba: no cambió nada)")
        log.info("Prueba respondida: %s", partes[1])
        return None
    if len(partes) == 3 and partes[0] == "tm":
        return _atender_temario(db, bot, pulsado, partes[1], partes[2])
    if len(partes) != 3 or partes[0] != "ap" or partes[2] not in DECISIONES:
        return None
    _, token, decision = partes
    estado, estado_items, respuesta = DECISIONES[decision]
    recordar = ((datetime.now() + timedelta(hours=horas)).isoformat(timespec="seconds")
                if decision == "luego" else None)
    with db:
        p = cola.responder_aprobacion(db, token, estado, estado_items, recordar)
    respuesta = respuesta.format(horas=f"{horas:g}") if p else "Este pedido ya no está abierto."

    # La decisión ya está guardada; lo que sigue es solo para mostrarla.
    _mostrar(bot, pulsado, respuesta, editar=bool(p))
    if p:
        log.info("%s: %s", p["materia"], estado)
        return estado
    return None


def sesion_de_arranque() -> str:
    """Cambia en cada arranque de la Mac. Vacío si no se puede leer."""
    try:
        return subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("No se pudo leer el arranque: %s", e)
        return ""


def avisar_arranque(db, bot, arranque: str) -> None:
    """Una sola vez por arranque, aunque el escuchador se reinicie."""
    if not arranque or cola.leer_meta(db, "arranque_avisado") == arranque:
        return
    bot.llamar("sendMessage", chat_id=bot.chat_id, text=ARRANQUE)
    with db:
        cola.guardar_meta(db, "arranque_avisado", arranque)
    log.info("Aviso de arranque enviado")


def escuchar(db, bot, horas: float, hasta: float | None = None,
             una_respuesta: bool = False, enviar: bool = True,
             arranque: str = "") -> str | None:
    while hasta is None or time.time() < hasta:
        try:
            avisar_arranque(db, bot, arranque)   # sin red todavía: se reintenta
            if enviar:
                pedir(db, bot)
            updates = bot.llamar("getUpdates", offset=cola.leer_meta(db, "telegram_offset") or 0,
                                 timeout=30, allowed_updates='["callback_query"]',
                                 espera=45)
            for u in updates:
                decision = atender(db, bot, u, horas)
                with db:
                    cola.guardar_meta(db, "telegram_offset", str(u["update_id"] + 1))
                if decision and una_respuesta:
                    return decision
        except telegram_bot.ErrorTelegram as e:
            log.warning("%s. Reintento en 15 s", e)
            time.sleep(15)
    return None


def enviar_prueba(bot) -> None:
    """Mensaje de ejemplo que contesta el escuchador que ya está activo."""
    teclado = {"inline_keyboard": [[
        {"text": texto, "callback_data": f"prueba:{d}"} for texto, d in BOTONES]]}
    bot.llamar("sendMessage", chat_id=bot.chat_id, reply_markup=json.dumps(teclado),
               text="PRUEBA (no cambia nada)\n\nMateria de ejemplo: 1 video procesado\n\n"
                    "¿Lo redacto con Claude?")


def prueba(bot, minutos: float = 15) -> int:
    """Circuito completo con un pedido ficticio en una base temporal."""
    with tempfile.TemporaryDirectory() as tmp:
        db = cola.abrir(Path(tmp) / "prueba.sqlite")
        with db:
            db.execute(
                "INSERT INTO novedades (campus, curso_id, materia, clase, titulo, categoria,"
                " detectado_en, estado) VALUES ('prueba', 0, 'Materia de ejemplo', 'nuevo',"
                " 'Clase de ejemplo', 'video', ?, 'procesado_local')", (cola.ahora(),))
        pedir(db, bot, "PRUEBA (no cambia nada)\n\n")
        log.info("Mensaje de prueba enviado. Espero tu respuesta hasta %g minutos.", minutos)
        decision = escuchar(db, bot, RECORDAR_HORAS, time.time() + minutos * 60,
                            una_respuesta=True, enviar=False)
        estado = db.execute("SELECT estado FROM novedades").fetchone()[0]
        db.close()
    if not decision:
        log.info("No llegó ninguna respuesta.")
        return 1
    log.info("Respuesta recibida: %s (el material de ejemplo quedó '%s')", decision, estado)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--escuchar", action="store_true")
    g.add_argument("--prueba", action="store_true")
    g.add_argument("--incluir", type=int, metavar="ID")
    args = p.parse_args()

    rutas.registrar_en("aprobaciones")
    try:
        if args.incluir is not None:
            db = cola.abrir(rutas.BASE_DE_DATOS)
            if titulo := incluir(db, args.incluir):
                log.info("Incluida: %s. Se vuelve a preguntar por Telegram.", titulo)
                return 0
            log.error("%s no es un documento excluido o rechazado", args.incluir)
            return 1
        bot = telegram_bot.Bot()
        config = vigilante.cargar_config()
        horas = float((config.get("telegram") or {}).get("recordar_horas", RECORDAR_HORAS))
        if args.escuchar or args.prueba:
            # Telegram admite un solo proceso leyendo respuestas.
            candado = rutas.candado("telegram")
            try:
                fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if args.prueba:
                    enviar_prueba(bot)
                    log.info("Mensaje de prueba enviado: lo contesta el escuchador activo.")
                    return 0
                log.error("Ya hay otro proceso esperando respuestas")
                return 1
        if args.prueba:
            return prueba(bot)
        db = cola.abrir(rutas.BASE_DE_DATOS)
        if args.escuchar:
            log.info("Esperando respuestas…")
            escuchar(db, bot, horas, arranque=sesion_de_arranque())
        else:
            log.info("%d pedido(s) enviados", pedir(db, bot))
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
