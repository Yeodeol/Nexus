import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jira_watch as jw  # noqa: E402
import task_watch as tw  # noqa: E402

so, tt = jw.so, jw.tt


def issue(key, summary, status="Por hacer"):
    return {"key": key, "fields": {"summary": summary, "status": {"name": status}}}


class SensorTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = so.db(Path(self.tmp.name) / "hub.db")
        tt.ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class JiraWatchTestCase(SensorTestCase):
    def test_lleva_las_asignadas_a_entrada_una_sola_vez(self):
        self.conn.execute("INSERT INTO tasks(ref, status) VALUES ('RC-1001', 'uat')")
        issues = [issue("RC-1001", "ya estaba"), issue("rc-1002", "Exportar informe")]
        nuevas = jw.sync(self.conn, issues)
        self.assertEqual([n["ref"] for n in nuevas], ["RC-1002"])
        fila = self.conn.execute("SELECT title, source, status FROM tasks WHERE ref='RC-1002'")
        self.assertEqual(tuple(fila.fetchone()), ("Exportar informe", "jira", "entrada"))
        evento = self.conn.execute("SELECT kind, text FROM task_events").fetchone()
        self.assertEqual(tuple(evento), ("creada", "entrada (jira: Por hacer)"))
        self.assertEqual(jw.sync(self.conn, issues), [])

    def test_dry_run_no_escribe(self):
        self.assertEqual(len(jw.sync(self.conn, [issue("RC-1003", "x")], dry_run=True)), 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)

    def test_lee_credenciales_de_un_archivo_aparte(self):
        creds = Path(self.tmp.name) / "creds.json"
        creds.write_text(json.dumps({"confluence_url": "https://x.example/", "confluence_email":
                                     "a@b.c", "confluence_api_token": "t"}), encoding="utf-8")
        cfg_path = Path(self.tmp.name) / "jira_watch.json"
        cfg_path.write_text(json.dumps({"creds_file": str(creds)}), encoding="utf-8")
        cfg = jw.load_config(cfg_path)
        self.assertEqual((cfg["base_url"], cfg["email"], cfg["api_token"]),
                         ("https://x.example", "a@b.c", "t"))


class TaskWatchTestCase(SensorTestCase):
    def evento(self, ref, kind, text):
        tt.event(self.conn, ref, kind, text, "")

    def test_avisa_solo_lo_que_necesita_al_usuario(self):
        self.conn.execute("INSERT INTO tasks(ref, title, project) VALUES ('RC-1', 'informe', 'alpha')")
        self.evento("RC-1", "nota", "vieja")
        marca = tw.current_mark(self.conn)
        self.evento("RC-1", "nota", "paso hecho")
        self.evento("RC-1", "estado", "entrada -> desarrollo")
        self.evento("RC-1", "te_necesita", "credencial del ambiente dev")
        self.evento("RC-1", "estado", "desarrollo -> qa")
        self.evento("RC-1", "estado", "beta: qa -> uat")
        avisos, nueva = tw.novedades(self.conn, marca)
        self.assertEqual([(a["kind"], a["text"]) for a in avisos],
                         [("te_necesita", "credencial del ambiente dev"),
                          ("estado", "desarrollo -> qa"), ("estado", "beta: qa -> uat")])
        self.assertEqual(avisos[0]["title"], "informe")
        self.assertEqual(tw.novedades(self.conn, nueva)[0], [])

    def test_avisa_sesiones_sin_tarea_esperando_permiso(self):
        marca = {"event_id": 0, "since": "2026-01-01T00:00:00"}
        self.conn.execute("INSERT INTO task_sessions(session_id, ref, project, branch, state, "
                          "detail, last_seen) VALUES ('s1', '', 'alpha', 'main', 'esperando_te', "
                          "'Claude needs your permission to use Bash', '2026-01-02T00:00:00')")
        avisos, _ = tw.novedades(self.conn, marca)
        self.assertEqual([(a["session_id"], a["kind"]) for a in avisos], [("s1", "esperando_te")])

    def test_sin_marca_previa_no_dispara_lo_viejo(self):
        self.evento("RC-1", "te_necesita", "vieja")
        with mock.patch.object(tw, "STATE", Path(self.tmp.name) / "state.json"):
            avisos, _ = tw.novedades(self.conn, tw.load_mark(self.conn))
        self.assertEqual(avisos, [])


if __name__ == "__main__":
    unittest.main()
