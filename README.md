# Sistema de estudio: de las clases grabadas a libros de estudio, con IA local y Claude

**Un pipeline automático que vigila un campus virtual, procesa las clases en video en la propia computadora y redacta con Claude un libro de estudio por materia, verificado y publicado en Google Drive.**

`Python` · `Ollama` · `Whisper (MLX)` · `Claude Code` · `SQLite` · `API de Telegram` · `API de Google Drive` · `launchd` · `unittest`

## Qué problema resuelve

Las clases de un curso en línea llegan como videos de dos horas, presentaciones y PDF dispersos en un campus Moodle y en carpetas de Drive. Convertirlas en un material de estudio ordenado lleva más tiempo que la clase misma.

El sistema automatiza ese trabajo de punta a punta: detecta el material nuevo, lo procesa sin enviar los videos a ningún servicio externo, pide una aprobación humana y redacta un libro por temas, con el código de los ejemplos ejecutado y verificado.

**Resultados en uso real:** tres libros generados y publicados (Data Analytics, 99 páginas; Power BI, 98 páginas; Cálculo, 83 páginas). El sistema corre de forma automática tres veces por día.

## Cómo funciona

```mermaid
flowchart TD
    A[Campus Moodle<br>y Google Drive] -->|vigilante.py| B[Cola en SQLite]
    B -->|descarga| C[Videos, PDF<br>y presentaciones]
    C -->|Whisper + Ollama<br>local| D[Transcripción limpia,<br>secciones y capturas]
    D -->|Telegram| E{Aprobación<br>humana}
    E -->|aprobado| F[Claude Code<br>apunte por clase]
    F --> G[Libro por temas]
    G -->|control de calidad<br>y ejecución del código| H[PDF en<br>Google Drive]
```

1. **Detección** (`vigilante.py`): consulta el campus mediante la API de Moodle y las carpetas de Drive declaradas. Lo nuevo entra en una cola en SQLite con su estado (`pendiente`, `descargado`, `publicado`, `no_disponible`, etc.).
2. **Descarga** (`pipeline/descarga.py`): descarga reanudable, con verificación de tamaño y reintentos acotados.
3. **Procesamiento local** (`pipeline/video.py`, `pipeline/texto.py`): el audio se transcribe con Whisper sobre MLX y las capturas se toman cuando cambia la pantalla (hash perceptual). Un modelo de Ollama limpia la transcripción, la divide en secciones y clasifica las capturas. Ningún video sale de la computadora.
4. **Aprobación** (`aprobaciones.py`, `telegram_bot.py`): cada clase lista se envía por Telegram con botones (aprobar, excluir, más tarde). Nada se redacta sin aprobación.
5. **Redacción** (`pipeline/redactar.py`, `pipeline/pedidos.py`): Claude Code se ejecuta en modo no interactivo y restringido (sin comandos, sin web, sin servidores MCP, con acceso solo a la carpeta de trabajo). Primero redacta un apunte por clase, luego un temario que también se aprueba por Telegram, y finalmente el libro, unidad por unidad. Las instrucciones de estilo están en [`skills/libro-de-estudio-datos`](skills/libro-de-estudio-datos/SKILL.md).
6. **Control de calidad** (`pipeline/obra.py`, `pipeline/verificar.py`): se buscan marcas pendientes, minutos de video olvidados y referencias rotas, y se clasifican los ejemplos ("de clase" o "ilustrativo"). Además, se ejecuta el código Python de los ejemplos en un entorno aislado y se recalculan las medidas DAX con pandas para comprobar los resultados.
7. **Publicación** (`pipeline/libro.py`, `publicar.py`): se arma el PDF y se copia a Google Drive, con comprobación de la subida.

La orquestación (`ciclo.py`) corre con `launchd` al iniciar sesión, a las 12:30 y a las 21:30. Un servicio aparte retoma las redacciones interrumpidas (por ejemplo, por el límite de uso) y otro mantiene activo el bot de Telegram.

## Decisiones de diseño

- **Privacidad y costo:** la transcripción y el análisis de los videos se hacen con modelos locales. A Claude solo llega texto ya procesado.
- **Humano en el circuito:** dos puntos de aprobación (la clase y el temario) evitan redactar material incorrecto o no deseado.
- **Idempotencia:** cada paso guarda su resultado y no se repite. Si una corrida se corta, la siguiente continúa donde quedó.
- **Mínimo privilegio:** las credenciales se guardan en el Llavero de macOS, nunca en archivos. Claude corre con herramientas de lectura y edición únicamente.
- **Verificación antes de publicar:** un libro con código que no corre no se publica.

## Estructura

```
sistema-estudio/
├── codigo/
│   ├── vigilante.py          Detección de novedades en el campus y en Drive
│   ├── cola.py               Cola de trabajo en SQLite
│   ├── aprobaciones.py       Pedidos de aprobación y respuestas por Telegram
│   ├── ciclo.py              Pasada completa (lo que corre launchd)
│   ├── publicar.py           Entrega en Google Drive
│   ├── adaptadores/          Moodle (API) y Google Drive
│   ├── pipeline/             Descarga, procesamiento, redacción, verificación y armado del libro
│   ├── launchd/              Instalación de los servicios automáticos
│   └── tests/                107 pruebas sin red (unittest)
├── config/
│   ├── materias.ejemplo.yaml Configuración de ejemplo
│   └── requirements*.txt     Dependencias
└── skills/                   Instrucciones de redacción para Claude
```

## Cómo usarlo

Requiere macOS con Apple Silicon, Python 3.12, [Ollama](https://ollama.com) y [Claude Code](https://claude.com/claude-code).

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r config/requirements.txt
cp config/materias.ejemplo.yaml config/materias.yaml   # completar campus y materias
cd codigo
../.venv/bin/python configurar_credenciales.py         # campus, Telegram y Drive, en el Llavero
../.venv/bin/python vigilante.py --listar-cursos
../.venv/bin/python ciclo.py                           # una pasada completa a mano
../.venv/bin/python launchd/servicios.py instalar      # dejarlo automático
```

Pruebas (no usan red):

```bash
cd codigo
../.venv/bin/python -m unittest tests.test_vigilante tests.test_descarga tests.test_procesar tests.test_publicar tests.test_aprobaciones tests.test_ciclo tests.test_redactar
```

Tres pruebas de verificación de código requieren además el entorno aislado: `python3.12 -m venv .venv-verificacion` e instalar `config/requirements-verificacion.txt`.

## Alcance y uso responsable

- El sistema está pensado para uso personal, con las credenciales propias del estudiante en el campus.
- El material de cátedra (videos, PDF, presentaciones) y los libros generados **no forman parte del repositorio**.

## Sobre el desarrollo

El sistema se desarrolló con asistencia de IA (Claude Code): el diseño, los requisitos, las decisiones y la validación en uso real son del autor, y la mayor parte del código se escribió con asistencia del modelo.

## Autor

**Miguel Perpiñá** · Estudiante de Ciencia de Datos · Rosario, Argentina
