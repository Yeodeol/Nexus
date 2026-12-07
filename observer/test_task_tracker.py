#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_observer as so  # noqa: E402
import task_tracker as tt  # noqa: E402


class FindRefTestCase(unittest.TestCase):
    def test_ramas_y_textos_reales(self):
        casos = {
            "rc_1234": "RC-1234",
            "rc_1234-dev": "RC-1234",
            "fix/rc-1100-ajuste-calculo": "RC-1100",
            "claude/rc-1235-review-36fb7a": "RC-1235",
            "revisa la HDA 2001 por favor": "HDA-2001",
            "feature/tablero-tareas": "",
            "src1234": "",
            "rc-12": "",
        }
        for texto, esperado in casos.items():
            self.assertEqual(tt.find_ref(tt.DEFAULT_PREFIXES, texto), esperado, texto)

    def test_respeta_el_orden_de_los_textos(self):
        self.assertEqual(tt.find_ref(("RC",), "claude/rc-1235-x", "gamma-rc-1150"),
                         "RC-1235")


class TrackerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "repos" / "alpha"
        (self.repo / ".claude" / "worktrees" / "gamma-rc-1150-x").mkdir(parents=True)
        self.conn = so.db(root / "hub.db")
        self.conn.execute("CREATE TABLE projects (name TEXT PRIMARY KEY, path TEXT, "
                          "description TEXT)")
        self.conn.execute("INSERT INTO projects VALUES ('alpha', ?, '')",
                          (str(self.repo),))
        tt.ensure_schema(self.conn)
        self.branch = "main"
        self._patch = mock.patch.object(so, "git_branch", lambda cwd: self.branch)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def hook(self, name, sid="s1", cwd=None, **extra):
        payload = {"hook_event_name": name, "session_id": sid,
                   "cwd": str(cwd or self.repo), **extra}
        return tt.process(payload, {}, self.conn)

    def sesion(self, sid="s1"):
        return self.conn.execute("SELECT * FROM task_sessions WHERE session_id=?",
                                 (sid,)).fetchone()

    def eventos(self, ref):
        return [r["kind"] for r in self.conn.execute(
            "SELECT kind FROM task_events WHERE ref=? ORDER BY id", (ref,))]

    def test_rama_crea_la_tarea_y_sigue_el_estado_de_la_sesion(self):
        self.branch = "rc_1234"
        self.hook("SessionStart")
        self.assertEqual((self.sesion()["ref"], self.sesion()["state"]), ("RC-1234", "abierta"))
        tarea = self.conn.execute("SELECT * FROM tasks WHERE ref='RC-1234'").fetchone()
        self.assertEqual((tarea["status"], tarea["project"], tarea["source"]),
                         ("en_desarrollo", "alpha", "sesion"))
        self.hook("UserPromptSubmit", prompt="Revisemos la exportacion de datos\nmas detalle")
        self.assertEqual(self.sesion()["state"], "trabajando")
        self.hook("Notification", message="Claude needs your permission to use Bash")
        self.assertEqual(self.sesion()["detail"], "Claude needs your permission to use Bash")
        self.hook("Notification", message="Claude is waiting for your input")
        self.hook("Stop")
        self.assertEqual((self.sesion()["state"], self.sesion()["detail"]), ("en_pausa", ""))
        self.hook("SessionEnd")
        self.assertEqual(self.sesion()["state"], "cerrada")
        self.assertEqual(self.eventos("RC-1234"), ["sesion", "esperando_te", "sesion_cerrada"])
        titulo = self.conn.execute("SELECT title FROM tasks WHERE ref='RC-1234'").fetchone()[0]
        self.assertEqual(titulo, "Revisemos la exportacion de datos")

    def test_el_aviso_de_inactividad_es_pausa_y_el_permiso_te_espera(self):
        self.hook("UserPromptSubmit", prompt="hola")
        self.hook("Notification", message="Claude is waiting for your input")
        self.assertEqual(self.sesion()["state"], "en_pausa")
        self.hook("Notification", notification_type="idle_prompt", message="otro texto")
        self.assertEqual(self.sesion()["state"], "en_pausa")
        self.hook("Notification", message="Claude needs your permission to use Bash")
        self.assertEqual(self.sesion()["state"], "esperando_te")

    def test_enlaza_tareas_sin_ticket_por_su_ref_local(self):
        self.branch = "claude/nx-007-ordenar-panel-a1b2"
        self.hook("SessionStart")
        self.assertEqual(self.sesion()["ref"], "NX-007")

    def test_la_rama_manda_sobre_la_carpeta_del_worktree(self):
        self.branch = "claude/rc-1235-review-36fb7a"
        self.hook("SessionStart", cwd=self.repo / ".claude" / "worktrees" / "gamma-rc-1150-x")
        self.assertEqual(self.sesion()["ref"], "RC-1235")
        self.assertEqual(self.sesion()["project"], "alpha")

    def test_solo_el_primer_prompt_enlaza_la_tarea(self):
        self.hook("SessionStart", sid="lider")
        self.hook("UserPromptSubmit", sid="lider", prompt="hola, revisemos el panel")
        self.hook("Stop", sid="lider")
        self.hook("UserPromptSubmit", sid="lider", prompt="con alpha mira RC-1234")
        self.assertEqual(self.sesion("lider")["ref"], "")
        self.hook("UserPromptSubmit", sid="otra", prompt="RC-1300 <private>x</private>")
        self.assertEqual(self.sesion("otra")["ref"], "RC-1300")

    def test_no_pisa_estado_ni_titulo_de_una_tarea_existente(self):
        self.conn.execute("INSERT INTO tasks(ref, title, status) "
                          "VALUES ('RC-1234', 'Exportacion', 'en_uat')")
        self.branch = "rc_1234"
        self.hook("UserPromptSubmit", prompt="otra cosa")
        tarea = self.conn.execute("SELECT title, status FROM tasks").fetchone()
        self.assertEqual(tuple(tarea), ("Exportacion", "en_uat"))

    def test_ignora_carpetas_fuera_del_hub_y_eventos_desconocidos(self):
        self.assertTrue(self.hook("SessionStart", cwd="C:/otra/cosa").startswith("skip"))
        self.assertTrue(self.hook("PreToolUse").startswith("skip"))
        self.assertIsNone(self.sesion())


class HookStdinTestCase(unittest.TestCase):
    def test_lee_el_payload_en_utf8_como_lo_manda_claude_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / ".claude-projects-hub"
            hub.mkdir()
            repo = Path(tmp) / "repo"
            conn = sqlite3.connect(hub / "hub.db")
            conn.execute("CREATE TABLE projects (name TEXT PRIMARY KEY, path TEXT, "
                         "description TEXT)")
            conn.execute("INSERT INTO projects VALUES ('demo', ?, '')", (str(repo),))
            conn.commit()
            conn.close()
            payload = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                                  "cwd": str(repo), "prompt": "RC-1235 revisión del diseño"},
                                 ensure_ascii=False).encode("utf-8")
            env = {**os.environ, "USERPROFILE": tmp, "HOME": tmp, "PYTHONIOENCODING": ""}
            env.pop("NEXUS_LISTENER", None)
            proc = subprocess.run([sys.executable, str(Path(tt.__file__))], input=payload,
                                  env=env, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            conn = sqlite3.connect(hub / "hub.db")
            titulo = conn.execute("SELECT title FROM tasks WHERE ref='RC-1235'").fetchone()
            conn.close()
            self.assertEqual(titulo, ("RC-1235 revisión del diseño",))


if __name__ == "__main__":
    unittest.main(verbosity=2)
