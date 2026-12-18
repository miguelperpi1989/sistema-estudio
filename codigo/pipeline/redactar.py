"""Etapa 5: arma y actualiza con Claude los libros, y los publica.

Uso:
  python -m pipeline.redactar                    lo aprobado (hasta el tope de apuntes)
  python -m pipeline.redactar --materia "Nombre"   solo una materia
  python -m pipeline.redactar --simular          muestra qué falta, sin usar Claude
  python -m pipeline.redactar --reconstruir "A" "B"   rehace esos libros desde las clases
  python -m pipeline.redactar --reanudar         sigue las reconstrucciones sin terminar
  python -m pipeline.redactar --aprobar-temario "A"
  python -m pipeline.redactar --pausar | --activar    la redacción de las 21:30

El proceso, igual para el automático y para una reconstrucción:
  1. Apunte por clase (materia prima con referencias): 3_apuntes/<ID>.md. No se publica.
  2. 4_libro/temario.md y 4_libro/fuentes.md. Si todavía no hay libro (o se reconstruye),
     el temario se aprueba por Telegram antes de seguir.
  3. Libro limpio, una unidad por vez, desde los apuntes.
  4. Control de calidad (automático y visual) y publicación en Drive.

Cada paso corre sobre una copia aislada y queda guardado en <materia>/4_libro/.redaccion/:
si se corta, al volver a correr sigue donde estaba. El libro real cambia recién
cuando todo pasa los controles.
"""

import argparse
import fcntl
import json
import logging
import re
import secrets
import shutil
import sys
from datetime import datetime
from pathlib import Path

import aprobaciones
import carpetas
import cola
import publicar
import rutas
import salud
import telegram_bot
import vigilante
from aprobaciones import es_video
from pipeline import claude_cli, extraer, libro, obra, pedidos
from pipeline.obra import ErrorRedaccion

log = logging.getLogger("redactar")

SKILLS = {"programacion": "libro-de-estudio-datos"}
CARPETA_SKILLS = Path.home() / ".claude" / "skills"
MAXIMO_CLASES = 2                # apuntes nuevos por corrida de las 21:30
COPIAS_ANTERIORES = 5
MINIMO_APUNTE = {True: 150, False: 60}   # palabras: clase en video / solo documentos
CORRECCIONES = 3
FALLOS_MAXIMOS = 3               # una reconstrucción que falla así deja de reintentarse
PAUSA = "redaccion_pausada"


def _leer_json(ruta: Path) -> dict:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _escribir_json(ruta: Path, datos: dict) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    temporal.replace(ruta)


def _copiar(origen: Path, destino: Path) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(origen, destino)


def _reemplazar(origen: Path, destino: Path) -> None:
    """Deja en `destino` la carpeta de `origen`; si no existe, no queda ninguna."""
    shutil.rmtree(destino, ignore_errors=True)
    if origen.is_dir():
        shutil.copytree(origen, destino)


def _huella_del_libro(base: Path) -> str:
    return obra.huella(*(x for p in sorted((base / rutas.LIBRO).glob("U*/*.md"))
                         for x in (p.name, p.read_bytes())),
                       *(p.read_bytes() for p in [base / rutas.LIBRO / "figuras.json"]
                         if p.is_file()))


class Materia:
    """El trabajo sobre una materia: sus pasos y lo que ya quedó hecho."""

    def __init__(self, db, config: dict, materia: dict, claude, construir):
        self.db, self.config, self.datos = db, config, materia
        self.claude, self.construir = claude, construir
        self.nombre = materia["nombre"]
        self.dir = carpetas.carpeta_de(materia, config).resolve()
        self.trabajo = self.dir / rutas.REDACCION
        self.obra = self.trabajo / "obra"
        self.libro = libro.nombre_de(self.dir)
        self.informes: list[str] = []
        self.llamadas_ok = 0
        self.apuntes_escritos = 0

    # ── Claude ───────────────────────────────────────────────────────────────

    def consultar(self, pedido: str, carpeta: Path):
        ajustes = self.config.get("redaccion") or {}
        r = self.claude(pedido, carpeta, modelo=ajustes.get("modelo", "sonnet"),
                        minutos=float(ajustes.get("minutos", 45)))
        if not r.ok:
            e = ErrorRedaccion(f"Claude: {r.texto[:300]}")
            e.motivo = r.motivo
            raise e
        self.llamadas_ok += 1
        return r

    def paso(self, pedido: str, validar) -> tuple[Path, str]:
        """Corre un pedido en una copia de la obra. Si el resultado no sirve, pide que
        lo corrija una vez. Devuelve la copia validada y la respuesta."""
        copia = self.trabajo / "llamada"
        shutil.rmtree(copia, ignore_errors=True)
        shutil.copytree(self.obra, copia)
        actual = pedido
        for ultimo in (False, True):
            r = self.consultar(actual, copia)
            try:
                if any(p.is_symlink() for p in copia.rglob("*")):
                    raise ErrorRedaccion("Apareció un enlace simbólico en la carpeta")
                validar(copia)
                return copia, r.texto.strip()
            except ErrorRedaccion as e:
                if ultimo:
                    raise
                log.warning("%s: %s. Pido que lo corrija", self.nombre, e)
                actual = f"{pedido}\n\nUn intento anterior no sirve: {e}\nCorregilo."

    # ── Estado de la obra ────────────────────────────────────────────────────

    def guardar(self) -> None:
        _escribir_json(self.trabajo / "obra.json", self.estado)

    def abrir_obra(self, actualizar: bool) -> None:
        modo = "actualizar" if actualizar else "nuevo"
        base = _huella_del_libro(self.dir)
        self.estado = _leer_json(self.trabajo / "obra.json")
        if (self.estado.get("modo"), self.estado.get("base")) == (modo, base):
            return
        shutil.rmtree(self.trabajo, ignore_errors=True)
        (self.obra / rutas.LIBRO).mkdir(parents=True)
        publicado = _leer_json(self.dir / rutas.LIBRO / "proceso.json") if actualizar else {}
        self.estado = {"modo": modo, "base": base, "temario": publicado.get("temario"),
                       "unidades": publicado.get("unidades", {})}
        if actualizar:
            shutil.copytree(self.dir / rutas.LIBRO, self.obra / rutas.LIBRO, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("build_libro.py", "__pycache__", ".*",
                                                          "_libro.html", "proceso.json"))
        elif (self.dir / rutas.LIBRO / "fuentes.md").is_file():
            _copiar(self.dir / rutas.LIBRO / "fuentes.md", self.trabajo / "fuentes_anteriores.md")
        self.guardar()

    # ── 1. Apuntes ───────────────────────────────────────────────────────────

    def apunte_al_dia(self, ident: str) -> bool:
        registro = _leer_json(self.dir / rutas.APUNTES / ".origen.json")
        return ((self.dir / rutas.APUNTES / f"{ident}.md").is_file()
                and registro.get(ident) == obra.huella_de_clase(self.dir, self.clases[ident]))

    def escribir_apunte(self, ident: str) -> bool:
        """False si la clase no tiene nada legible."""
        fuentes = self.clases[ident]
        material = obra.lineas_de_material(ident, fuentes, self.preparados)
        if not material:
            return False
        video = bool(fuentes["video"])
        marca = f"▶ {ident}" if video else "📄"
        referencia = (f"[▶ {ident} mm:ss] (o h:mm:ss), el momento en que empieza." if video
                      else "[📄 archivo, diapositiva o página].")

        def validar(copia):
            salida = copia / rutas.APUNTES / f"{ident}.md"
            if not salida.is_file():
                raise ErrorRedaccion(f"No se escribió el apunte de la clase {ident}")
            texto = salida.read_text(encoding="utf-8")
            if len(texto.split()) < MINIMO_APUNTE[video] or marca not in texto:
                raise ErrorRedaccion(f"El apunte de la clase {ident} quedó incompleto "
                                     "o sin referencias")

        log.info("%s: escribiendo el apunte de %s", self.nombre, ident)
        (self.obra / rutas.APUNTES / f"{ident}.md").unlink(missing_ok=True)
        copia, texto = self.paso(pedidos.APUNTE.format(
            materia=self.nombre, clase=ident, material=material,
            leyenda=pedidos.LEYENDA, referencia=referencia), validar)
        destino = self.dir / rutas.APUNTES / f"{ident}.md"
        if destino.is_file():
            _copiar(destino, destino.with_name(f"{ident}.anterior.md"))
        for lugar in (destino, self.obra / rutas.APUNTES / destino.name):
            _copiar(copia / rutas.APUNTES / destino.name, lugar)
        registro = self.dir / rutas.APUNTES / ".origen.json"
        _escribir_json(registro, {**_leer_json(registro),
                                  ident: obra.huella_de_clase(self.dir, fuentes)})
        self.apuntes_escritos += 1
        self.informes.append(f"{ident}: {texto}")
        self.guardar()
        return True

    # ── 2. Temario y fuentes ─────────────────────────────────────────────────

    def actualizar_temario(self, publicados: set) -> None:
        apuntes = sorted(p for p in (self.obra / rutas.APUNTES).glob("*.md")
                         if p.stem in self.clases)
        firma = obra.huella(*(x for p in apuntes for x in (p.name, p.read_bytes())))
        destino = self.obra / rutas.LIBRO
        if self.estado.get("temario") == firma and (destino / "temario.md").is_file():
            return
        referencia = ""
        if self.estado["modo"] == "nuevo":
            for nombre in ("temario.md", "fuentes.md", "libro.json"):
                (destino / nombre).unlink(missing_ok=True)
            anteriores = self.trabajo / "fuentes_anteriores.md"
            if anteriores.is_file():
                _copiar(anteriores, self.obra / "referencia" / "fuentes_anteriores.md")
                referencia = (" En referencia/fuentes_anteriores.md están las correcciones de una "
                              "versión anterior: conservá las que sigan aplicando.")
            base = pedidos.TEMARIO_NUEVO.format(referencia=referencia)
        else:
            base = pedidos.TEMARIO_ACTUALIZAR
        idents = {p.stem for p in apuntes}
        log.info("%s: armando temario y fuentes", self.nombre)
        copia, texto = self.paso(pedidos.TEMARIO.format(
            materia=self.nombre, base=base,
            apuntes=", ".join(f"{rutas.APUNTES}/{p.name}" for p in apuntes)),
            lambda c: obra.controlar_temario(c / rutas.LIBRO, idents, publicados))
        for nombre in ("temario.md", "fuentes.md", "libro.json"):
            _copiar(copia / rutas.LIBRO / nombre, destino / nombre)
        self.estado["temario"] = firma
        self.informes.append(f"Temario: {texto}")
        self.guardar()

    def temario_aprobado(self) -> bool:
        """Antes del primer libro (o de reconstruirlo) el temario lo aprueba el usuario."""
        clave = f"temario:{self.nombre}"
        previo = json.loads(cola.leer_meta(self.db, clave) or "{}")
        real = self.dir / rutas.LIBRO
        if previo.get("firma") != self.estado["temario"]:
            if (real / "temario.md").is_file():
                sello = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                for nombre in ("temario.md", "fuentes.md"):
                    if (real / nombre).is_file():
                        _copiar(real / nombre,
                                self.dir / rutas.ANTERIOR / f"{sello}-temario" / nombre)
            for nombre in ("temario.md", "fuentes.md"):
                _copiar(self.obra / rutas.LIBRO / nombre, real / nombre)
            with self.db:
                cola.guardar_meta(self.db, clave, json.dumps({
                    "firma": self.estado["temario"], "estado": "propuesto",
                    "token": secrets.token_hex(8), "ruta": str(real / "temario.md")}))
            return False
        if previo.get("estado") != "aprobado":
            return False
        # Vale el temario como esté ahora: se puede haber editado antes de aprobarlo.
        for nombre in ("temario.md", "fuentes.md"):
            _copiar(real / nombre, self.obra / rutas.LIBRO / nombre)
        libro_json = self.obra / rutas.LIBRO / "libro.json"
        datos = _leer_json(libro_json)
        unidades = obra.leer_temario((real / "temario.md").read_text("utf-8"))
        datos["unidades"] = {str(n): u["nombre"] for n, u in unidades.items()}
        _escribir_json(libro_json, datos)
        return True

    # ── 3. Libro, por unidad ─────────────────────────────────────────────────

    def unidades(self) -> tuple[dict, dict]:
        base = self.obra / rutas.LIBRO
        unidades = obra.leer_temario((base / "temario.md").read_text("utf-8"))
        return unidades, obra.filas_de_fuentes((base / "fuentes.md").read_text("utf-8"))

    def pendientes_de_redactar(self) -> list[tuple[int, dict, str]]:
        unidades, filas = self.unidades()
        pendientes = []
        for n, u in sorted(unidades.items()):
            firma = obra.firma_de_unidad(u, filas, self.obra / rutas.APUNTES)
            if (self.estado["unidades"].get(str(n)) != firma
                    or set(u["temas"]) - set(obra.temas_escritos(self.obra / rutas.LIBRO, n))):
                pendientes.append((n, u, firma))
        return pendientes

    def escribir_unidad(self, n: int, unidad: dict, firma: str) -> None:
        base = self.obra / rutas.LIBRO
        existentes = obra.temas_escritos(base, n)
        for numero in set(existentes) - set(unidad["temas"]):
            existentes.pop(numero).unlink()
        antes = obra.palabras(existentes.values())
        previas = _leer_json(base / "figuras.json")
        _, filas = self.unidades()
        citados = sorted(set(obra.IDENTIFICADOR.findall(
            " ".join(filas.get(t, "") for t in unidad["temas"]))))
        estilo = ""
        ejemplo = (self.config.get("redaccion") or {}).get("ejemplo_estilo")
        if ejemplo and Path(ejemplo).expanduser().is_file():
            _copiar(Path(ejemplo).expanduser(), self.obra / "referencia" / "estilo.md")
            estilo = (" En referencia/estilo.md hay un tema de otro libro del usuario, como "
                      "referencia de tono y profundidad: la estructura la define SKILL.md y su "
                      "contenido no se usa.")
        cambiadas: dict = {}

        def validar(copia):
            obra.controlar_unidad(copia / rutas.LIBRO, n, unidad, antes)
            figuras = _leer_json(copia / rutas.LIBRO / "figuras.json")
            cambiadas.clear()
            cambiadas.update({k: v for k, v in figuras.items() if previas.get(k) != v})
            if ajenas := [k for k in cambiadas if not k.startswith(f"u{n}-")]:
                raise ErrorRedaccion(f"Las figuras de esta unidad tienen que empezar con "
                                     f"u{n}-: {', '.join(ajenas)}")

        log.info("%s: redactando la Unidad %d", self.nombre, n)
        copia, texto = self.paso(pedidos.UNIDAD.format(
            materia=self.nombre, unidad=n, nombre=unidad["nombre"],
            verificacion=pedidos.VERIFICACION.replace("{unidad}", str(n)),
            temas="\n".join(unidad["temas"].values()),
            apuntes=(", ".join(f"{rutas.APUNTES}/{c}.md" for c in citados)
                     or f"{rutas.APUNTES}/"),
            estilo=estilo, existente=("Ya hay una versión de esta unidad en 4_libro/: actualizala "
                                      "integrando lo nuevo, sin perder contenido."
                                      if existentes else "")), validar)
        shutil.rmtree(base / f"U{n}", ignore_errors=True)
        shutil.copytree(copia / rutas.LIBRO / f"U{n}", base / f"U{n}")
        _reemplazar(copia / rutas.VERIFICACION / f"U{n}", self.obra / rutas.VERIFICACION / f"U{n}")
        _escribir_json(base / "figuras.json", {**previas, **cambiadas})
        self.estado["unidades"][str(n)] = firma
        self.informes.append(f"Unidad {n}: {texto}")
        self.guardar()

    # ── 4. Control de calidad ────────────────────────────────────────────────

    def retocar(self, pedido: str) -> str:
        """Un paso que corrige el libro entero sin perder temas ni contenido."""
        base = self.obra / rutas.LIBRO
        unidades, _ = self.unidades()
        temas = {t for u in unidades.values() for t in u["temas"]}
        antes = obra.palabras(obra.temas_escritos(base).values())

        def validar(copia):
            escritos = obra.temas_escritos(copia / rutas.LIBRO)
            if set(escritos) != temas:
                raise ErrorRedaccion("Cambió la lista de temas del libro")
            if obra.palabras(escritos.values()) < 0.8 * antes:
                raise ErrorRedaccion("El libro quedó con mucho menos contenido que antes")
            for p in base.glob("U*/[rg]*.md"):
                if not (copia / rutas.LIBRO / p.relative_to(base)).is_file():
                    raise ErrorRedaccion(f"Se borró {p.relative_to(base)}")

        copia, texto = self.paso(pedido, validar)
        for n in unidades:
            shutil.rmtree(base / f"U{n}")
            shutil.copytree(copia / rutas.LIBRO / f"U{n}", base / f"U{n}")
        _reemplazar(copia / rutas.VERIFICACION, self.obra / rutas.VERIFICACION)
        for nombre in ("figuras.json", "libro.json"):
            if (copia / rutas.LIBRO / nombre).is_file():
                _copiar(copia / rutas.LIBRO / nombre, base / nombre)
        return texto

    def armar(self) -> None:
        for intento in range(CORRECCIONES + 1):
            try:
                self.construir(self.obra, self.libro)
                return
            except libro.ErrorContenido as e:
                if intento == CORRECCIONES:
                    raise
                log.warning("%s: no pasó el control, pido una corrección: %s", self.nombre, e)
                texto = self.retocar(pedidos.CORRECCION.format(
                    materia=self.nombre, problema=e,
                    verificacion=pedidos.VERIFICACION.replace("{unidad}", "<n>")))
                self.informes.append(f"Corregido tras el control de calidad: {texto}")

    def controlar_calidad(self, publicadas: dict) -> None:
        self.armar()
        if self.estado.get("revisado") == _huella_del_libro(self.obra):
            return
        cambiadas = [n for n, firma in sorted(self.estado["unidades"].items(), key=lambda x: int(x[0]))
                     if publicadas.get(n) != firma]
        log.info("%s: revisión visual", self.nombre)
        texto = self.retocar(pedidos.REVISION.format(
            materia=self.nombre, pdf=f"{self.libro}.pdf",
            unidades=", ".join(cambiadas) or "todas"))
        self.informes.append(f"Revisión visual: {texto}")
        self.armar()
        self.estado["revisado"] = _huella_del_libro(self.obra)
        self.guardar()

    # ── Recorrido completo ───────────────────────────────────────────────────

    def avanzar(self, objetivo: set | None = None, tope: int | None = None,
                reconstruir: bool = False) -> tuple[str, set]:
        """Lleva la materia lo más lejos que se pueda. Devuelve (resultado, clases usadas).

        resultado: publicado | sin_cambios | esperando_temario | apuntes_pendientes"""
        skill_nombre = SKILLS.get(self.datos.get("tipo"))
        if not skill_nombre:
            raise ErrorRedaccion(f"La redacción automática todavía no admite materias de tipo "
                                 f"{self.datos.get('tipo')!r}")
        skill = CARPETA_SKILLS / skill_nombre / "SKILL.md"
        if not skill.is_file():
            raise ErrorRedaccion(f"Falta la skill {skill}")
        publicados = set(obra.temas_escritos(self.dir / rutas.LIBRO))
        actualizar = bool(publicados) and not reconstruir
        self.clases, omitidos = obra.inventario(self.db, self.dir, self.datos)
        objetivo = set(self.clases) if objetivo is None else set(objetivo)
        if desconocidas := objetivo - set(self.clases):
            raise ErrorRedaccion("Nada de lo aprobado se puede leer para redactar: "
                                 + ", ".join(sorted(desconocidas)))
        self.abrir_obra(actualizar)
        self.preparados = obra.preparar(self.dir, self.clases, omitidos, skill, self.obra)
        self.informes = self.estado.setdefault("informes", [])

        usadas, faltan = set(), False
        for ident in sorted(objetivo):
            if not self.apunte_al_dia(ident):
                if tope is not None and self.apuntes_escritos >= tope:
                    faltan = True
                    continue
                if not self.escribir_apunte(ident):
                    if reconstruir:
                        continue
                    raise ErrorRedaccion(f"La clase {ident} no tiene material legible")
            usadas.add(ident)
        # El primer libro espera a tener todos los apuntes, para proponer un solo temario.
        if not usadas or (faltan and not actualizar):
            return "apuntes_pendientes", set()

        self.actualizar_temario(publicados if actualizar else set())
        if not actualizar and not self.temario_aprobado():
            return "esperando_temario", set()

        publicadas = (_leer_json(self.dir / rutas.LIBRO / "proceso.json").get("unidades", {})
                      if actualizar else {})
        for n, unidad, firma in self.pendientes_de_redactar():
            self.escribir_unidad(n, unidad, firma)
        unidades, _ = self.unidades()
        for raiz in (self.obra / rutas.LIBRO, self.obra / rutas.VERIFICACION):
            for carpeta in raiz.glob("U*"):
                if int(carpeta.name[1:]) not in unidades:
                    shutil.rmtree(carpeta)
        if actualizar and self.estado["unidades"] == publicadas:
            shutil.rmtree(self.trabajo, ignore_errors=True)
            return "sin_cambios", usadas
        self.controlar_calidad(publicadas)
        self.resumen = self.describir()
        aplicar(self.obra, self.dir, self.libro,
                {"temario": self.estado["temario"], "unidades": self.estado["unidades"]})
        with self.db:
            cola.guardar_meta(self.db, f"publicar:{self.nombre}", "1")
        shutil.rmtree(self.trabajo, ignore_errors=True)
        return "publicado", usadas

    def describir(self) -> str:
        antes = obra.temas_escritos(self.dir / rutas.LIBRO)
        despues = obra.temas_escritos(self.obra / rutas.LIBRO)
        titulo = lambda p: p.read_text("utf-8").strip().split("\n")[0].lstrip("# ").strip()
        nuevos = [titulo(p) for t, p in despues.items() if t not in antes]
        cambiados = [titulo(p) for t, p in despues.items()
                     if t in antes and p.read_bytes() != antes[t].read_bytes()]
        lineas = [f"📘 {self.nombre}: libro actualizado"]
        if self.estado["modo"] == "nuevo":
            lineas.append(f"{len(despues)} temas en {len(self.unidades()[0])} unidades")
        else:
            if nuevos:
                lineas.append("Temas nuevos: " + "; ".join(nuevos))
            if cambiados:
                lineas.append("Temas modificados: " + "; ".join(cambiados))
        return "\n".join([*lineas, "", *self.informes])

    def progreso(self) -> str:
        """Una línea sobre lo hecho, para avisar un corte."""
        estado = _leer_json(self.trabajo / "obra.json")
        clases = getattr(self, "clases", {})
        hechos = sum(self.apunte_al_dia(c) for c in clases)
        partes = [f"apuntes {hechos}/{len(clases)}",
                  "temario listo" if estado.get("temario") else "temario pendiente"]
        temario = self.obra / rutas.LIBRO / "temario.md"
        if estado.get("temario") and temario.is_file():
            total = len(obra.leer_temario(temario.read_text("utf-8")))
            partes.append(f"unidades redactadas {len(estado.get('unidades', {}))}/{total}")
        return f"{self.nombre}: " + ", ".join(partes)


def aplicar(trabajo: Path, materia_dir: Path, nombre: str, proceso: dict) -> None:
    """Pasa el resultado a la materia, guardando antes la versión que había."""
    sello = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    anterior = materia_dir / rutas.ANTERIOR / sello
    real = materia_dir / rutas.LIBRO
    if any(real.glob("U*/*.md")):
        # Sin lo oculto: la obra en curso vive dentro de 4_libro.
        shutil.copytree(real, anterior / rutas.LIBRO,
                        ignore=shutil.ignore_patterns("__pycache__", ".*"))
        for extension in (".pdf", ".md"):
            if (materia_dir / f"{nombre}{extension}").is_file():
                shutil.copy(materia_dir / f"{nombre}{extension}", anterior)
    verificacion = materia_dir / rutas.VERIFICACION
    for vieja in [*real.glob("U*"), materia_dir / rutas.FIG, *verificacion.glob("U*")]:
        shutil.rmtree(vieja, ignore_errors=True)
    base = trabajo / rutas.LIBRO
    temas = list(base.glob("U*/*.md"))
    figuras = {base / "fig" / m for p in temas
               for m in re.findall(r"\]\(\.\./fig/([\w.-]+)\)", p.read_text("utf-8"))}
    fijos = [base / n for n in ("temario.md", "fuentes.md", "libro.json", "figuras.json")]
    scripts = sorted((trabajo / rutas.VERIFICACION).glob("U*/verificar_*.py"))
    for origen in [*temas, *scripts, *sorted(figuras), *fijos]:
        if origen.is_file() and not origen.is_symlink():
            _copiar(origen, materia_dir / origen.relative_to(trabajo))
    for extension in (".pdf", ".md"):
        shutil.copy(trabajo / f"{nombre}{extension}", materia_dir / f"{nombre}{extension}")
    _escribir_json(real / "proceso.json", proceso)
    copias = sorted(p for p in (materia_dir / rutas.ANTERIOR).glob("*")
                    if not p.name.endswith("-temario"))
    for vieja in copias[:-COPIAS_ANTERIORES]:
        shutil.rmtree(vieja)
    carpetas.escribir_leeme(materia_dir)


# ── Corridas ─────────────────────────────────────────────────────────────────

def unidades_pendientes(db, config: dict, solo: str | None = None) -> list[tuple]:
    """[(materia, items aprobados)]. Lecturas, consignas y guías se excluyen acá
    aunque estén aprobadas."""
    grupos: dict[tuple, list] = {}
    for n in sorted(cola.en_estado(db, "aprobado"),
                    key=lambda n: (n["aprobacion_id"] or 0, n["id"])):
        grupos.setdefault((n["campus"], n["curso_id"]), []).append(n)
    resultado = []
    for (campus, curso_id), items in grupos.items():
        materia = next((m for m in config["materias"]
                        if (m["campus"], m["curso_id"]) == (campus, curso_id)), None)
        if not materia or (solo and materia["nombre"] != solo):
            continue
        fuera = aprobaciones.excluir(db, items)
        if items := [n for n in items if n["id"] not in fuera]:
            resultado.append((materia, items))
    return resultado


def publicar_redactados(db, config) -> bool:
    """Copia a Drive lo redactado que falte publicar (no usa Claude)."""
    bien = True
    for materia in config["materias"]:
        nombre = materia["nombre"]
        ids = [n["id"] for n in cola.en_estado(db, "redactado")
               if (n["campus"], n["curso_id"]) == (materia["campus"], materia["curso_id"])]
        if not ids and cola.leer_meta(db, f"publicar:{nombre}") != "1":
            continue
        try:
            entrega = publicar.publicar_libro(carpetas.carpeta_de(materia, config),
                                              publicar.carpeta_destino(config))
        except OSError as e:
            bien = False
            log.error("%s: no se publicó: %s", nombre, e)
            with db:
                salud.registrar(db, f"publicar:{nombre}", f"publicar {nombre} en Drive",
                                False, e)
            continue
        with db:
            cola.cambiar_estado(db, ids, "publicado")
            cola.guardar_meta(db, f"publicar:{nombre}", "0")
            salud.registrar(db, f"publicar:{nombre}", "", True)
            cola.agregar_aviso(db, f"publicado:{nombre}:{datetime.now().isoformat()}",
                               f"{'☁️' if entrega.subida == 'subido' else '⚠️'} {nombre}: "
                               f"{entrega.resumen()}, Estudio/{entrega.carpeta.name}/")
    return bien


def _anotar_fallo(db, nombre: str, e: Exception, ids=()) -> str:
    motivo = getattr(e, "motivo", "")
    log.error("%s: %s", nombre, e)
    with db:
        for i in ids:
            cola.anotar_error(db, i, str(e))
        salud.registrar(db, f"redactar:{nombre}", f"redacción de {nombre}", False, e,
                        sesion=motivo == "sesion")
    return motivo


def _terminar(db, ctx: Materia, resultado: str, ids: list) -> None:
    with db:
        if resultado == "publicado":
            cola.marcar_redactado(db, ids)
            cola.agregar_aviso(db, f"redaccion:{ctx.nombre}:{datetime.now().isoformat()}",
                               ctx.resumen)
        elif resultado == "sin_cambios":
            cola.marcar_redactado(db, ids)
            cola.cambiar_estado(db, ids, "publicado")
            cola.agregar_aviso(db, f"sin_cambios:{ctx.nombre}:{datetime.now().isoformat()}",
                               f"{ctx.nombre}: lo nuevo no cambia el libro.")
        salud.registrar(db, f"redactar:{ctx.nombre}", "", True)


ERRORES = (ErrorRedaccion, libro.ErrorLibro, OSError, ValueError)


def redactar(db, config, solo=None, claude=claude_cli.ejecutar,
             construir=libro.construir) -> bool:
    """La corrida de las 21:30: lo aprobado."""
    bien = publicar_redactados(db, config)
    if cola.leer_meta(db, PAUSA) == "1":
        log.info("La redacción automática está en pausa")
        return bien
    tope = int((config.get("redaccion") or {}).get("max_clases_por_corrida", MAXIMO_CLASES))
    for materia, items in unidades_pendientes(db, config, solo):
        nombre = materia["nombre"]
        if cola.leer_meta(db, f"reconstruir:{nombre}") == "1":
            continue                       # la sigue --reanudar
        if tope <= 0:
            break
        ctx = Materia(db, config, materia, claude, construir)
        try:
            de_clase = {n["id"]: obra.clase_de_item(ctx.dir, n) for n in items}
            with rutas.registro_de_materia(nombre):
                resultado, usadas = ctx.avanzar(set(de_clase.values()), tope)
        except ERRORES as e:
            bien = False
            motivo = _anotar_fallo(db, nombre, e, [n["id"] for n in items])
            aclaracion = {"limite": "Claude llegó al límite de uso.",
                          "sesion": "Revisá la sesión de Claude Code (/login)."
                          }.get(motivo, str(e)[:600])
            with db:
                cola.agregar_aviso(
                    db, f"pendiente:{nombre}:{datetime.now():%Y-%m-%d}",
                    f"{nombre}: no se terminó de redactar. {aclaracion}\n"
                    "Sigue en la próxima corrida de las 21:30, desde donde quedó.")
            if motivo in ("limite", "sesion"):
                break                      # el resto fallaría igual
            tope -= max(ctx.apuntes_escritos, 1)
            continue
        tope -= ctx.apuntes_escritos
        _terminar(db, ctx, resultado, [i for i, c in de_clase.items() if c in usadas])
        bien = publicar_redactados(db, config) and bien
    return bien


def pedir_reconstruccion(db, config, nombres: list) -> None:
    conocidas = {m["nombre"]: m for m in config["materias"]}
    if faltan := [n for n in nombres if n not in conocidas]:
        raise ValueError(f"No existen en materias.yaml: {', '.join(faltan)}")
    for nombre in nombres:
        shutil.rmtree(carpetas.carpeta_de(conocidas[nombre], config) / rutas.REDACCION,
                      ignore_errors=True)
    with db:
        for nombre in nombres:
            cola.guardar_meta(db, f"reconstruir:{nombre}", "1")
            cola.guardar_meta(db, f"temario:{nombre}", "{}")
            salud.registrar(db, f"redactar:{nombre}", "", True)
        cola.guardar_meta(db, "tanda", json.dumps(nombres))


def reanudar(db, config, claude=claude_cli.ejecutar, construir=libro.construir) -> bool:
    """Sigue las reconstrucciones pedidas, desde donde hayan quedado."""
    bien = publicar_redactados(db, config)
    for materia in config["materias"]:
        nombre = materia["nombre"]
        if cola.leer_meta(db, f"reconstruir:{nombre}") != "1":
            continue
        fallas = db.execute("SELECT fallos FROM salud WHERE clave=?",
                            (f"redactar:{nombre}",)).fetchone()
        sesion_o_limite = cola.leer_meta(db, "limite_avisado") == "1"
        if fallas and fallas["fallos"] >= FALLOS_MAXIMOS and not sesion_o_limite:
            log.error("%s: reconstrucción detenida tras %d fallos", nombre, fallas["fallos"])
            bien = False
            continue
        ctx = Materia(db, config, materia, claude, construir)
        try:
            with rutas.registro_de_materia(nombre):
                resultado, _ = ctx.avanzar(reconstruir=True)
        except ERRORES as e:
            bien = False
            if getattr(e, "motivo", "") == "limite":
                log.warning("%s: límite de uso de Claude", nombre)
                if ctx.llamadas_ok or cola.leer_meta(db, "limite_avisado") != "1":
                    with db:
                        cola.agregar_aviso(
                            db, f"limite:{datetime.now().isoformat()}",
                            "⏸ Llegué al límite de uso de Claude. Lo hecho quedó guardado.\n"
                            f"{ctx.progreso()}\n"
                            "Reintento solo cada 30 minutos y sigo desde acá.")
                        cola.guardar_meta(db, "limite_avisado", "1")
                break
            _anotar_fallo(db, nombre, e)
            with db:
                cola.guardar_meta(db, "limite_avisado", "0")
                cola.agregar_aviso(
                    db, f"reconstruir:{nombre}:{datetime.now().isoformat()}",
                    f"{nombre}: falló la reconstrucción. {str(e)[:600]}\n{ctx.progreso()}")
            continue
        with db:
            cola.guardar_meta(db, "limite_avisado", "0")
        if resultado == "publicado":
            ids = [n["id"] for materia_, items in unidades_pendientes(db, config, nombre)
                   for n in items]
            _terminar(db, ctx, resultado, ids)
            with db:
                cola.guardar_meta(db, f"reconstruir:{nombre}", "0")
        bien = publicar_redactados(db, config) and bien
    _avisar_tanda(db)
    return bien


def _avisar_tanda(db) -> None:
    nombres = json.loads(cola.leer_meta(db, "tanda") or "[]")
    if nombres and all(cola.leer_meta(db, f"reconstruir:{n}") == "0"
                       and cola.leer_meta(db, f"publicar:{n}") == "0" for n in nombres):
        with db:
            cola.agregar_aviso(db, f"tanda:{datetime.now().isoformat()}",
                               "✅ Libros reconstruidos y copiados a Drive: "
                               + ", ".join(nombres)
                               + "\nLa redacción de las 21:30 vuelve a estar activa.")
            cola.guardar_meta(db, PAUSA, "0")
            cola.guardar_meta(db, "tanda", "[]")


def simular(db, config, solo=None) -> None:
    for materia, items in unidades_pendientes(db, config, solo):
        print(f"{materia['nombre']} (aprobado): " + "; ".join(n["titulo"] for n in items))
    for materia in config["materias"]:
        if cola.leer_meta(db, f"reconstruir:{materia['nombre']}") != "1":
            continue
        ctx = Materia(db, config, materia, None, None)
        ctx.clases, _ = obra.inventario(db, ctx.dir, materia)
        temario = json.loads(cola.leer_meta(db, f"temario:{ctx.nombre}") or "{}")
        print(f"Reconstrucción · {ctx.progreso()}"
              + (f" ({temario['estado']})" if temario else ""))
    if cola.leer_meta(db, PAUSA) == "1":
        print("La redacción de las 21:30 está en pausa")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--materia")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--simular", action="store_true")
    g.add_argument("--reconstruir", nargs="+", metavar="MATERIA")
    g.add_argument("--reanudar", action="store_true")
    g.add_argument("--aprobar-temario", nargs="+", metavar="MATERIA")
    g.add_argument("--pausar", action="store_true")
    g.add_argument("--activar", action="store_true")
    args = p.parse_args()

    rutas.registrar_en("redactar")
    try:
        config = vigilante.cargar_config()
        db = cola.abrir(rutas.BASE_DE_DATOS)
        if args.simular:
            simular(db, config, args.materia)
            return 0
        if args.pausar or args.activar:
            with db:
                cola.guardar_meta(db, PAUSA, "1" if args.pausar else "0")
            log.info("Redacción automática %s", "en pausa" if args.pausar else "activada")
            return 0
        if args.aprobar_temario:
            for nombre in args.aprobar_temario:
                if not aprobaciones.aprobar_temario(db, nombre):
                    log.error("%s: no hay un temario propuesto", nombre)
                    return 1
                log.info("%s: temario aprobado", nombre)
            return 0
        if args.reanudar and not any(
                cola.leer_meta(db, f"reconstruir:{m['nombre']}") == "1"
                for m in config["materias"]):
            return 0                       # nada pendiente: sin ruido en el log
        candado = rutas.candado("redactar")
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("Ya hay otra redacción en curso")
            return 3
        if args.reconstruir:
            pedir_reconstruccion(db, config, args.reconstruir)
        if args.reconstruir or args.reanudar:
            bien = reanudar(db, config)
        else:
            bien = redactar(db, config, args.materia)
        aprobaciones.pedir_sin_fallar(db)          # temarios propuestos
        vigilante.avisar(db, config, telegram_bot.enviar)
        return 0 if bien else 1
    except Exception as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
