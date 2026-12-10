#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tareas  # noqa: E402

AHORA = datetime(2026, 12, 7, 18, 0)


def iso(**delta):
    return (AHORA - timedelta(**delta)).isoformat()


def hub():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE tasks (ref TEXT PRIMARY KEY, title TEXT DEFAULT '', project TEXT "
                "DEFAULT '', source TEXT DEFAULT '', status TEXT, needs_user TEXT DEFAULT '', "
                "created_at TEXT, updated_at TEXT)")
    con.execute("CREATE TABLE task_sessions (session_id TEXT PRIMARY KEY, ref TEXT DEFAULT '', "
                "project TEXT DEFAULT '', cwd TEXT DEFAULT '', branch TEXT DEFAULT '', state "
                "TEXT, detail TEXT DEFAULT '', started_at TEXT, last_seen TEXT)")
    tasks = [("RC-1", "<script>x</script>", "alpha", "desarrollo", "", iso(hours=3)),
             ("RC-2", "", "gamma", "cerrado", "", iso(days=1)),
             ("RC-3", "", "gamma", "qa", "aprobar el merge", iso(minutes=5)),
             ("RC-4", "", "delta", "desarrollo", "", iso(days=4))]
    con.executemany("INSERT INTO tasks(ref, title, project, status, needs_user, updated_at) "
                    "VALUES (?,?,?,?,?,?)", tasks)
    sesiones = [("s1", "RC-1", "beta", "rc_1234", "esperando_te", "permiso Bash",
                 iso(minutes=2)),
                ("s2", "RC-4", "delta", "rc_4", "trabajando", "", iso(days=2)),
                ("s3", "", "nexus-hub", "main", "en_pausa", "", iso(minutes=30)),
                ("s4", "RC-1", "alpha", "rc_1", "cerrada", "", iso(minutes=1))]
    con.executemany("INSERT INTO task_sessions(session_id, ref, project, branch, state, detail, "
                    "last_seen) VALUES (?,?,?,?,?,?,?)", sesiones)
    return con


class TareasTestCase(unittest.TestCase):
    def setUp(self):
        self.data = tareas.collect(hub(), AHORA)

    def test_orden_por_estado_y_actividad_sin_cerradas(self):
        self.assertEqual([t["ref"] for t in self.data["tareas"]], ["RC-1", "RC-4", "RC-3"])
        self.assertEqual(self.data["por_estado"]["cerrado"], 1)

    def test_chips_de_estado_filtran_y_cerradas_van_aparte(self):
        self.assertEqual([t["ref"] for t in self.data["cerradas"]], ["RC-2"])
        self.assertEqual(self.data["cerradas"][0]["proyectos"], ["gamma"])
        out = tareas.render(self.data, AHORA)
        for k, _ in tareas.ESTADOS:
            self.assertIn(f"<button type='button' class='chip t-{k}' data-estado='{k}' "
                          f"aria-pressed='false'>", out)
        self.assertIn("data-status='cerrado'><td><strong class='ref'>RC-2</strong>", out)
        self.assertEqual(sum(1 for t in self.data["te_necesitan"] if t["ref"] == "RC-2"), 0)

    def test_bloqueado_por_dependencia_va_entre_negocio_y_qa(self):
        con = hub()
        con.executemany("INSERT INTO tasks(ref, project, status, updated_at) VALUES (?,?,?,?)",
                        [("RC-5", "alpha", "bloqueado_dependencia", iso(minutes=1)),
                         ("RC-6", "alpha", "pendiente_negocio", iso(minutes=1))])
        data = tareas.collect(con, AHORA)
        self.assertEqual([t["ref"] for t in data["tareas"]], ["RC-1", "RC-4", "RC-6", "RC-5", "RC-3"])
        out = tareas.render(data, AHORA)
        self.assertIn("data-estado='bloqueado_dependencia' aria-pressed='false'>"
                      "Bloqueado por dependencia 1</button>", out)
        self.assertIn("data-status='bloqueado_dependencia'><td><strong class='ref'>RC-5", out)

    def test_sesiones_abiertas_proyectos_y_sin_senal(self):
        rc1, rc4 = self.data["tareas"][0], self.data["tareas"][1]
        self.assertEqual([s["session_id"] for s in rc1["sesiones"]], ["s1"])
        self.assertEqual(rc1["proyectos"], ["alpha", "beta"])
        self.assertEqual(rc4["sesiones"][0]["vista"], "sin_senal")
        self.assertEqual([s["session_id"] for s in self.data["sin_tarea"]], ["s3"])

    def test_te_necesitan(self):
        que = {(n["ref"], n["que"]) for n in self.data["te_necesitan"]}
        self.assertEqual(que, {("RC-1", "permiso Bash"), ("RC-3", "aprobar el merge")})

    def test_render_escapa_y_muestra_estados(self):
        out = tareas.render(self.data, AHORA)
        self.assertNotIn("<script>x", out)
        self.assertIn("&lt;script&gt;x", out)
        for texto in ("te espera", "sin señal", "QA", "hace 2 min", "te necesita"):
            self.assertIn(texto, out)

    def test_hub_sin_tablas(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        vacio = tareas.collect(con, AHORA)
        self.assertEqual(vacio["tareas"], [])
        self.assertIn("Nada esperando por ti", tareas.render(vacio, AHORA))

    def test_marcas_de_calidad_avisos_y_horas(self):
        con = hub()
        con.execute("ALTER TABLE tasks ADD COLUMN checks TEXT DEFAULT '{}'")
        marcas = {"calidad": {"nota": "7,0", "etapa": "qa"}, "aviso_slack": "pendiente",
                  "horas": ["desarrollo", "qa"], "jira": {"status": "Awaiting UAT"}}
        con.execute("UPDATE tasks SET checks=? WHERE ref='RC-3'", (json.dumps(marcas),))
        out = tareas.render(tareas.collect(con, AHORA), AHORA)
        for texto in ("calidad 7,0 en QA", "aviso Slack pendiente", "horas: Desarrollo, QA",
                      "calidad sin revisar", "<span class='chip t-qa'>QA</span>"
                      "<span class='chip mk-jira'>Jira: Awaiting UAT</span>"):
            self.assertIn(texto, out)

    def test_partes_por_proyecto(self):
        con = hub()
        con.execute("CREATE TABLE task_parts (ref TEXT, project TEXT, status TEXT, checks TEXT "
                    "DEFAULT '{}', updated_at TEXT, PRIMARY KEY(ref, project))")
        con.execute("INSERT INTO task_parts(ref, project, status, checks) VALUES "
                    "('RC-3', 'omega', 'uat', ?)",
                    (json.dumps({"calidad": {"nota": "7,0", "etapa": "qa"}}),))
        data = tareas.collect(con, AHORA)
        rc3 = next(t for t in data["tareas"] if t["ref"] == "RC-3")
        self.assertEqual(rc3["proyectos"], ["gamma", "omega"])
        out = tareas.render(data, AHORA)
        self.assertIn("<strong>gamma</strong>", out)
        self.assertIn("<strong>omega</strong><span class='chip t-uat'>UAT</span>", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
