import sqlite3
import sys
from contextlib import closing
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nexus_listener as nl  # noqa: E402


class BackupTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "hub.db"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE tasks (ref TEXT)")
            conn.execute("INSERT INTO tasks VALUES ('RC-1')")
        patcher = mock.patch.object(nl, "DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_copia_una_vez_por_dia_y_rota(self):
        cfg = {"backup_keep_days": 3}
        dia = datetime(2026, 12, 1)
        primero = nl.backup_hub(cfg, dia)
        self.assertTrue(primero.endswith("hub-20261201.db"))
        self.assertEqual(nl.backup_hub(cfg, dia), "")
        with closing(sqlite3.connect(primero)) as conn:
            self.assertEqual(conn.execute("SELECT ref FROM tasks").fetchone(), ("RC-1",))
        for d in range(1, 6):
            nl.backup_hub(cfg, dia + timedelta(days=d))
        quedan = sorted(p.name for p in (self.db.parent / "backups").glob("hub-*"))
        self.assertEqual(quedan, ["hub-20261204.db", "hub-20261205.db", "hub-20261206.db"])

    def test_cero_dias_lo_apaga(self):
        self.assertEqual(nl.backup_hub({"backup_keep_days": 0}), "")
        self.assertFalse((self.db.parent / "backups").exists())


class JiraSyncTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "jira_watch.json"

    def test_sin_config_no_toca_jira(self):
        self.assertIsNone(nl.jira_sync(config=self.config))

    def test_un_error_de_jira_no_detiene_el_listener(self):
        self.config.write_text("{}", encoding="utf-8")
        sys.path.insert(0, str(Path(nl.__file__).resolve().parents[1] / "sensors"))
        import jira_watch
        with mock.patch.object(jira_watch, "load_config", return_value={}),                 mock.patch.object(jira_watch, "run_once", side_effect=OSError("sin red")):
            self.assertIsNone(nl.jira_sync(config=self.config))
        with mock.patch.object(jira_watch, "load_config", return_value={}),                 mock.patch.object(jira_watch, "run_once",
                                  return_value={"nuevas": [1], "cambios": []}):
            self.assertEqual(nl.jira_sync(config=self.config)["nuevas"], [1])


if __name__ == "__main__":
    unittest.main()
