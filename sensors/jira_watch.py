#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "observer"))
import session_observer as so  # noqa: E402
import task_tracker as tt  # noqa: E402

CONFIG = Path.home() / ".claude-projects-hub" / "jira_watch.json"
DEFAULT_JQL = ("assignee = currentUser() AND resolution = Unresolved AND statusCategory != Done "
               "ORDER BY updated DESC")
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


def search(cfg):
    query = urllib.parse.urlencode({"jql": cfg.get("jql") or DEFAULT_JQL,
                                    "fields": "summary,status", "maxResults": 100})
    auth = base64.b64encode(f"{cfg['email']}:{cfg['api_token']}".encode()).decode()
    req = urllib.request.Request(f"{cfg['base_url']}/rest/api/3/search/jql?{query}",
                                 headers={"Authorization": f"Basic {auth}",
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8")).get("issues", [])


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


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Lleva las tarjetas de Jira asignadas al tablero de tareas (estado entrada). "
                    "Exit 0 = hay nuevas (JSON en stdout), 3 = nada nuevo, 2 = error.")
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--once", action="store_true", help="un chequeo y sale (default)")
    modo.add_argument("--wait", action="store_true", help="sondea hasta que llegue algo nuevo")
    ap.add_argument("--dry-run", action="store_true", help="muestra las nuevas sin escribir")
    ap.add_argument("--max-seconds", type=int, default=0, help="tope de espera con --wait")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config()
    poll = int(cfg.get("poll_seconds", 300))
    inicio, errores = time.monotonic(), 0
    while True:
        try:
            issues = search(cfg)
            errores = 0
        except (OSError, ValueError) as exc:
            errores += 1
            auth = isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403)
            if not args.wait or auth or errores >= MAX_ERRORS:
                print(f"Error consultando Jira: {exc}", file=sys.stderr)
                return 2
            issues = None
        if issues is not None:
            with closing(so.db()) as conn:
                nuevas = sync(conn, issues, args.dry_run)
            if nuevas or not args.wait:
                print(json.dumps(nuevas, ensure_ascii=False, indent=2))
                return 0 if nuevas else 3
        if args.max_seconds and time.monotonic() - inicio >= args.max_seconds:
            return 3
        time.sleep(poll)


if __name__ == "__main__":
    sys.exit(main())
