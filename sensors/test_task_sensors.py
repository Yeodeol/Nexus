import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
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


def tarjeta(key, status, asignada="Yo"):
    return {"key": key, "fields": {"summary": "x", "status": {"name": status},
                                   "assignee": {"displayName": asignada} if asignada else None}}


class JiraCambiosTestCase(SensorTestCase):
    def setUp(self):
        super().setUp()
        self.conn.execute("INSERT INTO tasks(ref, status, needs_user) VALUES "
                          "('RC-1', 'uat', ''), ('NX-001', 'desarrollo', ''), "
                          "('RC-2', 'cerrado', '')")
        self.leidas, self.autor = [], {"accountId": "me"}

    def seguir(self, asignadas, sueltas=None):
        def leer(key):
            self.leidas.append(key)
            return (sueltas or {}).get(key)
        return jw.seguir_cambios(self.conn, asignadas, leer, lambda key, campo: self.autor, "me")

    def needs(self):
        return self.conn.execute("SELECT needs_user FROM tasks WHERE ref='RC-1'").fetchone()[0]

    def eventos(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT kind, text FROM task_events WHERE ref='RC-1' ORDER BY id")]

    def test_la_primera_foto_es_silenciosa_y_no_lee_tareas_sin_jira(self):
        self.assertEqual(self.seguir([tarjeta("RC-1", "In Review")]), [])
        checks = self.conn.execute("SELECT checks FROM tasks WHERE ref='RC-1'").fetchone()[0]
        self.assertEqual(json.loads(checks)["jira"],
                         {"status": "In Review", "asignada": "Yo", "sprint": None})
        self.assertEqual(self.eventos(), [])
        self.assertEqual(self.leidas, [])

    def test_lo_que_mueves_tu_queda_solo_en_la_traza(self):
        self.seguir([tarjeta("RC-1", "In Review")])
        cambios = self.seguir([], {"RC-1": tarjeta("RC-1", "Awaiting UAT")})
        self.assertEqual(cambios, [{"ref": "RC-1", "aviso": "",
                                    "cambios": ["jira: In Review -> Awaiting UAT (tu)"]}])
        self.assertEqual(self.needs(), "")
        self.assertEqual(self.leidas, ["RC-1"])

    def test_lo_que_mueve_otra_persona_te_necesita(self):
        self.seguir([tarjeta("RC-1", "Awaiting UAT")])
        self.autor = {"accountId": "tester", "displayName": "Tester"}
        self.seguir([tarjeta("RC-1", "In Progress")])
        self.assertEqual(self.needs(), "Tester la movio en Jira a In Progress")
        self.seguir([tarjeta("RC-1", "In Progress", "Otra")])
        self.assertEqual(self.needs(), "Tester la movio en Jira a In Progress · "
                                       "Tester la asigno en Jira a Otra")
        self.assertEqual(self.eventos(), [
            ("jira", "jira: Awaiting UAT -> In Progress (Tester)"),
            ("te_necesita", "Tester la movio en Jira a In Progress"),
            ("jira", "jira: asignada a Otra (Tester)"),
            ("te_necesita", "Tester la asigno en Jira a Otra")])

    def test_una_foto_vieja_con_otros_campos_se_actualiza_sin_avisar(self):
        foto_vieja = {"status": "In Review", "asignada": "Yo", "mia": True, "resuelta": False}
        self.conn.execute("UPDATE tasks SET checks=? WHERE ref='RC-1'",
                          (json.dumps({"jira": foto_vieja}),))
        self.assertEqual(self.seguir([tarjeta("RC-1", "In Review")]), [])
        self.assertEqual(self.eventos(), [])


    def test_guarda_el_sprint_vigente_y_sigue_el_paso_al_siguiente(self):
        s93 = {"id": 405, "name": "Sprint 93", "state": "closed",
               "startDate": "2026-11-16T16:02:54.107Z", "endDate": "2026-11-30T16:02:51.000Z"}
        s94 = {"id": 406, "name": "Sprint 94", "state": "active",
               "startDate": "2026-11-30T16:48:28.669Z", "endDate": "2026-12-14T03:00:00.000Z"}
        s95 = {"id": 407, "name": "Sprint 95", "state": "future"}
        card = tarjeta("RC-1", "In Review")
        card["fields"][jw.SPRINT_FIELD] = [s94, s93]
        self.seguir([card])
        inicio = datetime(2026, 11, 30, 16, 48, 28, tzinfo=timezone.utc).astimezone()
        self.assertEqual(self.sprint(), {"id": 406, "nombre": "Sprint 94", "estado": "active",
                                         "inicio": inicio.replace(tzinfo=None).isoformat(),
                                         "fin": self.sprint()["fin"]})
        card["fields"][jw.SPRINT_FIELD] = [s93, {**s94, "state": "closed"}, s95]
        self.assertEqual(self.seguir([card]), [])
        self.assertEqual((self.sprint()["id"], self.sprint()["inicio"]), (407, ""))
        self.assertEqual(self.eventos(), [])

    def test_completa_una_vez_el_sprint_de_las_cerradas_sin_avisar(self):
        s94 = {"id": 406, "name": "Sprint 94", "state": "active",
               "startDate": "2026-11-30T16:48:28.669Z", "endDate": "2026-12-14T03:00:00.000Z"}
        self.conn.execute("UPDATE tasks SET checks=? WHERE ref='RC-2'",
                          (json.dumps({"jira": {"status": "Entregado", "asignada": "Yo"}}),))
        self.conn.execute("INSERT INTO tasks(ref, status) VALUES ('RC-3', 'cerrado'), "
                          "('NX-002', 'cerrado')")
        card = tarjeta("RC-2", "Otro estado")
        card["fields"][jw.SPRINT_FIELD] = [s94]
        leidas = []

        def leer(key):
            leidas.append(key)
            return {"RC-2": card}.get(key)
        self.assertEqual(jw.completar_sprints(self.conn, leer, dry_run=True), ["RC-2", "RC-3"])
        self.assertNotIn("sprint", self.jira("RC-2"))
        self.assertEqual(jw.completar_sprints(self.conn, leer), ["RC-2", "RC-3"])
        rc2 = self.jira("RC-2")
        self.assertEqual((rc2["status"], rc2["sprint"]["nombre"]), ("Entregado", "Sprint 94"))
        self.assertEqual(self.jira("RC-3"), {"sprint": None})
        self.assertEqual(jw.completar_sprints(self.conn, leer), [])
        self.assertEqual(leidas, ["RC-2", "RC-3", "RC-2", "RC-3"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM task_events").fetchone()[0], 0)

    def jira(self, ref):
        checks = self.conn.execute("SELECT checks FROM tasks WHERE ref=?", (ref,)).fetchone()[0]
        return json.loads(checks or "{}").get("jira")

    def sprint(self):
        checks = self.conn.execute("SELECT checks FROM tasks WHERE ref='RC-1'").fetchone()[0]
        return json.loads(checks)["jira"]["sprint"]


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
        self.evento("RC-1", "estado", "desarrollo -> bloqueado_dependencia")
        self.evento("RC-1", "estado", "bloqueado_dependencia -> qa")
        self.evento("RC-1", "estado", "beta: qa -> uat")
        self.evento("RC-1", "jira", "jira: In Progress -> In Review")
        avisos, nueva = tw.novedades(self.conn, marca)
        self.assertEqual([(a["kind"], a["text"]) for a in avisos],
                         [("te_necesita", "credencial del ambiente dev"),
                          ("estado", "desarrollo -> bloqueado_dependencia"),
                          ("estado", "bloqueado_dependencia -> qa"), ("estado", "beta: qa -> uat"),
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
