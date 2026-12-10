#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "observer"))
import session_observer as so  # noqa: E402
import task_tracker as tt  # noqa: E402

CONFIG = Path.home() / ".claude-projects-hub" / "jira_watch.json"
DEFAULT_JQL = ("assignee = currentUser() AND resolution = Unresolved AND statusCategory != Done "
               "ORDER BY updated DESC")
SPRINT_FIELD = "customfield_10021"
FIELDS = f"summary,status,assignee,{SPRINT_FIELD}"
JIRA_REF = re.compile(r"[A-Z][A-Z0-9]*-\d+")
MAX_ERRORS = 10


def load_config(path=CONFIG):
    if not path.exists():
        sys.exit(f"Falta {path}: copia sensors/jira_watch.example.json y completalo.")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    creds = cfg
    if cfg.get("creds_file"):
        creds = json.loads(Path(cfg["creds_file"]).expanduser().read_text(encoding="utf-8"))

    def pick(*keys):
        return next((creds[k] for k in keys if creds.get(k)), "")

    cfg["base_url"] = pick("base_url", "confluence_url").rstrip("/")
    cfg["email"] = pick("email", "confluence_email")
    cfg["api_token"] = pick("api_token", "confluence_api_token")
    if not (cfg["base_url"] and cfg["email"] and cfg["api_token"]):
        sys.exit("Faltan base_url, email o api_token (en el config o en creds_file).")
    return cfg


def _get(cfg, path, params=None):
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    auth = base64.b64encode(f"{cfg['email']}:{cfg['api_token']}".encode()).decode()
    req = urllib.request.Request(f"{cfg['base_url']}/{path}{query}",
                                 headers={"Authorization": f"Basic {auth}",
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def search(cfg):
    return _get(cfg, "rest/api/3/search/jql", {"jql": cfg.get("jql") or DEFAULT_JQL,
                                               "fields": FIELDS, "maxResults": 100}
                ).get("issues", [])


def get_issue(cfg, key):
    try:
        return _get(cfg, f"rest/api/3/issue/{urllib.parse.quote(key)}", {"fields": FIELDS})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def autor_del_cambio(cfg, key, campo):
    ruta = f"rest/api/3/issue/{urllib.parse.quote(key)}/changelog"
    total = _get(cfg, ruta, {"maxResults": 1}).get("total", 0)
    historia = _get(cfg, ruta, {"startAt": max(0, total - 20), "maxResults": 20}).get("values", [])
    for cambio in reversed(historia):
        if any(item.get("field") == campo for item in cambio.get("items", [])):
            return cambio.get("author") or {}
    return {}


def sync(conn, issues, dry_run=False):
    tt.ensure_schema(conn)
    nuevas = []
    for issue in issues:
        ref = issue["key"].upper()
        if conn.execute("SELECT 1 FROM tasks WHERE ref=?", (ref,)).fetchone():
            continue
        fields = issue.get("fields") or {}
        nueva = {"ref": ref, "title": (fields.get("summary") or "")[:tt.TITLE_MAX],
                 "jira_status": (fields.get("status") or {}).get("name", "")}
        nuevas.append(nueva)
        if not dry_run:
            now = so.now_iso()
            conn.execute("INSERT INTO tasks(ref, title, source, status, created_at, updated_at) "
                         "VALUES (?, ?, 'jira', 'entrada', ?, ?)", (ref, nueva["title"], now, now))
            tt.event(conn, ref, "creada", f"entrada (jira: {nueva['jira_status']})", "")
    conn.commit()
    return nuevas


def _hora_local(fecha):
    if not fecha:
        return ""
    utc = datetime.fromisoformat(fecha.replace("Z", "+00:00"))
    return utc.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def sprint_vigente(sprints):
    if not sprints:
        return None
    s = max(sprints, key=lambda x: (x.get("state") != "closed", x.get("startDate") or ""))
    return {"id": s["id"], "nombre": s.get("name", ""), "estado": s.get("state", ""),
            "inicio": _hora_local(s.get("startDate")), "fin": _hora_local(s.get("endDate"))}


def foto(fields):
    return {"status": (fields.get("status") or {}).get("name", ""),
            "asignada": (fields.get("assignee") or {}).get("displayName", ""),
            "sprint": sprint_vigente(fields.get(SPRINT_FIELD))}


def _quien(autor, yo):
    return "tu" if yo and autor.get("accountId") == yo else (autor.get("displayName") or "alguien")


def diferencias(antes, ahora, autor_de, yo):
    textos, avisos = [], []
    if ahora["status"] != antes.get("status"):
        quien = _quien(autor_de("status"), yo)
        textos.append(f"jira: {antes.get('status')} -> {ahora['status']} ({quien})")
        if quien != "tu":
            avisos.append(f"{quien} la movio en Jira a {ahora['status']}")
    if ahora["asignada"] != antes.get("asignada"):
        quien = _quien(autor_de("assignee"), yo)
        textos.append(f"jira: asignada a {ahora['asignada'] or 'nadie'} ({quien})")
        if quien != "tu":
            avisos.append(f"{quien} la asigno en Jira a {ahora['asignada'] or 'nadie'}")
    return textos, " · ".join(avisos)


def _registrar(conn, tarea, checks, textos, aviso):
    ref, needs = tarea["ref"], tarea["needs_user"]
    if aviso and aviso not in needs:
        needs = f"{needs} · {aviso}" if needs else aviso
    sets, valores = "checks=?, needs_user=?", [json.dumps(checks, ensure_ascii=False), needs]
    if textos or aviso:
        sets, valores = sets + ", updated_at=?", valores + [so.now_iso()]
    conn.execute(f"UPDATE tasks SET {sets} WHERE ref=?", (*valores, ref))
    for texto in textos:
        tt.event(conn, ref, "jira", texto, "")
    if aviso:
        tt.event(conn, ref, "te_necesita", aviso, "")


def _es_jira(ref):
    return bool(JIRA_REF.fullmatch(ref)) and not ref.startswith(f"{tt.LOCAL_PREFIX}-")


def seguir_cambios(conn, issues, leer_issue, autor_de, yo, dry_run=False):
    tt.ensure_schema(conn)
    asignadas = {i["key"].upper(): i for i in issues}
    cambios = []
    tareas = conn.execute("SELECT ref, needs_user, checks FROM tasks "
                          "WHERE status<>'cerrado'").fetchall()
    for tarea in tareas:
        ref = tarea["ref"]
        if not _es_jira(ref):
            continue
        issue = asignadas.get(ref) or leer_issue(ref)
        if issue is None:
            continue
        checks = json.loads(tarea["checks"] or "{}")
        antes, ahora = checks.get("jira"), foto(issue.get("fields") or {})
        if ahora == antes:
            continue
        textos, aviso = (diferencias(antes, ahora, lambda campo: autor_de(ref, campo), yo)
                         if antes else ([], ""))
        if textos or aviso:
            cambios.append({"ref": ref, "cambios": textos, "aviso": aviso})
        if not dry_run:
            checks["jira"] = ahora
            _registrar(conn, tarea, checks, textos, aviso)
    conn.commit()
    return cambios


def completar_sprints(conn, leer_issue, dry_run=False):
    tt.ensure_schema(conn)
    completadas = []
    for tarea in conn.execute("SELECT ref, checks FROM tasks WHERE status='cerrado'").fetchall():
        checks = json.loads(tarea["checks"] or "{}")
        jira = checks.get("jira") or {}
        if not _es_jira(tarea["ref"]) or "sprint" in jira:
            continue
        fields = (leer_issue(tarea["ref"]) or {}).get("fields") or {}
        checks["jira"] = {**jira, "sprint": sprint_vigente(fields.get(SPRINT_FIELD))}
        completadas.append(tarea["ref"])
        if not dry_run:
            conn.execute("UPDATE tasks SET checks=? WHERE ref=?",
                         (json.dumps(checks, ensure_ascii=False), tarea["ref"]))
    conn.commit()
    return completadas


def run_once(cfg, dry_run=False):
    issues = search(cfg)
    yo = _get(cfg, "rest/api/3/myself").get("accountId", "")
    with closing(so.db()) as conn:
        nuevas = sync(conn, issues, dry_run)
        cambios = seguir_cambios(conn, issues, lambda key: get_issue(cfg, key),
                                 lambda key, campo: autor_del_cambio(cfg, key, campo), yo, dry_run)
        completar_sprints(conn, lambda key: get_issue(cfg, key), dry_run)
    return {"nuevas": nuevas, "cambios": cambios}


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Lleva las tarjetas de Jira asignadas al tablero de tareas (estado entrada) y "
                    "registra los cambios de las que ya estan (estado y asignacion, y quien los hizo). "
                    "Exit 0 = hay novedades (JSON en stdout), 3 = nada nuevo, 2 = error.")
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--once", action="store_true", help="un chequeo y sale (default)")
    modo.add_argument("--wait", action="store_true", help="sondea hasta que haya novedades")
    ap.add_argument("--dry-run", action="store_true", help="muestra las novedades sin escribir")
    ap.add_argument("--max-seconds", type=int, default=0, help="tope de espera con --wait")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config()
    poll = int(cfg.get("poll_seconds", 300))
    inicio, errores = time.monotonic(), 0
    while True:
        try:
            novedades = run_once(cfg, args.dry_run)
            errores = 0
        except (OSError, ValueError) as exc:
            errores += 1
            auth = isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403)
            if not args.wait or auth or errores >= MAX_ERRORS:
                print(f"Error consultando Jira: {exc}", file=sys.stderr)
                return 2
            novedades = None
        if novedades is not None:
            hay = bool(novedades["nuevas"] or novedades["cambios"])
            if hay or not args.wait:
                print(json.dumps(novedades, ensure_ascii=False, indent=2))
                return 0 if hay else 3
        if args.max_seconds and time.monotonic() - inicio >= args.max_seconds:
            return 3
        time.sleep(poll)


if __name__ == "__main__":
    sys.exit(main())
