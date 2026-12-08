# sensors — entradas y avisos de Nexus

Scripts de la biblioteca estándar que vigilan algo sin gastar tokens: corren en background
desde una sesión de Claude Code y **terminan** cuando hay novedad, lo que despierta a la
sesión con el JSON en stdout. Exit `0` = hay novedad, `3` = nada nuevo (o timeout), `2` = error.

| Script | Qué vigila | Lo usa |
|---|---|---|
| `slack_watch.py` | Mensajes nuevos en los chats del whitelist | `/nexus-observer` |
| `jira_watch.py` | Tarjetas de Jira: las asignadas nuevas entran al tablero en `entrada`, y se registran los cambios de las que ya están | sesión líder y listener (cada hora) |
| `task_watch.py` | Lo que en el tablero necesita al usuario: permisos, `needs_user`, cambios en Jira, tareas que pasan a `pendiente_negocio`, `qa`, `uat` o `listo_prod` | sesión líder en modo externo |
| `slack_send.py` | (envío) Mensajes de Slack como el usuario, con adjuntos | observer y sesiones |

## jira_watch.py

```powershell
python sensors\jira_watch.py --dry-run     # muestra las novedades sin escribir
python sensors\jira_watch.py --once        # un chequeo
python sensors\jira_watch.py --wait        # sondea cada poll_seconds hasta que llegue algo
```

Config en `~/.claude-projects-hub/jira_watch.json` (ver `jira_watch.example.json`). Las
credenciales se leen de `creds_file`, no se copian. JQL por defecto: asignadas a ti, sin
resolución y no terminadas.

**Cambios en las tarjetas que ya están en el tablero.** Por cada tarea abierta con ref de Jira
guarda una foto (estado, asignada, si está resuelta) en `tasks.checks.jira`. La primera foto no
avisa nada; después, cada cambio queda en la traza (`kind='jira'`). Si Jira devuelve la tarjeta
a una etapa anterior, se la asigna a otra persona o la cierra, además queda en `needs_user`.
Para saber qué es "anterior" o "cerrada" usa el mapa `etapas` (estado de Jira → etapa del
tablero). Sin el mapa, cualquier tarjeta con resolución cuenta como cerrada, y hay flujos que
ponen resolución antes de terminar.

## task_watch.py

```powershell
python sensors\task_watch.py --init        # marca ahora como visto
python sensors\task_watch.py --wait        # sondea cada 20 s hasta que haya avisos
```

Marca de lo visto en `~/.claude-projects-hub/task_watch_state.json`: la primera corrida no
dispara lo viejo.

## Tests

```powershell
cd sensors; python -m unittest test_slack_watch test_slack_send test_task_sensors
```
