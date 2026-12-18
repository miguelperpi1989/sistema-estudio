#!/usr/bin/env python
"""Guarda las credenciales en el Llavero. Correr a mano en la Terminal.

Nada de lo que se escribe se muestra ni queda en el historial.

Uso:
  configurar_credenciales.py              ICARO, Telegram y Drive
  configurar_credenciales.py icaro        solo ICARO
  configurar_credenciales.py telegram     solo Telegram
  configurar_credenciales.py drive        solo la API key de Google Drive
"""

import argparse
import getpass
import sys
import warnings

import cola
import llavero
import rutas
import telegram_bot
from adaptadores import google_drive, moodle_api
from vigilante import cargar_config

# Sin terminal real, getpass mostraría lo escrito: mejor fallar.
warnings.simplefilter("error", getpass.GetPassWarning)


def pedir(texto: str, recortar: bool = True) -> str:
    while True:
        valor = getpass.getpass(f"{texto} (no se muestra): ")
        valor = valor.strip() if recortar else valor
        if valor:
            return valor
        print("  Está vacío, probá de nuevo.")


def configurar_icaro() -> bool:
    campus = cargar_config()["campus"]["icaro"]
    servicio = campus["credencial_llavero"]
    print(f"\n── ICARO ({campus['url']}) ──")
    llavero.guardar(servicio, "usuario", pedir("Usuario"))
    llavero.guardar(servicio, "password", pedir("Contraseña", recortar=False))
    llavero.borrar(servicio, "token")
    print("Guardado en el Llavero. Probando el acceso…")
    try:
        moodle_api.MoodleAPI(campus["url"], servicio).iniciar_sesion()
    except moodle_api.ErrorCampus as e:
        print(f"✗ {e}\n  Repetí con: cd ~/sistema-estudio/codigo && ../.venv/bin/python configurar_credenciales.py icaro")
        return False
    print("✓ Entré a ICARO.")
    return True


def chats_privados(token: str) -> dict[int, str]:
    chats = {}
    for u in telegram_bot.llamar(token, "getUpdates", timeout=0):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            nombre = " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
            usuario = f" (@{chat['username']})" if chat.get("username") else ""
            chats[chat["id"]] = nombre + usuario
    return chats


def configurar_telegram() -> bool:
    print("\n── Telegram ──")
    token = pedir("Token del bot")
    try:
        bot = telegram_bot.llamar(token, "getMe")
        print(f"Token válido: bot @{bot.get('username')}")
        while True:
            chats = chats_privados(token)
            for chat_id, nombre in chats.items():
                if input(f"Mensaje de {nombre}. ¿Sos vos? [s/N] ").strip().lower() == "s":
                    llavero.guardar(llavero.SERVICIO_TELEGRAM, "token", token)
                    llavero.guardar(llavero.SERVICIO_TELEGRAM, "chat_id", str(chat_id))
                    telegram_bot.enviar("Sistema de estudio: Telegram quedó configurado.")
                    print("✓ Token y chat_id guardados. Te mandé un mensaje de prueba.")
                    return True
            if input("Mandale \"hola\" a tu bot y apretá Enter (q para salir): ").strip() == "q":
                return False
    except (telegram_bot.ErrorTelegram, llavero.ErrorLlavero) as e:
        print(f"✗ {e}\n  Repetí con: cd ~/sistema-estudio/codigo && ../.venv/bin/python configurar_credenciales.py telegram")
        return False


def carpeta_de_prueba():
    """Una carpeta ya enlazada en el campus, para probar la clave de verdad."""
    ruta = rutas.BASE_DE_DATOS
    if not ruta.exists():
        return None
    db = cola.abrir(ruta)
    for (enlace,) in db.execute("SELECT enlace FROM modulos WHERE enlace_tipo='google_drive'"):
        carpeta = google_drive.carpeta_del_enlace(enlace)
        if carpeta:
            return carpeta
    return None


def configurar_drive() -> bool:
    print("\n── Google Drive ──")
    clave = pedir("API key de Google Drive")
    carpeta = carpeta_de_prueba()
    if carpeta:
        print("Probando la clave con una carpeta del campus…")
        try:
            archivos = google_drive.Drive(clave).listar_carpeta(*carpeta)
        except google_drive.ErrorDrive as e:
            print(f"✗ {e}\n  No guardé la clave. Revisá los pasos y repetí con: "
                  "cd ~/sistema-estudio/codigo && ../.venv/bin/python configurar_credenciales.py drive")
            return False
        print(f"✓ La clave funciona ({len(archivos)} archivos en la carpeta de prueba).")
    llavero.guardar(google_drive.SERVICIO_GOOGLE, google_drive.CUENTA, clave)
    print("✓ API key guardada en el Llavero.")
    return True


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("que", nargs="?", choices=["icaro", "telegram", "drive"])
    que = p.parse_args().que
    if not sys.stdin.isatty():
        print("Corré este comando directamente en la app Terminal.")
        return 1
    try:
        bien = True
        if que in (None, "icaro"):
            bien = configurar_icaro()
        if que in (None, "telegram"):
            bien = configurar_telegram() and bien
        if que in (None, "drive"):
            bien = configurar_drive() and bien
    except (KeyboardInterrupt, EOFError):
        print("\nCancelado.")
        return 1
    except llavero.ErrorLlavero as e:
        print(f"✗ {e}")
        return 1
    except getpass.GetPassWarning:
        print("Esta terminal no permite ocultar lo escrito. Usá la app Terminal.")
        return 1
    return 0 if bien else 1


if __name__ == "__main__":
    sys.exit(main())
