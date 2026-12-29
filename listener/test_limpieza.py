import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import limpieza as lz  # noqa: E402

AHORA = datetime.now()
VIEJA = AHORA - timedelta(days=20)
ANONIMO = "a1" * 32
CFG = {"limpieza_volumenes_anonimos": False, "limpieza_vhdx_max_gb": 40,
       "limpieza_c_min_libre_gb": 50}
BASES = {"faas_ci_4176": VIEJA, "x_ci_test": VIEJA, "agrotop_ci_test": AHORA - timedelta(hours=1),
         "vacia_ci_test": None, "warren_test": VIEJA, "mysql": VIEJA, "sys": None,
         "faas_local": VIEJA, "faas_rc4176": VIEJA, "wcom_qa_bk": VIEJA, "mal`x_ci_test": VIEJA}


class ReplicasTestCase(unittest.TestCase):
    def test_solo_replicas_del_ci_viejas(self):
        self.assertEqual(lz.replicas_a_borrar(BASES, AHORA), ["faas_ci_4176", "x_ci_test"])

    def test_borrar_a_mano_nunca_toca_las_protegidas(self):
        extra = ["wcom_qa_bk", "warren_test", "mysql", "mal`x_ci_test", "no_existe"]
        self.assertEqual(lz.replicas_a_borrar(BASES, AHORA, extra),
                         ["faas_ci_4176", "wcom_qa_bk", "x_ci_test"])

    def test_volumenes_con_nombre_nunca(self):
        self.assertEqual(lz.volumenes_anonimos([ANONIMO, "datos_mysql", "abc123"]), [ANONIMO])

    def test_espacio_liberado_de_docker(self):
        salida = "Deleted Images:\nx\n\nTotal reclaimed space: 1.5GB\nTotal:\t500kB"
        self.assertEqual(lz.liberado_en(salida), 1_500_500_000)


class LimpiarMysqlTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.datadir = Path(tmp.name)
        (self.datadir / "faas_ci_4176").mkdir()
        (self.datadir / "faas_ci_4176" / "t.ibd").write_bytes(b"0" * 2048)
        self.sql = []

    def fake_mysql(self, sql):
        self.sql.append(sql)
        if sql == lz.SQL_BASES:
            filas = [f"{n}\t{c or ''}" for n, c in BASES.items()]
            return 0, "\n".join(filas), ""
        if sql == "SELECT @@datadir":
            return 0, str(self.datadir), ""
        if sql == "SHOW BINARY LOGS":
            purgado = any(s.startswith("PURGE") for s in self.sql)
            return 0, "b.2\t500\tNo" if purgado else "b.1\t3000\tNo\nb.2\t500\tNo", ""
        return 0, "", ""

    def test_borra_solo_lo_que_corresponde(self):
        with mock.patch.object(lz, "mysql_arriba", return_value=True), \
                mock.patch.object(lz, "mysql", side_effect=self.fake_mysql):
            estado, texto = lz.limpiar_mysql({"limpieza_borrar": ["wcom_qa_bk", "warren_test"]})
        drops = [s for s in self.sql if s.startswith("DROP")]
        self.assertEqual(drops, ["DROP DATABASE `faas_ci_4176`", "DROP DATABASE `wcom_qa_bk`",
                                 "DROP DATABASE `x_ci_test`"])
        self.assertEqual(estado, "done")
        self.assertIn("faas_ci_4176 (2,0 KB)", texto)
        self.assertFalse(any(s.startswith("PURGE") for s in self.sql))

    def test_purga_binlogs_viejos_por_sql(self):
        with mock.patch.object(lz, "mysql_arriba", return_value=True),                 mock.patch.object(lz, "mysql", side_effect=self.fake_mysql):
            texto = lz.limpiar_mysql({"limpieza_binlogs_dias": 7})[1]
        self.assertIn("PURGE BINARY LOGS BEFORE NOW() - INTERVAL 7 DAY", self.sql)
        self.assertIn("purgó binlogs de más de 7 días; liberó 2,9 KB", texto)

    def test_apagado_no_consulta(self):
        with mock.patch.object(lz, "mysql_arriba", return_value=False), \
                mock.patch.object(lz, "mysql", side_effect=self.fake_mysql):
            self.assertEqual(lz.limpiar_mysql({})[0], "apagado")
        self.assertEqual(self.sql, [])


class LimpiarDockerTestCase(unittest.TestCase):
    def fake_correr(self, cmd, timeout=300):
        self.cmds.append(cmd[1:])
        salidas = {"ps": "id1 web\nid2 api", "container": "Deleted Containers:\nid1\n\n"
                   "Total reclaimed space: 1MB", "builder": "Total:\t0B",
                   "volume": f"{ANONIMO}\ndatos_mysql"}
        return 0, salidas.get(cmd[1], ""), ""

    def correr_docker(self, cfg):
        self.cmds = []
        with mock.patch.object(lz, "correr", side_effect=self.fake_correr):
            return lz.limpiar_docker(cfg)

    def test_no_borra_volumenes_sin_permiso(self):
        estado, texto = self.correr_docker(CFG)
        self.assertNotIn("rm", [c[1] for c in self.cmds if c[0] == "volume"])
        self.assertIn("borró 1 contenedor(es) detenido(s) (web)", texto)
        self.assertIn("1 volumen(es) anónimo(s) sin uso que no se borran", texto)

    def test_con_permiso_borra_solo_los_anonimos(self):
        self.correr_docker({**CFG, "limpieza_volumenes_anonimos": True})
        self.assertIn(["volume", "rm", ANONIMO], self.cmds)


class DiariaTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(lz, "LOG_PATH", Path(tmp.name) / "limpieza.log")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE auto_runs (item_type TEXT, item_id INTEGER, project TEXT, "
                          "status TEXT, attempts INTEGER, result TEXT, created_at TEXT, "
                          "finished_at TEXT, UNIQUE(item_type, item_id))")

    def test_una_vez_al_dia_y_reintenta_si_estaba_apagado(self):
        docker = iter([("apagado", "Docker: apagado."), ("apagado", "Docker: apagado."),
                       ("done", "Docker: nada que limpiar."), ("apagado", "Docker: apagado.")])
        componentes = (("docker", lambda cfg: next(docker)),
                       ("disco", lambda cfg: ("done", "Disco: ok.")))
        with mock.patch.object(lz, "COMPONENTES", componentes):
            pasadas = [lz.diaria(self.conn, {}, AHORA) for _ in range(4)]
            manana = lz.diaria(self.conn, {}, AHORA + timedelta(days=1))
        self.assertEqual(pasadas, [["Docker: apagado.", "Disco: ok."], [],
                                   ["Docker: nada que limpiar."], []])
        self.assertEqual(manana, ["Docker: apagado.", "Disco: ok."])
        self.assertEqual(lz.LOG_PATH.read_text(encoding="utf-8").count("\n"), 5)
        with closing(self.conn.execute("SELECT status, attempts FROM auto_runs "
                                       "WHERE item_type='limpieza-docker' AND item_id=?",
                                       (int(f"{AHORA:%Y%m%d}"),))) as cur:
            self.assertEqual(cur.fetchall(), [("done", 2)])


if __name__ == "__main__":
    unittest.main()
