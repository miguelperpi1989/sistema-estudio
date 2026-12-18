---
name: libro-de-estudio-datos
description: Convierte las clases procesadas (transcripciones, capturas y diapositivas) de una materia de datos, programación o conceptual en un libro de estudio por tema, conciso y limpio, en PDF y Markdown. Usar al pedir libro, apunte final o material de estudio de materias como Data Analytics, Power BI, SQL, Bases de Datos o Programación. Para matemática y estadística usar libro-de-estudio.
---

# Libro de estudio para materias de datos

Variante de `libro-de-estudio`. Organizado **por tema** (no por clase), explicado, conciso y limpio de meta-información.

## Carpetas de la materia

En la raíz van solo `<Materia>_Libro.pdf` y `.md`, `materia.md` y `LEEME.md` (generado automáticamente), más estas carpetas: `1_catedra/` (lo que viene del campus: `pdfs/`, programa, cronograma, links, `clases.txt`), `2_procesamiento/<ID>/` (video, audio, transcripciones, capturas), `3_apuntes/`, `4_libro/` (temario, fuentes, temas, figuras; programas propios en `4_libro/scripts/`) y `_archivo/` (versiones viejas). No dejar nada fuera: ni `.py`, ni logs, ni entornos, ni `build/`.

## Entradas

- `materia.md`: **obligatorio**; manda sobre esta skill en alcance y preferencias.
- `3_apuntes/<ID>.md`: **fuente principal del libro**. Un apunte por clase (etapa 1, materia prima con referencias `[▶ ID mm:ss]`, 📄, ⚠️ y `[?]`); si falta, se escribe antes que el libro.
- `2_procesamiento/<ID>/transcripcion_limpia.md`, `secciones.md`, `capturas_utiles.txt`, `capturas/`: para escribir el apunte y resolver dudas.
- `1_catedra/pdfs/`: diapositivas de las clases. Las lecturas complementarias solo si `materia.md` las incluye.

La transcripción es automática: contrastar términos, siglas y números con las diapositivas (por ejemplo, "B" y "V" se confunden). `secciones.md` es orientativo.

## Reglas

1. Lo que se dio en clase manda, con el alcance con que se dio. No inventar.
2. **Sin consignas, actividades ni guías**, salvo que el usuario las pida. Nunca resolver una actividad evaluada sin pedido explícito.
3. Cero meta-información: sin minutos, videos, archivos, "el profesor" ni charla de la clase. Sin nombres de estudiantes.
4. Si la materia prima tiene un error, el libro dice la versión correcta; anotarlo en `4_libro/fuentes.md` con el motivo y **avisar al usuario**, que puede ser evaluado según la diapositiva.
5. Español rioplatense, párrafos de 2 a 4 líneas, 1 a 3 páginas por tema.

## Estructura de cada tema (`4_libro/U<n>/<n>.<m>-<slug>.md`)

Título `## <n>.<m> Nombre` (sin formato Markdown en el título), y según corresponda:

- **Idea.** Qué problema resuelve.
- `::: definicion` el concepto.
- `::: metodo` (se muestra "Cómo se aplica") pasos numerados.
- **Todo ejemplo declara su origen**, siempre con una de estas dos cajas:
  - `::: ejemplo clase` (se muestra "Ejemplo de clase"): la situación y sus datos se dieron en la clase o en su material.
  - `::: ejemplo ilustrativo` (se muestra "Ejemplo ilustrativo"): armado o completado para el libro, incluidos los casos de clase con datos supuestos. Ante la duda, ilustrativo.
  - El rótulo no menciona videos ni archivos.
- El código va en bloque con su lenguaje (` ```python `, ` ```dax `, ` ```sql `…), **ejecutado**, con su salida real.
- Tabla de comparación para conceptos que se confunden.
- `::: ojo` el error frecuente.

## Verificación de código (paso fijo del control de calidad)

- Todo bloque Python se ejecuta.
- DAX: cada resultado se recalcula con pandas sobre los mismos datos del ejemplo, en `4_libro/scripts/verificacion/U<n>/verificar_<n.m>.py` (y `verificar_repaso.py`), con `comprobar("resultado como figura en el libro", calculado)` o `comprobar_fila(…)` para filas de tablas. Si no coincide, se corrige el libro.
- Lo ejecuta el armador, aislado (`~/sistema-estudio/codigo/pipeline/verificar.py`); si algo falla, no se publica. A mano: `cd ~/sistema-estudio/codigo && ../.venv/bin/python -m pipeline.verificar "<carpeta de la materia>"`.

## Cierre de unidad

`resumen.md` (`## Glosario de la Unidad n`) y `repaso.md` (`## Repaso de la Unidad n`, preguntas; `<!--resoluciones-->`; `## Respuestas`). Sin práctica.

## Figuras y build

El armador es común a todas estas materias (`~/sistema-estudio/codigo/pipeline/libro.py`): no se escribe código por materia.

- En capturas de un programa (Power BI u otro) se recorta solo la parte que se explica, nunca la ventana completa.
- `4_libro/figuras.json`: recortes de las diapositivas (sin logos, títulos ni cámaras), que el armador guarda en `4_libro/fig/`. Formato: `{"nombre": {"pdf": "1_catedra/pdfs/x.pdf", "pagina": 3, "caja": [x0, y0, x1, y1]}}` o `{"nombre": {"imagen": "2_procesamiento/_material/.../d001-1.png"}}`, con la caja en fracciones. Epígrafe: *Figura 1.1. …*
- `4_libro/libro.json`: `{"titulo": "...", "subtitulo": "...", "unidades": {"1": "Nombre"}}`.
- Generar y publicar: `cd ~/sistema-estudio/codigo && ../.venv/bin/python -m pipeline.libro "<carpeta de la materia>"` (crea `<Carpeta>_Libro.pdf` y `.md`).
- No usar el signo `$` como moneda: se interpreta como fórmula.
- **Último paso, obligatorio en toda materia:** publicar en Google Drive (`Estudio/<carpeta de la materia>/`) el PDF, el `.md` y sus figuras, ejecutando `~/sistema-estudio/.venv/bin/python ~/sistema-estudio/codigo/publicar.py <carpeta de la materia>`. El build lo llama al terminar, solo cuando es completo (sin unidades como argumento).

## Flujo

1. Apunte por clase en `3_apuntes/`. 2. `4_libro/temario.md` (temas ordenados según las clases) y `4_libro/fuentes.md`; antes del primer libro, mostrar el temario y esperar el OK. 3. Redacción por tema desde los apuntes, con ejemplos dentro del tema y repaso por unidad. 4. Figuras. 5. Build.

El sistema automático (`~/sistema-estudio`, `codigo/pipeline/redactar.py`) sigue estos mismos pasos.
6. Control: revisar las páginas como imagen, buscar restos (`$`, `:::`, `[?]`, `.pdf`), verificar índice y cuentas.
7. Reporte corto: temas, páginas, correcciones hechas y qué revisar. No pegar el contenido en el chat.
