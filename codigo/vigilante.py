#!/usr/bin/env python
"""Vigila los campus y avisa cuando aparece o cambia material. No descarga nada.

Uso:
  vigilante.py                      detecta novedades en los cursos activos y avisa
  vigilante.py --listar-cursos      muestra los cursos de cada campus (no guarda nada)
  vigilante.py --modulos ID         muestra los módulos de un curso (no guarda nada)
  vigilante.py --carpetas ID        muestra las carpetas de Drive de un curso (no guarda nada)
  vigilante.py --encolar-existentes marca como pendiente el material que ya estaba
  vigilante.py --cola               muestra lo pendiente y lo bloqueado
"""

import argparse
import fcntl
import hashlib
import logging
import socket
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import yaml

import carpetas
import cola
import publicar
import rutas
import salud
import telegram_bot
from adaptadores import google_drive, moodle_api

log = logging.getLogger("vigilante")


def cargar_config(ruta: Path = rutas.CONFIG) -> dict:
    config = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    config["materias"] = config.get("materias") or []
    for m in config["materias"]:
        faltan = [k for k in ("nombre", "campus", "curso_id") if not m.get(k)]
        if faltan:
            raise ValueError(f"materias.yaml: a {m} le falta {', '.join(faltan)}")
        if m["campus"] not in config["campus"]:
            raise ValueError(f"materias.yaml: campus desconocido {m['campus']!r}")
        for c in m.get("carpetas_drive") or []:
            if not c.get("titulo") or not google_drive.carpeta_del_enlace(c.get("url")):
                raise ValueError(f"materias.yaml: {m['nombre']}: cada carpeta de Drive "
                                 "necesita 'titulo' y la 'url' de una carpeta")
    return config


def crear_adaptador(campus: dict):
    if campus["adaptador"] != "moodle_api":
        raise ValueError(f"Adaptador todavía no disponible: {campus['adaptador']}")
    return moodle_api.MoodleAPI(campus["url"], campus["credencial_llavero"])


# ── Detección ────────────────────────────────────────────────────────────────

def revisar_curso(db, adaptador, campus: str, curso_id: int, materia: str) -> dict:
    """Compara un curso con lo guardado. La primera vez solo registra."""
    modulos = adaptador.listar_modulos(curso_id)
    indice = {m.id: m for m in modulos}
    guardados = cola.modulos_guardados(db, campus, curso_id)
    primera = not cola.curso_registrado(db, campus, curso_id)

    cambios = []
    for m in modulos:
        previo = guardados.get(m.id)
        cambio = previo is None or previo["huella"] != m.huella
        if cambio or previo["enlace_tipo"] == "sin_resolver":
            enlace, tipo = adaptador.resolver_enlace(m, indice)
        else:
            enlace, tipo = previo["enlace"], previo["enlace_tipo"]
        clase = None
        if cambio and not primera:
            clase = "nuevo" if previo is None else "modificado"
        cambios.append((m, enlace, tipo, clase))

    # Módulos y novedades se guardan juntos: o queda todo, o se repite la próxima vez.
    with db:
        for m, enlace, tipo, clase in cambios:
            cola.guardar_modulo(db, campus, curso_id, m, enlace, tipo)
            if clase:
                cola.agregar_novedad(db, campus, curso_id, materia, clase, m, enlace, tipo)
            carpeta = google_drive.carpeta_del_enlace(enlace)
            if tipo == "campus_carpeta":
                cola.anotar_carpeta(db, campus, curso_id, m.id, "campus", bool(clase))
            elif carpeta:
                cola.anotar_carpeta(db, campus, curso_id, m.id, carpeta[0], bool(clase))
        cola.marcar_registrado(db, campus, curso_id)

    return {"primera": primera, "total": len(modulos),
            "enlaces": {m.id: enlace for m, enlace, _, _ in cambios},
            "del_campus": {m.id: m.archivos for m, _, tipo, _ in cambios
                           if tipo == "campus_carpeta"},
            "nuevos": sum(c[3] == "nuevo" for c in cambios),
            "modificados": sum(c[3] == "modificado" for c in cambios)}


def revisar_carpeta(db, archivos, campus, curso_id, modulo_id, materia, carpeta_id) -> dict:
    """Compara los archivos de una carpeta (de Drive o del campus) con lo guardado."""
    clave = (campus, curso_id, modulo_id)
    estado = cola.carpeta_drive(db, *clave, carpeta_id)
    primera = estado["leida_en"] is None
    guardados = cola.archivos_guardados(db, *clave, carpeta_id)
    modulo = cola.modulos_guardados(db, campus, curso_id)[modulo_id]
    cuenta = {"primera": primera, "total": len(archivos), "nuevo": 0,
              "modificado": 0, "existente": 0}

    with db:
        # Si el módulo ya estaba marcado como pendiente, se desglosa en sus archivos.
        marcado = cola.en_cola(db, *clave)
        for a in archivos:
            previo = guardados.get(a.id)
            clase = None
            if primera:
                if estado["avisar"]:
                    clase = "nuevo"
                elif marcado:
                    clase = "existente"
            elif previo is None:
                clase = "nuevo"
            elif previo["huella"] != a.huella:
                clase = "modificado"
            cola.guardar_archivo(db, *clave, carpeta_id, a)
            if clase:
                cola.encolar_archivo(db, modulo, materia, clase, {
                    "id": a.id, "ruta": a.ruta, "categoria": a.categoria,
                    "tamano": a.tamano, "modificado": a.modificado,
                    "descargable": a.descargable, "enlace": a.enlace,
                    "enlace_tipo": a.enlace_tipo})
                cuenta[clase] += 1
            else:
                cola.ajustar_bloqueo(db, *clave, a.id, a.descargable)
        cola.marcar_carpeta_leida(db, *clave, carpeta_id)
        cola.marcar_expandido(db, *clave)
    return cuenta


def anotar_carpetas_fijas(db, campus: str, materia: dict) -> dict[int, str]:
    """Carpetas declaradas en materias.yaml porque el campus no las enlaza.

    Se guardan como un módulo propio, con id negativo para no chocar con Moodle.
    La primera lectura es silenciosa, igual que la línea de base de un curso.
    """
    enlaces = {}
    with db:
        for c in materia.get("carpetas_drive") or []:
            carpeta_id = google_drive.carpeta_del_enlace(c["url"])[0]
            modulo_id = -int(hashlib.sha256(carpeta_id.encode()).hexdigest()[:12], 16)
            cola.guardar_modulo(db, campus, materia["curso_id"], moodle_api.Modulo(
                id=modulo_id, titulo=c["titulo"], seccion="", tipo="folder",
                modificado=None, huella=""), c["url"], "google_drive")
            cola.anotar_carpeta(db, campus, materia["curso_id"], modulo_id, carpeta_id, False)
            enlaces[modulo_id] = c["url"]
    return enlaces


def revisar_carpetas(db, drive, campus, curso_id, materia, enlaces: dict) -> list[str]:
    """Lee las carpetas enlazadas en un curso. Devuelve los errores."""
    errores = []
    for modulo_id, enlace in enlaces.items():
        carpeta = google_drive.carpeta_del_enlace(enlace)
        if not carpeta:
            continue
        try:
            r = revisar_carpeta(db, drive.listar_carpeta(*carpeta), campus, curso_id,
                                modulo_id, materia, carpeta[0])
        except google_drive.ErrorDrive as e:
            errores.append(str(e))
            log.error("%s · módulo %s: %s", materia, modulo_id, e)
            continue
        if r["primera"] or r["nuevo"] or r["modificado"]:
            log.info("%s · carpeta del módulo %s: %d archivos, %d nuevos, %d modificados, "
                     "%d existentes encolados", materia, modulo_id, r["total"],
                     r["nuevo"], r["modificado"], r["existente"])
    return errores


def encolar_existentes(db, config: dict) -> int:
    """Marca como pendiente el material ya registrado de los cursos activos."""
    total = 0
    with db:
        for materia in config["materias"]:
            if not materia.get("activo"):
                continue
            campus, curso_id = materia["campus"], materia["curso_id"]
            cantidad = 0
            for m in cola.modulos_guardados(db, campus, curso_id).values():
                if m["tipo"] not in cola.TIPOS_MATERIAL:
                    continue
                clave = (campus, curso_id, m["modulo_id"])
                carpeta = google_drive.carpeta_del_enlace(m["enlace"])
                carpeta_id = ("campus" if m["enlace_tipo"] == "campus_carpeta"
                              else carpeta and carpeta[0])
                leida = carpeta_id and cola.carpeta_drive(db, *clave, carpeta_id)
                if leida and leida["leida_en"]:
                    for a in cola.archivos_guardados(db, *clave, carpeta_id).values():
                        if not cola.en_cola(db, *clave, a["archivo_id"]):
                            cola.encolar_archivo(db, m, materia["nombre"], "existente",
                                                 {**dict(a), "id": a["archivo_id"]})
                            cantidad += 1
                    cola.marcar_expandido(db, *clave)
                elif not cola.en_cola(db, *clave):
                    cola.agregar_novedad(
                        db, campus, curso_id, materia["nombre"], "existente",
                        moodle_api.Modulo(
                            id=m["modulo_id"], titulo=m["titulo"], seccion=m["seccion"],
                            tipo=m["tipo"], modificado=m["modificado"], huella=m["huella"],
                            url_campus=m["url_campus"]),
                        m["enlace"], m["enlace_tipo"])
                    cantidad += 1
            log.info("%s: %d elementos marcados como pendientes", materia["nombre"], cantidad)
            total += cantidad
    return total


def revisar_campus(db, config: dict, clave: str, adaptador, drive) -> bool:
    campus = config["campus"][clave]
    nombre = campus.get("nombre", clave)
    materias = [m for m in config["materias"] if m["campus"] == clave]
    inscriptos = {c["id"]: c for c in adaptador.listar_cursos()}

    with db:
        declarados = {m["curso_id"] for m in materias}
        for c in cola.anotar_cursos(db, clave, list(inscriptos.values())):
            if c["id"] not in declarados:
                cola.agregar_aviso(
                    db, f"curso_nuevo:{clave}:{c['id']}",
                    f"Curso nuevo en {nombre}: {c['nombre']} (id {c['id']}). "
                    "No lo estoy vigilando; para sumarlo, agregalo a materias.yaml.")

    bien = True
    for m in materias:
        if not m.get("activo"):
            continue
        with rutas.registro_de_materia(m["nombre"]):
            curso_id = m["curso_id"]
            try:
                if curso_id not in inscriptos:
                    raise moodle_api.ErrorCampus(f"no figurás inscripto en el curso {curso_id}")
                ruta = carpetas.carpeta_de(m, config)
                if carpetas.asegurar_carpeta(
                        ruta, Path(config["raiz_material"]), m["nombre"], nombre,
                        inscriptos[curso_id]["nombre"]):
                    log.info("Carpeta creada: %s", ruta)
                    with db:
                        cola.agregar_aviso(
                            db, f"carpeta:{ruta}",
                            f"Creé la carpeta de {m['nombre']}:\n{ruta}\n"
                            "Completá materia.md.")
                r = revisar_curso(db, adaptador, clave, curso_id, m["nombre"])
                if r["primera"]:
                    log.info("%s · %s: línea de base con %d módulos (sin avisos)",
                             nombre, m["nombre"], r["total"])
                else:
                    log.info("%s · %s: %d módulos, %d nuevos, %d modificados", nombre,
                             m["nombre"], r["total"], r["nuevos"], r["modificados"])
                for modulo_id, archivos in r["del_campus"].items():
                    c = revisar_carpeta(db, archivos, clave, curso_id, modulo_id,
                                        m["nombre"], "campus")
                    if c["nuevo"] or c["modificado"]:
                        log.info("%s · carpeta del campus: %d nuevos, %d modificados",
                                 m["nombre"], c["nuevo"], c["modificado"])
                enlaces = {**r["enlaces"], **anotar_carpetas_fijas(db, clave, m)}
                errores = revisar_carpetas(db, drive, clave, curso_id, m["nombre"], enlaces)
                bien = bien and not errores
                with db:
                    salud.registrar(
                        db, f"drive:{m['nombre']}", f"carpetas de Drive de {m['nombre']}",
                        not errores, errores[0] if errores else "",
                        sesion=any("API key" in e for e in errores))
                    salud.registrar(db, f"curso:{clave}:{curso_id}", f"curso {m['nombre']}", True)
            except (moodle_api.ErrorCampus, ValueError, OSError) as e:
                bien = False
                log.error("%s · %s: %s", nombre, m["nombre"], e)
                with db:
                    salud.registrar(db, f"curso:{clave}:{curso_id}", f"curso {m['nombre']}",
                                    False, e)
    return bien


# ── Avisos ───────────────────────────────────────────────────────────────────

def mensaje_novedades(nombre_campus: str, materia: str, novedades) -> str:
    n_nuevos = sum(n["clase"] == "nuevo" for n in novedades)
    n_mod = len(novedades) - n_nuevos
    partes = []
    if n_nuevos:
        partes.append(f"{n_nuevos} nuevo{'s' if n_nuevos > 1 else ''}")
    if n_mod:
        partes.append(f"{n_mod} modificado{'s' if n_mod > 1 else ''}")
    lineas = [f"{nombre_campus} · {materia}: {', '.join(partes)}"]
    for n in novedades:
        marca = "🆕" if n["clase"] == "nuevo" else "✏️"
        lineas.append(f"\n{marca} {n['titulo']} ({publicar.descripcion_tipo(n)})")
        if n["seccion"]:
            lineas.append(f"Sección: {n['seccion']}")
        enlace = n["enlace"] or n["url_campus"]
        if enlace:
            lineas.append(enlace)
    return "\n".join(lineas)


def avisar(db, config: dict, enviar) -> bool:
    """Escribe novedades.md y manda lo pendiente. Lo que falla se reintenta después."""
    nombres = {k: v.get("nombre", k) for k, v in config["campus"].items()}
    bien = True
    try:
        publicar.escribir_novedades(
            publicar.carpeta_destino(config),
            publicar.texto_novedades(cola.todas_las_novedades(db), nombres))
    except OSError as e:
        bien = False
        log.error("novedades.md: %s", e)

    try:
        for a in cola.avisos_sin_enviar(db):
            enviar(a["texto"])
            with db:
                cola.marcar_aviso_enviado(db, a["id"])
        grupos: dict[tuple, list] = {}
        for n in cola.novedades_sin_avisar(db):
            grupos.setdefault((n["campus"], n["materia"]), []).append(n)
        for (campus, materia), lista in grupos.items():
            enviar(mensaje_novedades(nombres.get(campus, campus), materia, lista))
            with db:
                cola.marcar_avisadas(db, [n["id"] for n in lista])
    except Exception as e:  # Telegram o Llavero: queda pendiente
        bien = False
        log.error("Telegram: %s", e)
    return bien


def esperar_red(config: dict, segundos: float = 180) -> bool:
    """Al iniciar sesión la red puede tardar: espera antes de dar un campus por caído."""
    hosts = [urlsplit(c["url"]).hostname for c in config["campus"].values()]
    limite = time.monotonic() + segundos
    while True:
        for host in hosts:
            try:
                socket.create_connection((host, 443), timeout=10).close()
                return True
            except OSError:
                pass
        if time.monotonic() >= limite:
            return False
        time.sleep(10)


def ejecutar(db, config: dict, enviar, adaptador_de=crear_adaptador, drive=None) -> bool:
    bien = True
    drive = drive or google_drive.Drive()
    for clave, campus in config["campus"].items():
        try:
            if not revisar_campus(db, config, clave, adaptador_de(campus), drive):
                bien = False
            with db:  # se pudo entrar al campus
                salud.registrar(db, f"campus:{clave}", campus.get("nombre", clave), True)
        except Exception as e:
            bien = False
            nombre = campus.get("nombre", clave)
            log.error("%s: %s", nombre, e)
            sesion = isinstance(e, moodle_api.ErrorCredenciales)
            ayuda = " Revisá usuario y contraseña." if sesion else ""
            with db:
                salud.registrar(db, f"campus:{clave}", f"campus {nombre}", False,
                                f"{e}.{ayuda}", sesion=sesion)
    return avisar(db, config, enviar) and bien


# ── Consultas (no guardan nada) ──────────────────────────────────────────────

def _fecha(t) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d") if t else "—"


def mostrar_cursos(config: dict) -> None:
    vigilados = {(m["campus"], m["curso_id"]) for m in config["materias"] if m.get("activo")}
    for clave, campus in config["campus"].items():
        adaptador = crear_adaptador(campus)
        cursos = sorted(adaptador.listar_cursos(), key=lambda c: c["inicio"] or 0, reverse=True)
        print(f"\n{campus.get('nombre', clave)}: {len(cursos)} curso(s)\n")
        for c in cursos:
            try:
                modulos = adaptador.listar_modulos(c["id"])
                tipos: dict[str, int] = {}
                for m in modulos:
                    tipos[m.tipo] = tipos.get(m.tipo, 0) + 1
                resumen = f"{len(modulos)} módulos: " + ", ".join(
                    f"{k} {v}" for k, v in sorted(tipos.items(), key=lambda x: -x[1]))
            except moodle_api.ErrorCampus as e:
                resumen = f"no se pudo leer ({e})"
            marcas = (" [vigilado]" if (clave, c["id"]) in vigilados else "") + (
                " [oculto]" if c["oculto"] else "")
            print(f"  id {c['id']}  {c['nombre']}{marcas}")
            print(f"      inicio {_fecha(c['inicio'])} · fin {_fecha(c['fin'])}")
            print(f"      {resumen}")


def mostrar_modulos(config: dict, curso_id: int, clave: str) -> None:
    adaptador = crear_adaptador(config["campus"][clave])
    modulos = adaptador.listar_modulos(curso_id)
    indice = {m.id: m for m in modulos}
    seccion = None
    for m in modulos:
        if m.seccion != seccion:
            seccion = m.seccion
            print(f"\n## {seccion}")
        print(f"  {m.id}  [{m.tipo}]  {m.titulo}  (mod. {_fecha(m.modificado)})")
        enlace, tipo = adaptador.resolver_enlace(m, indice)
        if tipo:
            print(f"        {tipo}: {enlace}")
    print(f"\n{len(modulos)} módulos")


def mostrar_carpetas(config: dict, curso_id: int, clave: str, drive=None) -> bool:
    adaptador = crear_adaptador(config["campus"][clave])
    modulos = adaptador.listar_modulos(curso_id)
    indice = {m.id: m for m in modulos}
    drive = drive or google_drive.Drive()
    unicos: dict[str, google_drive.Archivo] = {}
    carpetas_leidas, bien = 0, True
    for m in modulos:
        carpeta = google_drive.carpeta_del_enlace(adaptador.resolver_enlace(m, indice)[0])
        if not carpeta:
            continue
        print(f"\n## {m.seccion}\n   {m.titulo}  (módulo {m.id})")
        try:
            archivos = drive.listar_carpeta(*carpeta)
        except google_drive.ErrorDrive as e:
            print(f"   no se pudo leer: {e}")
            bien = False
            continue
        carpetas_leidas += 1
        for a in archivos:
            unicos[a.id] = a
            bloqueo = "  [requiere autorización]" if a.descargable is False else ""
            print(f"   - {a.ruta}  ({a.categoria}, "
                  f"{google_drive.tamano_legible(a.tamano)}, "
                  f"mod. {(a.modificado or '—')[:10]}){bloqueo}")
        print(f"   {resumen_archivos(archivos)}")
    print(f"\nTOTAL en {carpetas_leidas} carpeta(s), sin repetidos: "
          f"{resumen_archivos(list(unicos.values()))}")
    return bien


def resumen_archivos(archivos) -> str:
    if not archivos:
        return "0 archivos"
    grupos: dict[str, list] = {}
    for a in archivos:
        grupos.setdefault(a.categoria, []).append(a)

    def peso(lista):
        return sum(a.tamano or 0 for a in lista)

    detalle = ", ".join(
        f"{categoria} {len(lista)} ({google_drive.tamano_legible(peso(lista))})"
        for categoria, lista in sorted(grupos.items(), key=lambda x: -peso(x[1])))
    sin = sum(a.tamano is None for a in archivos)
    nota = f"; {sin} sin tamaño informado" if sin else ""
    return (f"{len(archivos)} archivos, {google_drive.tamano_legible(peso(archivos))}"
            f"{nota} — {detalle}")


def mostrar_cola(db) -> None:
    for estado, nombre in (("detectado", "pendiente(s) de descarga"),
                           ("pendiente_aprobacion", "esperando tu respuesta"),
                           ("aprobado", "aprobado(s) para redactar"),
                           ("requiere_autorizacion", "que requieren autorización")):
        filas = cola.en_estado(db, estado)
        materia = None
        for n in filas:
            if n["materia"] != materia:
                materia = n["materia"]
                print(f"\n## {materia}")
            print(f"  [{n['clase']}] {n['titulo']}  ({publicar.descripcion_tipo(n)})")
        print(f"\n{len(filas)} {nombre}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--listar-cursos", action="store_true")
    g.add_argument("--modulos", type=int, metavar="ID")
    g.add_argument("--carpetas", type=int, metavar="ID")
    g.add_argument("--encolar-existentes", action="store_true")
    g.add_argument("--cola", action="store_true")
    p.add_argument("--campus", default="icaro", help="campus para --modulos y --carpetas")
    p.add_argument("--esperar-red", action="store_true",
                   help="espera hasta 3 minutos a que haya conexión (arranque automático)")
    args = p.parse_args()

    rutas.registrar_en("vigilante")
    try:
        config = cargar_config()
        if args.listar_cursos:
            mostrar_cursos(config)
            return 0
        if args.modulos:
            mostrar_modulos(config, args.modulos, args.campus)
            return 0
        if args.carpetas:
            return 0 if mostrar_carpetas(config, args.carpetas, args.campus) else 1
        if args.cola:
            mostrar_cola(cola.abrir(rutas.BASE_DE_DATOS))
            return 0
        candado = rutas.candado("vigilante")
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.error("Ya hay otra ejecución en curso")
            return 3
        db = cola.abrir(rutas.BASE_DE_DATOS)
        if args.encolar_existentes:
            encolar_existentes(db, config)
            return 0
        if args.esperar_red and not esperar_red(config):
            log.warning("Sigue sin haber conexión; intento igual")
        bien = ejecutar(db, config, telegram_bot.enviar)
        import aprobaciones  # importa este módulo: se carga recién acá
        aprobaciones.pedir_sin_fallar(db)
        return 0 if bien else 1
    except Exception as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
