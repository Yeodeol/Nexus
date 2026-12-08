# Listener autónomo de Nexus

Daemon que **auto-resuelve** el trabajo cross-sistema: sondea el hub (`hub.db`) y, cuando
aparece un **handoff** o una **consulta** dirigida a un proyecto *opt-in*, despierta a ese
proyecto lanzando un **Claude Code headless** (`claude -p`) con `cwd` = la raíz del repo.

Cierra las Fases 4–5 del roadmap: el Sistema B se resuelve solo, sin que abras su sesión a
mano. La respuesta vuelve al **buzón** del que preguntó (`read_messages`) y queda en la
bitácora (`auto_runs`, visible con `list_auto_runs` y en el dashboard).

## Qué hace el agente despertado

- **Consulta simple** (una duda: de dónde sale X, qué devuelve Y, si Z es reutilizable, un
  contrato) → investiga **read-only** (Read/Grep/Glob + `get_project_context` + fichas via
  `get_knowledge`/`nexus_search`) y responde con `post_message(kind='answer')`; si vino como
  handoff, lo cierra con `consume_handoff`.
- **Requerimiento** (pide cambiar código) → **NO** toca código ni git: redacta un **borrador
  de alcance** (`checkpoint`) y avisa por el buzón; deja el handoff **pending** para vos.
- **Idle (sin items)** → refresca las **fichas de conocimiento** de los proyectos
  configurados (`knowledge_projects`, default = `responders`): un agente **documentador**
  read-only explora el repo, guarda fichas (`save_knowledge`) y mantiene el mapa de
  capacidades (`declare_capability`). El refresh es **git-aware**: solo si el HEAD del repo
  cambió desde la última ficha (la edad `knowledge_refresh_days` es fallback sin git; 0 =
  desactivado). Máximo un refresh por ciclo; `--refresh-knowledge` fuerza todas.
- **Git sync (opt-in)** → cada `git_sync_hours` actualiza los repos de `git_sync_projects`
  de forma segura: `fetch` siempre, `pull --ff-only` **solo** si el repo está limpio y en la
  rama default del remoto (nunca commit/merge/push/checkout; si no puede, reporta y no toca).
  Pensado para repos donde sos consumidor (otro equipo desarrolla). `--git-sync` fuerza ahora.
- **Respaldo de `hub.db`** → una copia por día en `~/.claude-projects-hub/backups/hub-AAAAMMDD.db`
  (API `backup` de sqlite, segura con la base en uso). Guarda las últimas `backup_keep_days`.
- **Limpieza diaria** (`limpieza.py`) → una vez al día: Docker (contenedores detenidos de más
  de 24 h, imágenes colgadas, caché de build), MySQL local `127.0.0.1:3306` (réplicas del CI
  `<x>_ci_<y>` de más de 6 h y binlogs de más de `limpieza_binlogs_dias`) y tamaño del vhdx de
  Docker y espacio libre de C:. Log en `~/.claude-projects-hub/limpieza.log` y una fila por
  componente y día en `auto_runs` (`limpieza-docker|mysql|disco`). Manual:
  `python listener/limpieza.py [--borrar <base> ...]`.
- **Jira** → si existe `~/.claude-projects-hub/jira_watch.json`, corre la misma sincronización
  que `sensors/jira_watch.py --once` (tarjetas nuevas y cambios): en cada `--once` y cada hora
  en modo daemon. Un error de Jira se registra en el log y no detiene el listener.

## Seguridad

- Allowlist estrecha de tools: **solo lectura** + tools del hub. **Sin** `Write`/`Edit`/`Bash`,
  sin `delete_project`/`send_handoff`/`declare_capability` (ver `ALLOWED_TOOLS` en el `.py`).
- `--permission-mode default` en headless ⇒ lo no permitido se **deniega** (no pregunta).
- **Timeout** por agente, **concurrencia** acotada, **opt-in** por `config.json`, e
  **idempotencia con reintentos** (tabla `auto_runs`: una corrida por item; si queda en
  **error** se reintenta tras `retry_cooldown` segundos, hasta `1+max_retries` intentos).
- **Log completo por corrida** (stdout+stderr) en `~/.claude-projects-hub/listener-runs/`
  — el `result` de `auto_runs` referencia el archivo cuando hay error.
- **Watermark**: por defecto solo procesa items **nuevos** (creados tras arrancar), así no
  re-dispara el backlog viejo. Usá `--backlog` para incluirlo a propósito.
- Motor: la **suscripción** de Claude Code (`claude -p`), sin API key de pago.

## Configuración

Copiá `config.example.json` a `config.json` (este último está *gitignored*) y listá en
`responders` los proyectos que **pueden** auto-responder:

```json
{ "responders": ["proyecto-a", "proyecto-b"], "poll_interval": 15, "timeout": 240,
  "max_concurrent": 2, "model": "sonnet", "max_retries": 1, "retry_cooldown": 300,
  "knowledge_refresh_days": 7, "knowledge_projects": [], "knowledge_timeout": 600,
  "git_sync_projects": [], "git_sync_hours": 24 }
```

- `max_retries` / `retry_cooldown`: reintentos extra de items en error y su espera.
- `knowledge_refresh_days`: fallback por edad para repos sin git (0 desactiva el refresh).
- `knowledge_projects`: qué proyectos documentar (vacío = los `responders`).
- `git_sync_projects`: repos que se actualizan solos (pull ff-only con guardas). Poné acá
  los proyectos donde sos consumidor pasivo.
- `git_sync_hours`: cada cuántas horas corre el sync (0 = desactivado).
- `backup_keep_days`: cuántos respaldos diarios de `hub.db` se guardan (0 = sin respaldo).
- `limpieza_diaria`: activa la limpieza diaria. `limpieza_vhdx_max_gb` / `limpieza_c_min_libre_gb`:
  umbrales del aviso. `limpieza_volumenes_anonimos`: borra los volúmenes anónimos sin uso
  (default no: solo los lista). `limpieza_binlogs_dias`: purga binlogs más viejos (0 = no).

Override del modelo por entorno: `NEXUS_RESOLVER_MODEL`.

## Uso

```powershell
python listener/nexus_listener.py --once --dry-run --backlog   # ver qué tomaría (no lanza)
python listener/nexus_listener.py --once                       # drena lo nuevo y sale
python listener/nexus_listener.py                              # daemon (bucle, baja latencia)
python listener/nexus_listener.py --project respaldos-scraps   # acota a un proyecto opt-in
```

Para que corra solo (sin consola), registralo como Tarea Programada (`--once` cada N min):

```powershell
.\listener\register_task.ps1 -IntervalMinutes 5
```

### Toggle de 1 clic (encender/apagar a demanda)

Si preferís tenerlo **apagado** y prenderlo solo cuando lo necesitás, `nexus_toggle.ps1` es
un interruptor: el mismo clic **arranca** el daemon en bucle (~tiempo real, sin consola, vía
`pythonw`) si está apagado, o lo **detiene** si está encendido. Avisa el nuevo estado con un
popup. Detecta el estado por la línea de comando del proceso (sin PID-file).

Crea un acceso directo en el escritorio que lo dispare:

```powershell
$ws=New-Object -ComObject WScript.Shell; $l=$ws.CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\Nexus Listener (ON-OFF).lnk"); $l.TargetPath="$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"; $l.Arguments='-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "'+$PSScriptRoot+'\nexus_toggle.ps1"'; $l.WorkingDirectory=$PSScriptRoot; $l.Save()
```

Logs del daemon y de las pasadas `--once` con `pythonw` (tarea programada):
`~/.claude-projects-hub/nexus_listener.log` (y `.err.log`), con fecha y hora por línea. Bajá
`poll_interval` en `config.json` si querés que escuche aún más seguido que cada 15s.

## Cómo lo gatilla una sesión

- **Consulta** (duda): `ask_provider(from_project="A", question="...", to_project="B")`
  → deja un `message kind='question'`; el listener lo toma y B responde a tu buzón.
- **Requerimiento** (trabajo accionable): `send_handoff(...)` como siempre → el listener
  despierta a B, que deja un **borrador** y avisa; el handoff queda pendiente para vos.

## Flags del CLI

| Flag | Efecto |
|---|---|
| `--once` | procesa el backlog actual y sale (ideal para Tarea Programada) |
| `--dry-run` | muestra qué tomaría, sin lanzar agentes |
| `--backlog` | incluye items viejos (ignora el watermark) |
| `--project X` | solo ese proyecto (debe ser opt-in) |
| `--since ISO` | watermark explícito (solo items posteriores) |
| `--refresh-knowledge` | fuerza el refresh de TODAS las fichas ahora (ignora frescura) |
| `--git-sync` | fuerza el sync de repos ahora (ignora el calendario de `git_sync_hours`) |
