#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import argparse
import json
import sys
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "observer"))
import session_observer as so  # noqa: E402
import task_tracker as tt  # noqa: E402

STATE = Path.home() / ".claude-projects-hub" / "task_watch_state.json"
AVISAR_ESTADOS = ("pendiente_negocio", "bloqueado_dependencia", "qa", "uat", "listo_prod")


def current_mark(conn):
    tt.ensure_schema(conn)
    last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0]
    return {"event_id": last, "since": so.now_iso()}


def novedades(conn, mark):
    tt.ensure_schema(conn)
    eventos = conn.execute(
        "SELECT e.id, e.ref, e.kind, e.text, e.created_at, t.title, t.project "
        "FROM task_events e LEFT JOIN tasks t ON t.ref = e.ref WHERE e.id > ? ORDER BY e.id",
        (mark["event_id"],)).fetchall()
    avisos = [{"ref": e["ref"], "title": e["title"] or "", "project": e["project"] or "",
               "kind": e["kind"], "text": e["text"], "at": e["created_at"]}
              for e in eventos
              if e["kind"] in ("esperando_te", "te_necesita", "jira")
              or (e["kind"] == "estado" and e["text"].rsplit(" -> ", 1)[-1] in AVISAR_ESTADOS)]
    nueva_marca = {"event_id": max([mark["event_id"]] + [e["id"] for e in eventos]),
                   "since": so.now_iso()}
    avisos += [{"ref": "", "title": "", "project": s["project"], "kind": "esperando_te",
                "text": s["detail"] or "sesion esperando respuesta", "at": s["last_seen"],
                "session_id": s["session_id"], "branch": s["branch"]}
               for s in conn.execute(
                   "SELECT session_id, project, branch, detail, last_seen FROM task_sessions "
                   "WHERE ref='' AND state='esperando_te' AND last_seen > ?", (mark["since"],))]
    return avisos, nueva_marca


def load_mark(conn):
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return save_mark(current_mark(conn))


def save_mark(mark):
    STATE.write_text(json.dumps(mark), encoding="utf-8")
    return mark


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Avisa lo que en el tablero necesita al usuario: sesiones esperando permiso, "
                    "pedidos explicitos (needs_user), cambios de las tarjetas en Jira y tareas que pasan "
                    "a pendiente_negocio, bloqueado_dependencia, qa, uat o listo_prod. Exit 0 = hay avisos (JSON en stdout), 3 = nada nuevo.")
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--once", action="store_true", help="un chequeo y sale (default)")
    modo.add_argument("--wait", action="store_true", help="sondea hasta que haya avisos")
    modo.add_argument("--init", action="store_true", help="marca ahora como visto y sale")
    ap.add_argument("--poll-seconds", type=int, default=20)
    ap.add_argument("--max-seconds", type=int, default=0, help="tope de espera con --wait")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    inicio = time.monotonic()
    while True:
        with closing(so.db()) as conn:
            if args.init:
                save_mark(current_mark(conn))
                return 0
            avisos, marca = novedades(conn, load_mark(conn))
        save_mark(marca)
        if avisos or not args.wait:
            print(json.dumps(avisos, ensure_ascii=False, indent=2))
            return 0 if avisos else 3
        if args.max_seconds and time.monotonic() - inicio >= args.max_seconds:
            return 3
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
