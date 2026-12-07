#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_observer as so  # noqa: E402

STATES = {
    "SessionStart": "abierta",
    "UserPromptSubmit": "trabajando",
    "Notification": "esperando_te",
    "Stop": "en_pausa",
    "SessionEnd": "cerrada",
}
DEFAULT_PREFIXES = ("RC", "HDA")
LOCAL_PREFIX = "NX"
TITLE_MAX = 90


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
        ref TEXT PRIMARY KEY, title TEXT DEFAULT '', project TEXT DEFAULT '',
        source TEXT DEFAULT '', status TEXT DEFAULT 'entrada', needs_user TEXT DEFAULT '',
        created_at TEXT, updated_at TEXT, checks TEXT DEFAULT '{}')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS task_sessions (
        session_id TEXT PRIMARY KEY, ref TEXT DEFAULT '', project TEXT DEFAULT '',
        cwd TEXT DEFAULT '', branch TEXT DEFAULT '', state TEXT DEFAULT '',
        detail TEXT DEFAULT '', started_at TEXT, last_seen TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS task_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT NOT NULL, kind TEXT DEFAULT 'nota',
        text TEXT DEFAULT '', session_id TEXT DEFAULT '', created_at TEXT)""")


def find_ref(prefixes, *texts):
    pattern = re.compile(r"(?<![a-z0-9])(" + "|".join(map(re.escape, prefixes)) +
                         r")[-_ ]?(\d{3,6})(?!\d)", re.IGNORECASE)
    for text in texts:
        m = pattern.search(text or "")
        if m:
            return f"{m.group(1).upper()}-{m.group(2)}"
    return ""


def is_idle(payload):
    return (payload.get("notification_type") == "idle_prompt"
            or "waiting for your input" in (payload.get("message") or "").lower())


def first_line(text):
    lines = [ln.strip() for ln in so.strip_private(text).splitlines() if ln.strip()]
    return lines[0][:TITLE_MAX] if lines else ""


def event(conn, ref, kind, text, session_id):
    conn.execute("INSERT INTO task_events(ref, kind, text, session_id, created_at) "
                 "VALUES (?,?,?,?,?)", (ref, kind, text, session_id, so.now_iso()))


def process(payload, cfg, conn):
    hook = payload.get("hook_event_name") or ""
    state = "en_pausa" if hook == "Notification" and is_idle(payload) else STATES.get(hook)
    sid = payload.get("session_id") or ""
    cwd = payload.get("cwd") or ""
    if not state or not sid:
        return f"skip: evento '{hook}' sin estado o sin session_id"
    project = so.resolve_project(conn, cwd)
    if not so.should_capture(cfg, project):
        return f"skip: cwd fuera de proyectos capturables ({cwd})"
    ensure_schema(conn)
    prefixes = (*(cfg.get("ticket_prefixes") or DEFAULT_PREFIXES), LOCAL_PREFIX)
    prev = conn.execute("SELECT ref, state FROM task_sessions WHERE session_id=?",
                        (sid,)).fetchone()
    first_prompt = hook == "UserPromptSubmit" and (prev is None or prev["state"] == "abierta")
    prompt = payload.get("prompt", "") if first_prompt else ""
    branch = so.git_branch(cwd)
    ref = (find_ref(prefixes, branch, cwd) or (prev["ref"] if prev else "")
           or find_ref(prefixes, so.strip_private(prompt)))
    detail = (payload.get("message") or "")[:200] if state == "esperando_te" else ""
    now = so.now_iso()
    conn.execute("""
        INSERT INTO task_sessions(session_id, ref, project, cwd, branch, state, detail,
                                  started_at, last_seen)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(session_id) DO UPDATE SET
            ref=excluded.ref, project=excluded.project, cwd=excluded.cwd,
            branch=excluded.branch, state=excluded.state, detail=excluded.detail,
            last_seen=excluded.last_seen
    """, (sid, ref, project, cwd, branch, state, detail, now, now))
    if ref:
        conn.execute("INSERT OR IGNORE INTO tasks(ref, project, source, status, created_at, "
                     "updated_at) VALUES (?, ?, 'sesion', 'desarrollo', ?, ?)",
                     (ref, project, now, now))
        if prompt:
            conn.execute("UPDATE tasks SET title=? WHERE ref=? AND title=''",
                         (first_line(prompt), ref))
        if not prev or prev["ref"] != ref:
            event(conn, ref, "sesion", f"{project} · {branch or 'sin rama'}", sid)
        elif state == "esperando_te" and prev["state"] != "esperando_te":
            event(conn, ref, "esperando_te", detail, sid)
        elif state == "cerrada":
            event(conn, ref, "sesion_cerrada", f"{project} · {branch or 'sin rama'}", sid)
    conn.commit()
    return f"ok: {project} {state} ref={ref or '-'}"


def main():
    if os.environ.get("NEXUS_LISTENER"):
        return 0
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else None
        if not payload:
            return 0
        with so.db() as conn:
            process(payload, so.load_config(), conn)
    except Exception as exc:  # noqa: BLE001
        so.log(f"task_tracker ERROR: {exc!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
