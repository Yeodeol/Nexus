# CLAUDE.md — Nexus

Memoria operativa del repo. Para la narrativa completa ver [README](README.md) y
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 1. Contexto general

- **Qué es:** sistema de orquestación multi-proyecto sobre **MCP**. Da a Claude Code (el
  "cerebro") un mapa + memoria compartida de todos los proyectos y la capacidad de **rutear y
  auto-resolver** trabajo cross-sistema.
- **Tecnologías:** Python 3.10+ (FastMCP), **SQLite** (`~/.claude-projects-hub/hub.db`),
  Claude Code CLI (`claude -p` headless para el listener). Sin dependencias de pago.
- **Módulos:** `projects-hub` (catálogo, estado, handoffs) y `nexus-hub` (capacidades,
  ruteo, interacciones, features coordinadas, checkpoints, buzón, **listener/auto_runs**).
  Comparten `hub.db`; `nexus-hub` solo **lee** las tablas de `projects-hub`.

## 2. Decisiones técnicas

- **El cerebro es Claude Code, no un chat propio.** El experimento de cockpit/Agent SDK se
  archivó (`cockpit/experimental/`) por el costo de la API key.
- **Listener autónomo con `claude -p` headless** (no Agent SDK): usa la **suscripción**, sin
  API key. Reutiliza al mismo cerebro en modo no-interactivo.
- **Sandbox de solo lectura** para el agente autónomo: allowlist sin `Write`/`Edit`/`Bash`,
  `--permission-mode default` (deniega lo no listado). Nunca edita ni toca git.
- **Idempotencia con reintentos** del listener: `auto_runs` (UNIQUE `item_type+item_id`) +
  columna `attempts`; un item en error se reintenta tras `retry_cooldown` hasta
  `1+max_retries` intentos (antes quedaba muerto para siempre). Mensajes en error quedan
  `unread` a propósito (el anti-duplicado real es `auto_runs`).
- **Watermark**: el listener solo procesa items nuevos por defecto (no re-dispara el backlog).
- **Opt-in por proyecto** en `listener/config.json` (gitignored; no filtra nombres reales).
- **Una sola base de datos**, sin sincronizar dos almacenes.
- **Cockpit sobre tools agregadoras, no chat propio:** `nexus_boot` (arranque en 1 llamada),
  `nexus_overview` (visión global) y `nexus_search` (búsqueda global) + skill `/nexus`.
  Para la búsqueda se descartó FTS5 (triggers de sincronización) por LIKE tokenizado en
  Python: el hub tiene cientos de filas, no miles.
- **Búsqueda con revelación progresiva (patrón de claude-mem):** `nexus_search` devuelve un
  **índice compacto** de hits con `ref` (`knowledge#12`, `handoff#3`, `state#proy/key`) y
  snippet de ~80 chars + filtros `project=`/`since=`; el contenido completo se trae solo de
  los refs que interesan con `nexus_get(refs)`. `nexus_timeline(project, days)` da la
  cronología unificada (sesiones, checkpoints, handoffs, mensajes, interacciones,
  auto_runs). Las observaciones de sesión entran en ambas.
- **Fichas de conocimiento** (tabla `knowledge`, UNIQUE project+topic): memoria profunda por
  proyecto; las refresca el listener en idle con un agente cuyas únicas escrituras permitidas
  son `save_knowledge` y `declare_capability` (mantiene también el mapa de capacidades).
- **Cerebro vivo (git-aware):** cada ficha guarda el `git_commit` del repo al momento de
  crearse; el refresh se decide por **cambio de HEAD**, no por edad (`knowledge_refresh_days`
  queda como fallback para rutas sin git). Mismo commit = ficha al día aunque sea vieja.
- **Sync seguro de repos** (opt-in `git_sync_projects`, cada `git_sync_hours`): `fetch`
  siempre; `pull --ff-only` SOLO si el repo está limpio y en la rama default del remoto.
  Nunca commit/merge/push/checkout; si no puede avanzar limpio, reporta y no toca. Un pull
  cambia el HEAD → el siguiente ciclo refresca las fichas solo (ciclo cerrado).
- **Auto-log de interacciones:** `ask_provider` y `get_project_context(from_project=)`
  insertan en `interactions` solos (7 filas en 2 meses demostraron que el log manual no
  funciona); `log_interaction` queda como complemento.
- **Memoria pasiva (observer, idea adaptada de claude-mem):** hook `SessionEnd`
  (`observer/session_observer.py`, stdlib) que deja una fila en `observations` (hub.db) por
  cada sesión sobre un proyecto del hub: rama, archivos tocados (Write/Edit), primer prompt
  y stats — **determinístico, sin modelo, costo cero**. El resumen semántico lo hará el
  listener en idle (fase 2, `raw` → `summarized`). Se descartó adoptar
  [claude-mem](https://github.com/thedotmack/claude-mem) entero (Bun + Chroma + worker
  daemon = almacén paralelo; contradice "una sola DB, sin deps externas"). Guardas: las
  sesiones headless del listener se saltan (env `NEXUS_LISTENER=1` que el listener inyecta
  a sus agentes), `<private>...</private>` nunca se persiste, opt-in en
  `observer/config.json` (gitignored; vacío = todos los proyectos registrados), prune de
  `raw` a los `retention_days` (las `summarized` se conservan). UPSERT por `session_id`:
  una sesión retomada actualiza su fila y vuelve a `raw` para re-resumen. La contraparte
  `session_context.py` (hook SessionStart) **inyecta** al arrancar un bloque compacto
  (`inject_max_chars`, default 1200 chars ≈ 300 tokens; en la práctica ~400) con últimas
  sesiones + handoffs pendientes + buzón: `nexus_boot` automático, apagable con
  `inject_context: false`.
- **Maquetas de despliegue (onboarding de un clon nuevo):** el repo entrega la plataforma, no
  los datos (el `hub.db` es local y gitignored). Para que un tercero despliegue **su propio
  Nexus** se agregó `setup.ps1` (bootstrap idempotente Windows) + `templates/` genéricos
  (`mcp-servers.example.json`, `claude-global.example.md`, `seed-projects.example.json`).
  `setup.ps1` **no toca** el `~/.claude.json` del usuario (config sensible): genera el bloque
  `mcpServers` con rutas resueltas en `mcp-servers.generated.json` (gitignored) y lo imprime.
  Las plantillas no llevan datos reales ni personales (el hub parte vacío por diseño).
- **Evaluado y descartado (2026-07-02):** embeddings/RAG sobre el código (el volumen actual —
  8 proyectos — se resuelve con `nexus_search` + fichas + subagente, sin retorno hoy); hub
  multi-usuario SQLite→Postgres (solo si el equipo llega a compartir el cerebro, es proyecto
  en sí mismo); fine-tuning de modelo (arquitectura equivocada — lo valioso es la memoria
  recuperable en `hub.db`, el motor/Claude debe seguir siendo intercambiable). Chat/UI propia
  ya se había descartado antes (`cockpit/experimental/`).
- **UA evaluado → adaptado en `understand/` (2026-07-13):** de estudiar
  [Understand-Anything](https://github.com/Egonex-AI/Understand-Anything) NO se adoptó la
  herramienta (exige Node ≥22 / pnpm / Tree-sitter, `/plugin` bloqueado en el entorno, y sería
  otro almacén paralelo), sino su **idea**: un mapa fino intra-repo. Como los repos objetivo son
  100% Python, se construyó con la stdlib (`ast`) — grafo nodes/edges + análisis de impacto —
  sin deps externas. Hallazgo que valida a Nexus: UA tampoco usa embeddings (consulta léxica +
  grep del grafo) y refresca por cambio de HEAD. Análisis profundo en
  [docs/understand.md](docs/understand.md).

- **Observer de Slack sin tokens en reposo (etapa 2.5, 2026-08-18):** el `/loop` de
  `/nexus-slack` gastaba un turno por ciclo aunque nadie escribiera. Se invirtió el patrón:
  `sensors/slack_watch.py` (stdlib, cero LLM) sondea `conversations.history` de los chats del
  whitelist con el token xoxp y **termina** al detectar mensajes entrantes nuevos — corre como
  proceso background de una sesión dedicada (skill `/nexus-observer`), y su término despierta
  a la sesión con el payload. La sesión solo trabaja cuando hay pega y, por ser interactiva,
  puede consultar al usuario (cosa que el headless de Fase 4 no puede). Watermark propio en
  `~/.claude/nexus_slack_watch_state.json` (separado del state de `/nexus-slack` para no
  pisarse). Requirió ampliar los scopes del token a `*:history` (re-auth vía
  `slack_send.py --auth-url/--exchange`).
  **Adjuntos (2026-08-28):** el payload de cada mensaje incluye `files: [{id, name, mimetype}]`
  cuando los trae. Antes se perdían: quien manda solo una imagen genera un mensaje con `text`
  vacío, y la sesión despertaba sin saber que existía la consulta (pasó con los pantallazos de
  Manuela: hubo que ir a buscarlos con el conector). Con el `id` se leen con `slack_read_file`.
  Tests: `python -m unittest test_slack_watch` desde `sensors/`.
  **`files:read` (2026-09-01):** se agregó a `SCOPES` de `slack_send.py` para poder BAJAR los
  adjuntos a `~/.claude-projects-hub/attachments/` y mandarlos en un handoff; sin ese scope
  `files.info` responde `missing_scope` y solo queda transcribir la imagen. Requiere re-auth, y
  el `slack-user-creds.json` de hoy solo guarda `user_token`: hay que reponer `client_id` y
  `client_secret` (Basic Information → App Credentials) para poder correr `--auth-url`.
  **Adjuntar archivos (2026-10-15):** `slack_send.py <canal> "msg" --attach <ruta>` (repetible) sube con `files.getUploadURLExternal` + `files.completeUploadExternal` (el `files.upload` viejo está deprecado) y el texto va como `initial_comment`. Requiere `files:write` en `SCOPES` y re-auth; el token del 15-10 tampoco tenía `files:read`, así que la re-auth del 09-01 nunca se hizo. Tests: `python -m unittest test_slack_send`.
  **Respuestas en hilos (2026-12-21):** `conversations.history` no trae las respuestas dentro de un hilo y la líder no se enteró de una respuesta de Manuela en su hilo. Ahora el historial cubre las últimas 48 h y cada hilo con `latest_reply` posterior al watermark se lee con `conversations.replies`;
  el payload trae `thread_ts` para responder en el mismo hilo. Las respuestas con "enviar también al canal" (`thread_broadcast`) se siguen descartando, como antes.
- **Trazabilidad por requerimiento: derivada, sin tabla nueva (2026-09-11):** el trabajo cruza
  proyectos (A → B → A → C) y se perdía de vista.
  Se descartó crear una tabla de tareas: obliga a que cada sesión la alimente y dejaría fuera
  las filas históricas. El `RC-xxxx` ya viene en el `stage`/payload del handoff, en la
  clave de `set_state`, en el `intent` de la interacción y en la rama de la sesión →
  `dashboard/tickets.py` agrupa por ese RC y arma flujo + cronología + pendientes, retroactivo. `coordinated_features` sigue vacía y no se
  usa para esto. Único acuerdo operativo: nombrar el RC en el `stage` del handoff y en la clave
  del `set_state`.
- **Tablero de tareas en vivo (2026-12-07), revisa la decisión anterior:** la vista derivada
  muestra notas, no tareas. Con datos reales: más de cien `[PEND]` (la mayoría con más de 30 días), un
  mismo RC dos veces (una pendiente y otra en producción), otro ausente aunque tenía una
  sesión abierta, y ninguna señal de qué sesión trabaja en qué. Se agregan `tasks`, `task_sessions`
  y `task_events`. Los dos motivos del descarte quedan resueltos:
  - **"Obliga a que cada sesión la alimente":** las sesiones las registra un hook
    (`observer/task_tracker.py`), sin depender de que el modelo se acuerde.
  - **"Deja fuera lo histórico":** la vista derivada (`tickets.py`, pestaña Requerimientos)
    se mantiene para la historia.

  Los estados de la tarea son decisiones y se marcan con `task_upsert`. La tarea sale de la
  rama, la carpeta o el primer pedido.
- **Sesión líder y sensores (2026-12-07):** un chat (`/nexus-lider`) rutea cada tarea a su
  propia sesión y el usuario valida; el cierre lo lleva `/nexus-tarea`.
  - Las dos skills viven en `~/.claude/commands`, como las demás `nexus-*`: nombran skills y
    reglas propias del usuario, que no van en un repo público.
  - Sensores con el patrón de `slack_watch.py` (sin tokens en reposo, exit 0/3/2):
    `jira_watch.py` lleva las tarjetas asignadas a `entrada`; `task_watch.py` despierta a la
    líder cuando algo necesita al usuario.
  - Tareas sin ticket: `task_upsert(ref="nuevo")` asigna `NX-xxx`, que el hook reconoce en la
    rama o el primer pedido. Descartado: un slug libre, porque ninguna sesión se enlazaría.
  - Modo externo con Remote Control + `PushNotification` de la app. Descartados WhatsApp
    (API de pago y cuentas) y servicios de push de terceros (sacan datos del equipo).
  - El aviso de inactividad de Claude Code (`idle_prompt`) cuenta como pausa, no como "te
    espera": toda sesión inactiva lo dispara. Las dudas se marcan explícitas con `needs_user`.
  - `task_repeated`: agrupa primeros pedidos y títulos por parecido (Jaccard ≥ 0,4 sobre los
    primeros 240 caracteres, sin saludos ni links). Con 0,5 no se juntaban los avisos de error
    de producción. Calibrado con las observaciones reales.
  - Respaldo diario de `hub.db` desde el listener (API `backup` de sqlite, rotación
    `backup_keep_days`), aprovechando la tarea programada que ya existe.
- **Limpieza diaria de Docker y BD de prueba (NX-005, 2026-12-08):** `listener/limpieza.py`,
  enganchada al listener como el respaldo (una tarea programada nueva da "Acceso denegado").
  - Una fila por componente y día en `auto_runs` (`limpieza-docker|mysql|disco`). Si Docker o
    MySQL están apagados queda `apagado` y se reintenta cada hora hasta encontrarlos arriba; el
    log anota el apagado una sola vez. A la hora del logon suelen estar apagados.
  - Docker: contenedores detenidos creados hace más de 24 h, imágenes colgadas y caché de
    build. Volúmenes con nombre nunca; los anónimos se listan y solo se borran con
    `limpieza_volumenes_anonimos`. Las imágenes sin uso con tag (7,7 GB hoy) no se tocan.
  - MySQL solo en `127.0.0.1:3306`, por SQL (nunca carpetas): réplicas `<x>_ci_<y>` con tablas
    creadas hace más de 6 h (no corta un phpunit en curso) y binlogs de más de 7 días
    (decisión del usuario: 7,7 GB). Protegidas: `warren_test` y las del sistema. `--borrar`
    para borrados únicos; tampoco toca las protegidas.
  - El vhdx no se compacta solo (Docker parado + administrador): el aviso trae el comando
    `diskpart`, no probado.
  - Errores sin excepción a propósito: `correr` devuelve rc -1 con el motivo como stderr, y
    `mysql_arriba` devuelve False (= "apagado"); cada componente escribe el motivo en el log
    y en `auto_runs` (`limpiar_docker`, `leer_bases`, `borrar_replicas`, `purgar_binlogs`).
    Así un Docker o MySQL caído no corta la pasada horaria del listener.
- **Sprint en el tablero (NX-008, 2026-12-10):** agrupar por el sprint del Jira del equipo
  para que lo cerrado no se acumule en la vista normal y quede la traza.
  - `jira_watch` guarda el sprint vigente en `tasks.checks.jira.sprint` (`customfield_10021`):
    el que no está cerrado o, si no, el último que empezó, con fechas en hora local. Un cambio
    de sprint actualiza la foto sin evento: al pasar de sprint se mueven muchas tarjetas, y el
    vigía avisaría cada una.
  - Sin columna ni tabla: el calendario son los sprints ya empezados que aparecen en las
    fotos, y el actual es el último. Se descartó la API agile del board: basta una tarjeta
    asignada por sprint.
  - `seguir_cambios` no lee las cerradas: `completar_sprints` les lee el sprint una sola vez
    (la clave `sprint` en la foto, aunque sea `null`, marca que ya se leyó), sin eventos.
  - Tarea sin sprint de Jira (NX, slack-*, tarjeta fuera de sprint): cerrada, va al último
    sprint que empezó antes de su `updated_at`; abierta, al actual. Lo cerrado antes del primer
    sprint conocido solo sale con `todos`.
  - Toda tarea abierta aparece en el actual, aunque Jira la deje en un sprint cerrado (RC-4176
    y RC-4177, en UAT desde el Sprint 93). Si se cierra así, queda en el sprint de Jira.
  - **Excepción (2026-12-29):** una tarjeta en `entrada` cuyo sprint de Jira es futuro
    ("Priorizar") sale solo con `todos`. RC-4634 y RC-4635 aparecían en el actual porque el
    sensor importa todo lo asignado. Pasa sola al actual cuando su sprint parte (la foto se
    actualiza cada hora) o si alguien empieza a trabajarla.
- **Etapas internas del tablero (2026-12-07):** reemplazan a `en_desarrollo / listo_dev /
  en_uat`. Etapas: `entrada → desarrollo → pendiente_negocio → qa → uat → documentar →
  listo_prod → cerrado`. Las cuatro que existen en el Jira del equipo (desarrollo, pendiente
  de negocio, QA, UAT) mueven la tarjeta; las internas no.
  - Marcas en `tasks.checks` (JSON): `aviso_slack` / `aviso_correo` (`pendiente | enviado`),
    `horas` (etapas con horas ya anotadas) y `calidad` (nota y etapa en que se revisó). Cada
    cambio deja un evento `check` en la traza.
  - **Calidad como bloqueo:** `task_upsert` no deja pasar a `uat` ni a `listo_prod` sin nota
    ≥ 7 o `no aplica` (tarea sin código). La regla de calidad 7 ya existía; el tablero la hace
    visible y la registra.
  - Horas al terminar cada etapa, no solo al cierre. El fix menor lleva todos los pasos.
  - Migración en `db()`: los estados viejos se renombran (`listo_dev` → `qa`, `en_uat` →
    `uat`) y `task_upsert` acepta los nombres viejos. Se descartó una columna por marca: el
    JSON evita una migración por cada marca nueva.
  - **`bloqueado_dependencia` (NX-007, 2026-12-10):** etapa nueva entre `pendiente_negocio` y
    `qa` para lo que espera algo externo (otra área, proveedor, legal); la gatilló RC-4476.
    Mueve Jira (`BLOQUEADO POR DEPENDENCIA`, la transición se busca por `to.name`), el vigía la
    avisa y va en rojo como `pendiente_negocio`. Por el orden, una parte bloqueada frena el
    paso de la tarea a `uat`, `listo_prod` y `cerrado`. Se descartó usar `needs_user`: ese es
    para lo que falta del usuario, no de un tercero.
- **Tareas que cruzan proyectos: partes (2026-12-07).** Un requerimiento que necesita trabajo
  en otro repo tenía una sola etapa: no se veía en qué iba cada repo ni que uno esperaba al
  otro. Ahora cada repo extra es una **parte** (`task_parts`, una fila por ref + proyecto) con
  su etapa, su calidad y sus horas (`task_upsert(ref, parte=<proyecto>)`).
  - La calidad es por repo, porque cada rama se revisa aparte.
  - La tarea no pasa a `uat`, `listo_prod` ni `cerrado` con una parte en una etapa anterior:
    el requerimiento no se valida sin el proveedor en dev, y a producción va primero el
    proveedor.
  - Jira lo mueve solo la sesión principal, porque la tarjeta es una.
  - Los cambios de una parte quedan en la traza de la tarea como `<proyecto>: a -> b`, así el
    vigía los avisa sin cambios.
  - Se descartó usar `coordinated_features`: sigue el estado de git (ramas, PR), no las etapas,
    y nunca se usó. Se descartó también una dependencia explícita entre partes: el principal
    depende de sus partes y el bloqueo por etapa lo cubre.
  - El cómo resolver lo decide `/orquestar` en la sesión principal, con OK del usuario. El
    contrato viaja como handoff, y las sesiones conversan a través de la líder.
- **Jira sin sesión líder y cambios de tarjetas (2026-12-07).** Sin la líder abierta nadie
  miraba Jira, y ni con ella se veían los cambios de una tarjeta ya importada (devuelta,
  reasignada, cerrada).
  - El listener corre la sincronización de `jira_watch` en cada `--once`, o sea cada hora con
    la tarea programada, y cada hora en modo daemon. Sin tokens. La líder sigue con su
    `--wait`; las dos son idempotentes.
  - Foto por tarjeta en `tasks.checks.jira` (estado y asignada). La primera no avisa nada;
    cada cambio queda como evento `jira` con quién lo hizo, leído del changelog de la tarjeta.
  - **El estado de Jira y la etapa del tablero se mantienen separados.** Un estado de Jira no
    dice en qué va el trabajo propio: en el Jira del equipo, pasar a UAT ya pone resolución
    "Listo", y eso solo significa que la tarjeta pasó a depender de quien prueba. Se descartó
    un mapa estado de Jira → etapa (primera versión): mezclaba las dos cosas. El criterio es
    quién hizo el cambio: si lo hizo el usuario o sus sesiones (misma cuenta), queda en la
    historia; si fue otra persona, pasa a `needs_user` con su nombre. El panel muestra el
    estado de Jira al lado de la etapa, sin traducirlo.
  - Se descartó una consulta JQL por `key in (...)`: una clave inexistente hace fallar toda la
    consulta. Una tarjeta que sale de la lista de asignadas se lee sola por su clave; un 404
    se ignora.
  - El vigía del tablero avisa los eventos `jira` en modo externo, también los propios.

## 3. Flujos y arquitectura

- **Arranque de sesión:** `nexus_boot(proyecto)` — 1 llamada con handoffs + buzón +
  dependencias + estado + checkpoints + fichas (reemplaza la secuencia de 4-5 tools).
- **Cockpit (sesión única, skill `/nexus`):** cascada de costo para consultas:
  `nexus_search` → `get_knowledge` → `get_project_context` → subagente al repo (último
  recurso). Lo aprendido se persiste (`save_knowledge` / `declare_capability`).
- **Microscopio intra-repo (skill `/nexus-understand`):** mapa fino de un repo Python
  (`understand/ast_graph.py`, stdlib `ast`) — nodos file/class/function + edges
  imports/calls/contains + **análisis de impacto** (`impact.py`, "si toco X qué se rompe").
  Complementa el router cross-repo: Nexus dice *quién* provee, el mapa *dónde/qué* adentro.
  Mapas en el hub (`~/.claude-projects-hub/understand/`), git-aware. Subcomandos
  `build`/`ask`/`impact`/`stale`. Ver [docs/understand.md](docs/understand.md).
- **Auto-servicio (averiguar):** `get_project_context` / `resolve_dependencies` /
  `find_providers`. Buzón asíncrono: `post_message` / `read_messages` (`kind`:
  `note`/`question`/`answer`).
- **Auto-resolución (despertar):** `listener/nexus_listener.py` sondea `hub.db`; ante un
  handoff o consulta a un proyecto opt-in, lanza `claude -p` con `cwd`=raíz del proyecto.
  Consulta simple → responde al buzón + `consume_handoff`. Requerimiento → `checkpoint`
  (borrador) + aviso; el handoff queda **pending** para el humano.
- **Entrada de consultas:** `ask_provider(from, question, to="")` deja `kind='question'`
  (deduce proveedor si no se indica). El listener la toma y la auto-responde.
- **Fichas en idle:** sin items pendientes, el listener refresca fichas cuyo repo cambió de
  commit (1 por ciclo; `--refresh-knowledge` fuerza todas). Logs completos de cada corrida
  en `~/.claude-projects-hub/listener-runs/`.
- **Git sync:** al inicio de cada ciclo, si pasaron `git_sync_hours` desde la última vez,
  sincroniza los repos de `git_sync_projects` (bitácora agregada en `auto_runs`
  item_type='git-sync'; `--git-sync` fuerza ahora).
- **Coordinación de ramas:** `create_coordinated_feature` + `update_branch_state`.
- **Sesión líder:** `/nexus-lider` → `jira_watch --once` + `task_list` + `list_sessions` +
  `task_repeated` → propone ruteo → con OK, `start_session` en el proyecto (worktree, rama con
  el ref, primer pedido "Tarea <REF>: ...") → la sesión avanza con `/nexus-tarea` → los
  cambios de estado y pedidos despiertan a la líder (`task_watch`) → `PushNotification` en modo
  externo. Las aprobaciones de Slack del observer entran como tareas `slack-<persona>`.
- **Tablero de tareas:** hook `task_tracker.py` en SessionStart / UserPromptSubmit /
  Notification / Stop / SessionEnd. Cada evento actualiza la fila de la sesión en
  `task_sessions` con su estado (`abierta`, `trabajando`, `esperando_te`, `en_pausa`,
  `cerrada`) y crea la tarea si no existe, en `desarrollo`. Tools: `task_upsert` (etapa,
  marcas, partes por proyecto, `needs_user`, notas),
  `task_list` ("¿cuántas en desarrollo?", "¿qué espera por mí?") y `task_trace`. Se ve en la
  pestaña Tareas del panel, que es la pestaña por defecto.
- **Filtro por etapa en la pestaña Tareas (NX-003, 2026-12-08):** cada chip de etapa es un
  botón que deja solo las tareas de esa etapa; otro clic lo quita. Convive con texto y
  proyecto y se guarda en `localStorage` con ellos, porque el auto-reload recarga la página
  cada vez que cambia `hub.db`. Las cerradas se renderizan siempre (`collect` las entrega en
  `cerradas`, aparte de `tareas`, para no tocar la métrica de abiertas) y quedan ocultas
  salvo con el chip Cerrado. No cuentan en el "X de Y" sin ese filtro. El filtro no toca
  "Te necesitan" ni "Sesiones sin tarea". Se descartó ponerlo en el hash: el hash ya lleva
  la pestaña y el filtro de texto tampoco va ahí. Una etapa nueva solo se agrega a `ESTADOS`
  (`tareas.py`) y a su color en el CSS: chip y filtro salen solos (NX-007).
- **Filtro por sprint (NX-008):** selector en la sección Tareas, a la derecha de los chips de
  etapa (pedido del usuario: junto a las tareas, no en la barra general). Opciones:
  `Sprint N (actual)` por defecto, sprints anteriores y `todos los sprints`. Va en la misma fila
  y con el alto de los chips (11 px, padding 1 px = 21 px). No lleva texto de etiqueta, solo
  `aria-label`: `.wrap` mide 1040 px a cualquier ancho de pantalla y la etiqueta lo hacía bajar
  de fila. Solo en pantallas angostas pasa a la fila siguiente. `tareas.filtro_sprint` marca
  cada fila con `data-sprint` (`"<id> actual"`) y el JS solo compara. Va en `localStorage` con
  los demás; si el guardado ya no existe, vuelve a `actual`. Las cerradas siguen pidiendo el
  chip Cerrado.
- **Panel de trazabilidad:** `python dashboard\dashboard.py` (http://localhost:8788) — 5
  pestañas (Tareas / Pendientes / Requerimientos / Mapa / Actividad, en el hash de la URL) con un
  filtro transversal (texto + proyecto + solo abiertos) que aplica a la pestaña activa.
  Paleta naranjo `#F5821F` y navy `#1D2233`, la misma de los documentos internos: el panel
  se mira al lado de ellos.
  **Arranque (2026-12-08):** un solo proceso, desde el checkout principal (decisión del
  usuario: ruta estable que no depende de un worktree). Lo lanza el acceso directo
  `Nexus Dashboard.lnk` de la carpeta Inicio de Windows (`pythonw` de Python 3.11, sin
  consola). Se descartó una tarea programada como la del listener: registrarla da "Acceso
  denegado" sin administrador. Un cambio del panel se ve recién tras mergear a main y
  reiniciar el proceso.
- **Observaciones de sesión:** SessionEnd → `observer/session_observer.py` → fila `raw` en
  `observations` (con `transcript_path`). En idle, el listener resume hasta
  `observations_per_cycle` por ciclo con `claude -p` de **texto puro** (sin tools ni repo:
  el diálogo extraído del transcript va en el prompt, con `<private>` filtrado también ahí)
  → `summarized`; idempotencia vía `auto_runs` item_type='observation' (el observer libera
  la corrida vieja si la sesión se retoma). `--summarize-observations` fuerza todas ahora.
  Se consultan con `list_observations` (nexus-hub) o SQL directo. Log del hook en
  `~/.claude-projects-hub/observer.log`. Prueba manual:
  `python observer/session_observer.py --transcript <jsonl> --cwd <raiz> --session-id x`;
  tests: `python -m unittest observer.test_session_observer listener.test_observation_summary`.

## 4. Errores y soluciones

- **`auto_runs` no existía al correr el listener** (el MCP desplegado es viejo). Solución: el
  listener crea su esquema **defensivamente** en `db()` (igual que `server.py`), sin depender
  de que el MCP haya migrado.
- **`save_knowledge` colgado y fichas sin `git_commit` (2026-11-16):** cada llamada tardaba 10 s
  (headless) o hasta el timeout MCP de 1800 s (desktop) y guardaba `git_commit` vacío en casi
  todas las fichas, así que el refresh por HEAD caía al fallback por edad. Causa: `_repo_head`
  lanzaba `git` heredando el stdin del server stdio; en Windows, con el lector del MCP bloqueado
  en un `ReadFile` síncrono sobre ese pipe (creado por node/libuv), el hijo se bloquea al
  arrancar hasta que llega otro byte por stdin. Solución: `stdin=subprocess.DEVNULL`. No se
  reproduce con pipes anónimos de Python, solo lanzando desde node (lo cubre
  `RepoHeadStdioTestCase`). Los demás `subprocess` del repo no son servers stdio y no aplica.
- **Listener sin auth (2026-07-27 → 2026-11-16):** el `claude -p` headless tenía el OAuth
  vencido; todo refresh de fichas y resumen de observaciones falló (1.734 + 119 corridas en
  `auto_runs`). Se resolvió con `claude /login`. Mirar `auto_runs` con `status='error'` si las
  fichas dejan de actualizarse.
- **Pasadas horarias sin registro (2026-12-08):** la tarea programada corre `--once` con
  `pythonw`, que no tiene consola: `sys.stdout` es `None` y todo `log()` se perdía, también el
  de la sincronización de Jira. Un error de Jira pasaba inadvertido. Ahora `main()` llama a
  `salida_sin_consola()`, que solo sin consola apunta stdout y stderr a
  `nexus_listener.log` / `.err.log`, los mismos del daemon, y `log()` pone la fecha. El
  archivo no rota: unas pocas líneas por hora.
- **Nodo fantasma en el grafo:** un proyecto se auto-consultó 2 veces pasando el nombre de
  su CARPETA (distinto del nombre del proyecto) como `from_project`, y
  `_log_interaction` inserta el string sin validar contra `projects`, así que el grafo —que
  arma los nodos desde las aristas— lo mostró como un proyecto más. El dashboard ahora lo
  marca (círculo punteado + aviso en la leyenda) en vez de disfrazarlo de proyecto. Pendiente
  decidir si se limpian las 2 filas y si `_log_interaction` valida el nombre.

- **Grafo del dashboard ilegible:** las puntas de flecha tapaban el grafo porque `markerUnits`
  por defecto es `strokeWidth` y el grosor llegaba a 7. Fix: `markerUnits="userSpaceOnUse"`
  (punta de tamaño fijo) + grosor con tope 4.5. Además, con 11 nodos las etiquetas de arista
  se apilaban en el centro: se sacaron y ese dato vive ahora en el tooltip y en el pie del
  grafo al pasar el mouse; las aristas se curvan hacia un lado fijo para separar A→B de B→A.

- **Dashboard devolvía 404 con query string:** `do_GET` comparaba `self.path` exacto contra
  `/`, así que `/?v=1` (cache-buster) caía en el 404. Se recorta la query antes de rutear.

- **Títulos con tildes rotos en el tablero ("RevisiÃ³n"):** el hook leía stdin con
  `sys.stdin.read()`, que en Windows decodifica en cp1252, y Claude Code manda el JSON en
  UTF-8. Solución: `sys.stdin.buffer.read().decode("utf-8")`. Lo cubre `HookStdinTestCase`.
  `session_observer.py` tiene la misma lectura, pero solo usa rutas e ids, no texto libre.
- **Un hook con la ruta del repo puede bloquear todas las sesiones:** los hooks corren desde
  el checkout. Si queda en una rama sin el archivo, `python "<ruta>"` sale con código 2, y en
  `UserPromptSubmit`/`Stop` ese código bloquea el prompt o el cierre del turno. Solución: se
  registra con la guarda `os.path.isfile(p) and runpy.run_path(...)` (ver `observer/README.md`).

- **`task_list` caía con "list index out of range" (NX-004):** una tarea con `needs_user` y
  sin proyecto ni sesión `esperando_te` (caso `slack-manuela`) leía `esperando[0]` vacía para
  sacar el proyecto. Ahora queda en `""`. El panel (`tareas.py`) no falla igual.
- **Tarjetas resueltas en el sensor de Jira:** `statusCategory != Done` no bastaba: en el
  proyecto de mesa de ayuda "Resuelto" y "Cerrado" no son categoría Done. El JQL por defecto
  suma `resolution = Unresolved`.
- **Sprints que desaparecían del `hub.db` (NX-008):** tras el merge, el selector solo mostraba
  "actual" y "todos". Causa: el `jira_watch --wait` de la líder, lanzado antes del merge, seguía
  con la `foto()` vieja en memoria; cada 5 min la veía distinta de la nueva y la reescribía sin
  `sprint`, sin eventos. Solución: después de mergear un cambio de `jira_watch` (o de algo que
  importe), reiniciar el `--wait` de la líder. La pasada horaria del listener no tiene el
  problema: es un proceso nuevo cada vez.
- **`test_limpieza` en rojo desde el 2026-12-09:** la fecha de referencia estaba fija en el
  08-12 y `borrar_replicas` usa la hora real, así que la réplica "reciente" del test ya tenía
  más de 6 h. La limpieza estaba bien. Solución: `AHORA = datetime.now()` en el test.
- **El chip decía "Entrada 4" y se veían 2 (2026-12-29):** el número lo ponía el servidor con el
  total y no miraba los filtros. Ahora el JS lo recalcula con sprint, proyecto y texto: cada chip
  dice cuántas filas deja al apretarlo. El "X de Y" de esa pestaña cuenta solo tareas (antes
  sumaba "Te necesitan" y las sesiones sueltas) y las cerradas solo con su chip.
- **Test bloqueado en Windows:** `with sqlite3.connect(...)` solo hace commit, no cierra; el
  archivo temporal queda tomado y el cleanup falla. En tests usar `contextlib.closing`.

- **Repo vs desplegado:** el MCP global carga desde `C:\Users\Administrador\mcp-servers\`, no
  del repo. Por eso `ask_provider`/`post_message(kind=)` requieren **desplegar + reiniciar**
  Claude. El listener+headless funcionan igual hoy (el agente usa el `post_message` viejo).

## 5. Convenciones y reglas

- **Tools nuevas de un MCP existente:** mismo estilo que `nexus-hub/server.py` (UPSERT
  idempotente, validación de inputs, JSON `ensure_ascii=False`).
- **Acceso directo a `hub.db`** (listener, dashboard, tools): permitido en lectura; las
  escrituras nuevas van a tablas de `nexus-hub`, nunca se mutan las de `projects-hub`.
- **Git:** ramas `feature/`|`fix/`|`hotfix/`|`spike/` en kebab-case; nunca trabajar sobre
  `main`; el merge lo hace el responsable (sin auto-merge).
- **Sin dependencias externas** donde se pueda (stdlib).

### Tareas internas (NX)

`NX-xxx` es una tarea interna del equipo de desarrollo (un fix, una revisión o una mejora) sin tarjeta en Jira. Igual que un requerimiento, deja su detalle en la bitácora y una fila acá, en el mismo PR del cambio.

| Tarea | De qué trata | Por qué se hizo | Estado | Detalle |
|---|---|---|---|---|
| NX-003 | Filtro por etapa en la pestaña Tareas | Ver solo las tareas de una etapa | En main (08-12) | §3, "Filtro por etapa" |
| NX-004 | `task_list` se caía con una tarea sin proyecto ni sesión | Error al listar las tareas | En main (08-12) | §4 |
| NX-005 | Limpieza diaria de Docker y de las bases de prueba | El disco se llenaba con réplicas del CI | En main (08-12) | §2, "Limpieza diaria" |
| NX-007 | Etapa "bloqueado por dependencia" | No había dónde dejar lo que espera a un tercero | En main (10-12) | §2, "Etapas internas" |
| NX-008 | Filtro por sprint. Ajuste del 29-12: lo que Jira tiene en un sprint futuro no sale en el actual | Lo cerrado se acumulaba en la vista normal; después, tarjetas de "Priorizar" salían como del sprint, y los contadores no seguían el filtro | En main (10-12 y 29-12); los contadores, en el PR que los agrega | §2 y §3 |
| NX-028 | El vigía de Slack despierta con respuestas en hilos | No avisó de una respuesta dentro de un hilo | En main (21-12) | §2, "Respuestas en hilos" |
| NX-035 | Este índice | Los commits citan claves NX y no había dónde leer qué eran | En el PR que lo agrega | Esta sección |

## 6. Pendientes

- **Notificación cuando el listener actúa** (auto-responde una consulta, deja un borrador de
  handoff esperando aprobación, o un handoff lleva >7 días `pending`): toast de Windows o
  mensaje al buzón de Slack del propio usuario. Cierra el loop humano — sin esto los handoffs
  se acumulan sin que nadie los note (9 `pending` al 2026-07-08).
- **Aviso de ficha desactualizada:** al responder desde una ficha en `/nexus`, comparar
  `knowledge.git_commit` contra el HEAD actual del repo y advertir si difieren (protege la
  ventana entre un cambio y el refresh en idle). Hoy `git_commit` se guarda pero no se compara
  en el momento de leer.
- **Dashboard sin `auto_runs` ni fichas:** falta vista de corridas del listener (`auto_runs`)
  y de las fichas de `knowledge`. Ya tiene trazabilidad por requerimiento, grafo, ruteo,
  capacidades, features e interacciones.
- **Handoffs sin RC quedan fuera de su requerimiento:** casi la mitad no nombra el ticket, así que
  aparecen solo en el to-do (si están `pending`) y no en la ficha del RC. Se arregla nombrando
  el RC en el `stage`, no con código.
- **Fase 4 (bot autónomo de Slack) — a un módulo de distancia, no construida:** falta el
  conector de entrada (`sensors/slack_bot.py`, app de Slack con token propio, sin pasar por la
  sesión del usuario ni la etiqueta "Enviado mediante Claude"). Hoy existen la **etapa 2**
  (watcher supervisado `/nexus-slack` + `/loop`, en producción desde 2026-07-06) y la
  **etapa 2.5** (observer `/nexus-observer` + `sensors/slack_watch.py`: cero tokens en
  reposo, la sesión despierta solo con mensajes nuevos).
  Bloqueantes de decisión (no técnicos) antes de construir la etapa 3 autónoma:
  1. **Costo:** hoy corre con la suscripción del usuario; varias personas preguntando consumen
     su cupo — para uso de equipo real hace falta API key con presupuesto o límites estrictos.
  2. **Gobernanza:** las fichas tienen rutas/contratos internos; un bot abierto necesita
     whitelist de canales/personas y quizás distinguir fichas públicas vs internas.
  Semáforo verde: cuando el watcher supervisado lleve semanas aprobando respuestas sin que el
  usuario las edite.
- **Triage humano** de los handoffs `pending` acumulados (9 al 2026-07-08, bajó de ~13).
- **Retirar el panel anterior (:8787)** cuando la pestaña Tareas lo cubra.
- **Limpieza (NX-005):** decidir los 7 volúmenes anónimos sin uso (~1,5 GB, del 03 al 07-12),
  los 13 `*_vendor_data` con nombre de réplicas del CI (~3 GB, la regla no los toca) y las
  imágenes sin uso con tag. `crm_10_05_2026` (26 GB, app CRM local) y `faas_rc4176` (worktree
  RC-4176) se dejaron porque están en uso. La carpeta `crm_4_10_2023` no es una base para
  MySQL: no se borra a mano. El aviso de umbral queda en el log y en `auto_runs`; sin push.
- **Cambios de Jira sin probar con un cambio real:** la primera foto quedó tomada; la prueba
  es la primera devolución o reasignación hecha por otra persona.
- **Partes sin probar con un requerimiento real:** el primero que cruce proyectos valida el
  flujo `/orquestar` → partes → una sesión por repo → avisos de la líder.
- **Modo externo sin probar en el celular:** depende de Remote Control conectado en la
  sesión líder.
- **Límites conocidos del tablero:**
  - Después de un permiso concedido, la sesión sigue "esperando_te" hasta el `Stop`, porque
    no se engancha `PostToolUse` (correría en cada tool).
  - Si la app se cierra sin `SessionEnd`, la sesión queda abierta; el panel la muestra
    "sin señal" pasadas 12 h.
  - `UserPromptSubmit` suma ~0,2 s por pedido.
  - Una sesión sin RC en la rama solo se enlaza con su **primer** pedido, para que la sesión
    líder no quede pegada al primer RC que nombre.
- **Siguiente paso de la hoja de ruta:** automatizar los grupos que muestre `task_repeated`
  (hoy: revisar handoffs, avisos de error de producción, revisar requerimientos, monitorear
  cargas), con OK del usuario para cada uno.
- **Triage de los `[PEND]` acumulados en `state`:** archivar los de más de 30 días, con OK del
  usuario.
- **Observaciones muertas por la caída de auth:** 84 quedaron `raw` con su corrida en `error` y
  reintentos agotados; el listener no las retoma. Recuperarlas = borrar esas filas de
  `auto_runs` (`item_type='observation'`, resultado con "OAuth session expired").
- **Fichas existentes sin `git_commit`:** tras desplegar el fix se pueblan solas en el próximo
  refresh de cada proyecto.
- **`task_list` sin filtro por sprint (NX-008):** `server.py` se despliega como archivo suelto
  y tendría que duplicar `tareas.filtro_sprint`. Hoy la tarjeta de Jira ya trae su sprint en
  `checks.jira.sprint`.

<!-- Dependencias entre proyectos (Nexus): si este repo CONSUME de otros, esta sección la
     mantiene tools/sync_nexus_deps.py. -->
