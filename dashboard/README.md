# Dashboard de monitoreo

Panel web que lee la base compartida del hub (`~/.claude-projects-hub/hub.db`) en
**solo lectura** y muestra el estado de orquestación de Nexus:

- 📊 **Métricas** globales — tareas abiertas, lo que te necesita, requerimientos abiertos,
  pendientes.
- 🗂️ **Tareas** (pestaña por defecto, `#tareas`) — tablero en vivo desde `tasks` y
  `task_sessions`:
  - **Te necesitan:** tareas con `needs_user` y sesiones esperando permiso o respuesta.
  - **Tareas:** conteo por etapa (`entrada → desarrollo → pendiente_negocio → bloqueado_dependencia →
    qa → uat → documentar → listo_prod → cerrado`). Las dos esperas externas (negocio y
    dependencia) van en rojo. Cada chip de etapa filtra la tabla: un clic deja
    solo esa etapa y otro lo quita. Las cerradas solo se ven con el chip **Cerrado**. Por tarea, sus marcas (nota de calidad y en qué
    etapa se revisó, avisos por Slack o correo, etapas con horas anotadas), la etapa y las
    marcas de cada parte si la tarea cruza proyectos, y cada sesión con
    proyecto, rama, estado y última actividad. Si una sesión no da señales hace más de 12 h,
    figura como "sin señal".
  - **Sprint:** selector al final de la fila de chips de etapa, con su mismo alto:
    `Sprint N (actual)` (por defecto), los sprints anteriores y `todos los sprints`. Las tarjetas de Jira van en su sprint (lo guarda
    `jira_watch`); las demás cerradas, en el sprint en que se cerraron. Toda tarea abierta
    aparece en el actual, aunque Jira la haya dejado en un sprint anterior.
  - **Sesiones sin tarea.**

  Los datos los escribe el hook `observer/task_tracker.py`, y las tools `task_upsert`,
  `task_list` y `task_trace` del MCP. Render y agrupación en `tareas.py`.
- ✅ **Pendientes (to-do)** — todo handoff `pending` + todo `set_state` con `[PEND]`, con
  el proyecto al que le toca mover.
- 🧵 **Requerimientos y su recorrido** — agrupa handoffs, estados, consultas y sesiones por
  el `RC-xxxx` que aparezca en el texto, con el flujo entre proyectos
  (`A → B → A → C`) y la cronología completa.
- 🔎 **Filtro** transversal — buscador de texto + proyecto + "solo abiertos", aplica a la
  pestaña activa y se recuerda en `localStorage` (junto con la etapa y el sprint elegidos en
  Tareas).

Organizado en **5 pestañas** (`#tareas`, `#todo`, `#req`, `#mapa`, `#act`; la pestaña queda en el hash,
así que el link es compartible) con paleta naranjo `#F5821F` y navy
`#1D2233`, cabeceras de tabla navy y barra naranja por sección. Tema claro/oscuro automático.
- 🕸️ **Grafo** de dependencias e interacciones entre proyectos (SVG, layout circular).
- 🧭 **Ruteo resuelto** — qué consume cada proyecto y quién lo provee.
- 🔌 **Capacidades por proyecto** — provee / consume.
- 🌿 **Features coordinadas** — estado de la rama por repo (`planned → … → merged`).
- 🔁 **Interacciones recientes**.

Sin dependencias externas: solo la biblioteca estándar de Python (3.10+).

## Uso

```powershell
python dashboard\dashboard.py            # sirve en http://localhost:8788
python dashboard\dashboard.py --port 9000
python dashboard\dashboard.py --once     # imprime el HTML una vez y sale
```

Arranca solo al iniciar sesión en Windows: acceso directo `Nexus Dashboard.lnk` en la
carpeta Inicio (`shell:startup`), con `pythonw` y el `dashboard.py` del checkout principal.

El panel se regenera leyendo la BD en cada request, así siempre está fresco. El
front hace polling a `/version` (el `mtime` de la BD) y recarga solo cuando algo
cambia, sin recargar a ciegas.

## Endpoints

| Ruta | Devuelve |
|---|---|
| `/` | El panel HTML completo |
| `/version` | Marca de versión (mtime de `hub.db`) para el auto-reload |

## Notas

- Abre la BD con `mode=ro` (solo lectura): nunca escribe en el hub.
- Escucha solo en `127.0.0.1` (no expuesto a la red).
- Tema claro/oscuro automático según el sistema (`prefers-color-scheme`).
- La trazabilidad vive en `tickets.py` (agrupación + render). Autochequeo:
  `python dashboard\tickets.py`.
- El ticket se detecta con `RC[-_ ]?\d{3,5}` sobre el `stage`/payload del handoff, la clave
  y el valor de `set_state`, el `intent` de la interacción y la rama de la sesión. Para que
  un requerimiento aparezca completo, basta nombrar el RC en esos campos.
