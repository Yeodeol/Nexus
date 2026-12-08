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


def tarjeta(key, status, asignada="Yo", account="me", resolution=None):
    return {"key": key, "fields": {"summary": "x", "status": {"name": status},
                                   "assignee": {"displayName": asignada, "accountId": account}
                                   if asignada else None,
                                   "resolution": resolution}}


ETAPAS = {"In Progress": "desarrollo", "In Review": "qa", "Awaiting UAT": "uat",
          "Done": "cerrado"}


class JiraCambiosTestCase(SensorTestCase):
    def setUp(self):
        super().setUp()
        self.conn.execute("INSERT INTO tasks(ref, status, needs_user) VALUES "
                          "('RC-1', 'qa', ''), ('NX-001', 'desarrollo', ''), "
                          "('RC-2', 'cerrado', '')")
        self.leidas = []

    def seguir(self, asignadas, sueltas=None):
        def leer(key):
            self.leidas.append(key)
            return (sueltas or {}).get(key)
        return jw.seguir_cambios(self.conn, asignadas, leer, "me", ETAPAS)

    def tarea(self):
        fila = self.conn.execute("SELECT needs_user, checks FROM tasks WHERE ref='RC-1'").fetchone()
        return fila["needs_user"], json.loads(fila["checks"])

    def eventos(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT kind, text FROM task_events WHERE ref='RC-1' ORDER BY id")]

    def test_la_primera_foto_es_silenciosa_y_no_lee_tareas_sin_jira(self):
        self.assertEqual(self.seguir([tarjeta("RC-1", "In Review")]), [])
        self.assertEqual(self.tarea()[1]["jira"]["status"], "In Review")
        self.assertEqual(self.eventos(), [])
        self.assertEqual(self.leidas, [])

    def test_avanzar_en_jira_queda_en_la_traza_sin_pedirte_nada(self):
        self.seguir([tarjeta("RC-1", "In Review")])
        cambios = self.seguir([], {"RC-1": tarjeta("RC-1", "Awaiting UAT", resolution={"n": 1})})
        self.assertEqual(cambios, [{"ref": "RC-1", "cambios": ["jira: In Review -> Awaiting UAT"],
                                    "aviso": ""}])
        self.assertEqual(self.tarea()[0], "")
        self.assertEqual(self.eventos(), [("jira", "jira: In Review -> Awaiting UAT")])

    def test_devuelta_reasignada_o_cerrada_te_necesita(self):
        self.seguir([tarjeta("RC-1", "In Review")])
        self.seguir([tarjeta("RC-1", "In Progress")])
        self.assertIn("Jira la devolvio a In Progress", self.tarea()[0])
        self.seguir([], {"RC-1": tarjeta("RC-1", "In Progress", "Otra", "otra")})
        self.assertIn("Jira la asigno a Otra", self.tarea()[0])
        self.seguir([], {"RC-1": tarjeta("RC-1", "Done", "Otra", "otra", {"n": 1})})
        self.assertIn("Jira la cerro (Done)", self.tarea()[0])
        self.assertEqual([k for k, _ in self.eventos()],
                         ["jira", "te_necesita", "jira", "te_necesita", "jira", "te_necesita"])

    def test_sin_mapa_de_etapas_la_resolucion_cuenta_como_cierre(self):
        self.seguir([tarjeta("RC-1", "In Review")])
        jw.seguir_cambios(self.conn, [], lambda k: tarjeta(k, "Listo", resolution={"n": 1}),
                          "me", {})
        self.assertIn("Jira la cerro (Listo)", self.tarea()[0])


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
        self.evento("RC-1", "jira", "jira: In Progress -> In Review")
        avisos, nueva = tw.novedades(self.conn, marca)
        self.assertEqual([(a["kind"], a["text"]) for a in avisos],
                         [("te_necesita", "credencial del ambiente dev"),
                          ("estado", "desarrollo -> qa"), ("estado", "beta: qa -> uat"),
                          ("jira", "jira: In Progress -> In Review")])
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
