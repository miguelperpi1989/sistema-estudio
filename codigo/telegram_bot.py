"""Avisos por Telegram. Solo envía al chat_id guardado en el Llavero.

Los errores nunca incluyen la URL de la API, porque contiene el token.
Los botones de aprobación están en aprobaciones.py.
"""

import requests

import llavero

API = "https://api.telegram.org/bot{token}/{metodo}"
LIMITE = 4000  # Telegram admite 4096 caracteres por mensaje


class ErrorTelegram(Exception):
    pass


def llamar(token: str, metodo: str, espera: float = 30, **datos):
    try:
        r = requests.post(API.format(token=token, metodo=metodo), data=datos, timeout=espera)
        cuerpo = r.json()
    except (requests.RequestException, ValueError) as e:
        raise ErrorTelegram(f"{metodo}: fallo de red ({type(e).__name__})") from None
    if not cuerpo.get("ok"):
        raise ErrorTelegram(
            f"{metodo}: {cuerpo.get('error_code')} {cuerpo.get('description')}"
        )
    return cuerpo["result"]


def partir(texto: str, limite: int = LIMITE) -> list[str]:
    """Divide en mensajes cortando entre líneas; una línea muy larga, entre palabras."""
    partes, actual = [], ""
    for linea in texto.split("\n"):
        while len(linea) > limite:
            if actual:
                partes.append(actual)
                actual = ""
            corte = linea.rfind(" ", 0, limite) + 1 or limite
            partes.append(linea[:corte])
            linea = linea[corte:]
        candidato = f"{actual}\n{linea}" if actual else linea
        if len(candidato) > limite:
            partes.append(actual)
            actual = linea
        else:
            actual = candidato
    if actual:
        partes.append(actual)
    return [p for p in partes if p.strip()]      # Telegram rechaza mensajes vacíos


class Bot:
    """Token y chat_id del Llavero, para varias llamadas seguidas."""

    def __init__(self):
        self.token = llavero.exigir(llavero.SERVICIO_TELEGRAM, "token")
        self.chat_id = llavero.exigir(llavero.SERVICIO_TELEGRAM, "chat_id")

    def llamar(self, metodo: str, **datos):
        return llamar(self.token, metodo, **datos)


def enviar(texto: str) -> None:
    token = llavero.exigir(llavero.SERVICIO_TELEGRAM, "token")
    chat_id = llavero.exigir(llavero.SERVICIO_TELEGRAM, "chat_id")
    for parte in partir(texto):
        llamar(token, "sendMessage", chat_id=chat_id, text=parte,
               disable_web_page_preview="true")
