#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests de las tools de busqueda progresiva y timeline (fase 3 de memoria pasiva).

Correr (requiere el paquete `mcp`, usar el venv del MCP desplegado o uno propio):
  C:/Users/Administrador/mcp-servers/nexus-hub/.venv/Scripts/python.exe -m unittest nexus-hub.test_nexus_tools
  (o desde nexus-hub/:  <python-con-mcp> -m unittest test_nexus_tools -v)

Usa una hub.db temporal (parcheando DB_PATH): no toca la base real.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402


def seed(conn):
    """Tablas de projects-hub (en la vida real las crea ese MCP) + datos de prueba."""
    conn.execute("CREATE TABLE IF NOT EXISTS projects (name TEXT PRIMARY KEY, path TEXT, "
                 "description TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS state (project TEXT NOT NULL, key TEXT NOT NULL, "
                 "value TEXT NOT NULL, updated_at TEXT, PRIMARY KEY (project, key))")
    conn.execute("CREATE TABLE IF NOT EXISTS handoffs (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "from_project TEXT, to_project TEXT, stage TEXT, payload TEXT, "
                 "status TEXT DEFAULT 'pending', created_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS interactions (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "from_project TEXT, to_project TEXT, intent TEXT, capability TEXT, "
                 "outcome TEXT, feature TEXT, created_at TEXT)")

    conn.execute("INSERT INTO projects VALUES ('alpha', 'C:/repos/alpha', "
                 "'API de scoring crediticio')")
    conn.execute("INSERT INTO projects VALUES ('beta', 'C:/repos/beta', 'ETL de respaldos')")
    conn.execute("INSERT INTO state VALUES ('alpha', 'rama', '[PEND] validar scoring en stage', "
                 "'2026-07-01T10:00:00')")
    conn.execute("INSERT INTO handoffs (from_project, to_project, stage, payload, status, "
                 "created_at) VALUES ('alpha', 'beta', 'contrato', "
                 "'endpoint scoring listo para consumir', 'pending', '2026-07-02T10:00:00')")
    conn.execute("INSERT INTO interactions (from_project, to_project, intent, outcome, "
                 "created_at) VALUES ('beta', 'alpha', 'get_project_context', 'consulted', "
                 "'2026-07-03T10:00:00')")
    conn.execute("INSERT INTO knowledge (project, topic, content, updated_at) VALUES "
                 "('alpha', 'endpoints', 'POST /scoring recibe rut y devuelve score entre "
                 "0 y 1000. Implementado en api/scoring.py', '2026-07-01T09:00:00')")
    conn.execute("INSERT INTO checkpoints (project, summary, created_at) VALUES "
                 "('alpha', 'borrador: migrar scoring a lambda', '2026-07-04T10:00:00')")
    conn.execute("INSERT INTO messages (from_project, to_project, text, status, kind, "
                 "created_at) VALUES ('beta', 'alpha', 'que devuelve el scoring?', 'read', "
                 "'question', '2026-07-05T10:00:00')")
    conn.execute("INSERT INTO observations (project, session_id, branch, first_prompt, "
                 "files_touched, stats, summary, status, created_at) VALUES "
                 "('alpha', 'sess-1', 'feature/scoring-v2', 'mejora el scoring', "
                 "'[\"api/scoring.py\"]', '{\"user_msgs\": 3}', "
                 "'Se ajusto el modelo de scoring y quedo pendiente el deploy.', "
                 "'summarized', '2026-07-05T12:00:00')")
    conn.commit()


class NexusToolsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.object(server, "DB_PATH",
                                        Path(self.tmp.name) / "hub.db")
        self._patch.start()
        with server.db() as conn:  # crea las tablas de nexus-hub
            seed(conn)

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    # -- nexus_search: indice compacto con refs ------------------------------
    def test_search_devuelve_indice_con_refs(self):
        out = json.loads(server.nexus_search("scoring"))
        refs = {h["ref"] for h in out["hits"]}
        self.assertIn("knowledge#1", refs)
        self.assertIn("observation#1", refs)
        self.assertIn("handoff#1", refs)
        self.assertIn("project#alpha", refs)
        self.assertIn("uso", out)  # instruye la capa 2 (nexus_get)
        for h in out["hits"]:      # snippets cortos: es un INDICE, no el contenido
            self.assertLess(len(h["snippet"]), 130, h)

    def test_search_filtro_project(self):
        out = json.loads(server.nexus_search("scoring", project="beta"))
        # el handoff alpha->beta matchea por destino; lo de solo-alpha queda fuera
        refs = {h["ref"] for h in out["hits"]}
        self.assertIn("handoff#1", refs)
        self.assertNotIn("knowledge#1", refs)

    def test_search_filtro_since(self):
        out = json.loads(server.nexus_search("scoring", since="2026-07-05T00:00:00"))
        refs = {h["ref"] for h in out["hits"]}
        self.assertIn("observation#1", refs)     # 05/07
        self.assertNotIn("knowledge#1", refs)    # 01/07
        self.assertNotIn("project#alpha", refs)  # sin fecha: fuera cuando hay since

    def test_search_sin_resultados(self):
        self.assertIn("Sin resultados", server.nexus_search("inexistente-xyz"))

    # -- nexus_get: capa 2 ------------------------------------------------------
    def test_get_trae_contenido_completo_de_varios_refs(self):
        out = json.loads(server.nexus_get("knowledge#1, state#alpha/rama project#alpha"))
        by_ref = {o["ref"]: o for o in out}
        self.assertIn("POST /scoring", by_ref["knowledge#1"]["data"]["content"])
        self.assertIn("[PEND]", by_ref["state#alpha/rama"]["data"]["value"])
        self.assertEqual(by_ref["project#alpha"]["data"]["path"], "C:/repos/alpha")

    def test_get_observation_expande_json(self):
        out = json.loads(server.nexus_get("observation#1"))
        data = out[0]["data"]
        self.assertEqual(data["files_touched"], ["api/scoring.py"])
        self.assertEqual(data["stats"], {"user_msgs": 3})

    def test_get_refs_invalidos_reportan_error(self):
        out = json.loads(server.nexus_get("knowledge#999, rara#1, sinid"))
        self.assertTrue(all("error" in o for o in out))

    def test_get_vacio(self):
        self.assertIn("refs vacio", server.nexus_get("  "))

    # -- nexus_timeline -----------------------------------------------------------
    def test_timeline_ordena_desc_y_trae_refs(self):
        out = json.loads(server.nexus_timeline(days=3650))
        fechas = [e["fecha"] for e in out["eventos"]]
        self.assertEqual(fechas, sorted(fechas, reverse=True))
        tipos = {e["tipo"] for e in out["eventos"]}
        self.assertIn("sesion", tipos)
        self.assertIn("checkpoint", tipos)
        self.assertIn("interaccion", tipos)
        ses = next(e for e in out["eventos"] if e["tipo"] == "sesion")
        self.assertEqual(ses["ref"], "observation#1")
        self.assertIn("feature/scoring-v2", ses["detalle"])

    def test_timeline_filtra_por_proyecto(self):
        out = json.loads(server.nexus_timeline(project="beta", days=3650))
        for e in out["eventos"]:
            self.assertIn("beta", e["project"])

    def test_timeline_respeta_days(self):
        self.assertIn("Sin eventos", server.nexus_timeline(days=1))


class TasksTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.object(server, "DB_PATH", Path(self.tmp.name) / "hub.db")
        self._patch.start()
        with server.db() as conn:
            seed(conn)

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def sesion(self, sid, ref, project, state, detail=""):
        with server.db() as conn:
            conn.execute("INSERT INTO task_sessions(session_id, ref, project, branch, state, "
                         "detail, started_at, last_seen) VALUES (?,?,?,?,?,?,?,?)",
                         (sid, ref, project, "rc_1234", state, detail, server.now(),
                          server.now()))

    def test_nuevo_asigna_el_siguiente_ref_local(self):
        self.assertIn("NX-001 creada", server.task_upsert("nuevo", title="ordenar panel"))
        self.assertIn("NX-002 creada", server.task_upsert("Nuevo", title="otra"))
        self.assertIn("NX-002 actualizada", server.task_upsert("nx_002", status="desarrollo"))

    def test_repetidas_agrupa_pedidos_parecidos(self):
        with server.db() as conn:
            for i, texto in enumerate([
                    "buen dia, puedes monitorear esta carga de nomina de la empresa",
                    "puedes monitorear la carga de nomina de otra empresa",
                    "monitorear carga nomina empresa nueva por favor",
                    "revisemos el diseño del panel de tareas",
                    "Sí, envíalo"]):
                conn.execute("INSERT INTO observations(project, session_id, first_prompt, "
                             "created_at) VALUES ('alpha', ?, ?, ?)", (f"s{i}", texto, server.now()))
        grupos = json.loads(server.task_repeated())
        self.assertEqual(len(grupos), 1)
        self.assertEqual(grupos[0]["veces"], 3)
        self.assertEqual(grupos[0]["palabras"], ["carga", "empresa", "monitorear", "nomina"])

    def test_upsert_normaliza_ref_y_crea_en_entrada(self):
        self.assertIn("creada", server.task_upsert("rc_1234", title="exportacion"))
        tarea = json.loads(server.task_trace("RC-1234"))["tarea"]
        self.assertEqual((tarea["ref"], tarea["status"]), ("RC-1234", "entrada"))

    def test_upsert_rechaza_estado_y_proyecto_invalidos(self):
        self.assertIn("status invalido", server.task_upsert("RC-1", status="enUAT"))
        self.assertIn("no existe", server.task_upsert("RC-1", project="gamma"))

    def test_traza_registra_estado_pedido_y_resolucion(self):
        server.task_upsert("RC-1234", status="desarrollo", project="alpha")
        server.task_upsert("RC-1234", needs_user="credencial del ambiente dev")
        server.task_upsert("RC-1234", status="qa", needs_user="", note="dev terminado")
        traza = json.loads(server.task_trace("RC-1234"))["traza"]
        self.assertEqual([e["kind"] for e in traza],
                         ["creada", "te_necesita", "estado", "resuelto", "nota"])
        self.assertEqual(traza[2]["text"], "desarrollo -> qa")

    def test_upsert_sin_cambios_no_ensucia_la_traza(self):
        server.task_upsert("RC-1234", status="desarrollo")
        self.assertIn("sin cambios", server.task_upsert("RC-1234", status="desarrollo"))
        self.assertEqual(len(json.loads(server.task_trace("RC-1234"))["traza"]), 1)

    def test_list_cuenta_por_estado_y_junta_lo_que_espera_al_usuario(self):
        server.task_upsert("RC-1", status="desarrollo", project="alpha")
        server.task_upsert("RC-2", status="desarrollo", project="beta",
                           needs_user="aprobar alcance")
        server.task_upsert("RC-3", status="cerrado", project="alpha")
        self.sesion("s1", "RC-1", "alpha", "esperando_te", "permiso para Bash")
        self.sesion("s2", "", "beta", "esperando_te")
        self.sesion("s3", "RC-1", "alpha", "cerrada")
        out = json.loads(server.task_list())
        self.assertEqual(out["por_estado"]["desarrollo"], 2)
        self.assertEqual(out["por_estado"]["cerrado"], 1)
        self.assertEqual({t["ref"] for t in out["tareas"]}, {"RC-1", "RC-2"})
        rc1 = next(t for t in out["tareas"] if t["ref"] == "RC-1")
        self.assertEqual([s["session_id"] for s in rc1["sesiones"]], ["s1"])
        que = {(n["ref"], n["que"]) for n in out["te_necesitan"]}
        self.assertEqual(que, {("RC-1", "permiso para Bash"), ("RC-2", "aprobar alcance"),
                               ("", "sesion esperando respuesta")})

    def test_list_con_pedido_sin_proyecto_ni_sesion(self):
        server.task_upsert("slack-manuela", needs_user="responder a Manuela")
        out = json.loads(server.task_list())
        self.assertEqual(out["te_necesitan"], [{"ref": "slack-manuela", "project": "",
                                                "que": "responder a Manuela"}])

    def test_list_filtra_por_proyecto_de_la_sesion(self):
        server.task_upsert("RC-1", status="desarrollo", project="alpha")
        self.sesion("s1", "RC-1", "beta", "trabajando")
        refs = {t["ref"] for t in json.loads(server.task_list(project="beta"))["tareas"]}
        self.assertEqual(refs, {"RC-1"})

    def test_trace_de_tarea_inexistente(self):
        self.assertIn("no existe", server.task_trace("RC-999"))

    def test_uat_y_prod_exigen_calidad_7_o_no_aplica(self):
        server.task_upsert("RC-1", status="qa")
        self.assertIn("no pasa a uat", server.task_upsert("RC-1", status="uat"))
        self.assertIn("no pasa a uat", server.task_upsert("RC-1", status="uat", calidad="6,9"))
        self.assertIn("actualizada", server.task_upsert("RC-1", status="uat", calidad="7"))
        tarea = json.loads(server.task_trace("RC-1"))["tarea"]
        self.assertEqual((tarea["status"], tarea["checks"]["calidad"]),
                         ("uat", {"nota": "7,0", "etapa": "qa"}))
        server.task_upsert("RC-2", status="documentar", calidad="no aplica")
        self.assertIn("actualizada", server.task_upsert("RC-2", status="listo_prod"))
        self.assertIn("calidad invalida", server.task_upsert("RC-3", calidad="8"))

    def test_marcas_de_aviso_y_horas_quedan_en_la_traza(self):
        server.task_upsert("RC-1", status="desarrollo", aviso_slack="pendiente")
        server.task_upsert("RC-1", horas="desarrollo")
        self.assertIn("sin cambios", server.task_upsert("RC-1", horas="desarrollo"))
        server.task_upsert("RC-1", aviso_slack="enviado", aviso_correo="")
        self.assertIn("invalido", server.task_upsert("RC-1", aviso_correo="si"))
        datos = json.loads(server.task_trace("RC-1"))
        self.assertEqual(datos["tarea"]["checks"],
                         {"aviso_slack": "enviado", "horas": ["desarrollo"]})
        self.assertEqual([e["text"] for e in datos["traza"] if e["kind"] == "check"],
                         ["aviso_slack: pendiente", "horas anotadas: desarrollo",
                          "aviso_slack: enviado"])

    def test_parte_lleva_su_etapa_y_su_calidad(self):
        self.assertIn("no existe", server.task_upsert("RC-1", parte="beta"))
        server.task_upsert("RC-1", project="alpha", status="desarrollo")
        self.assertIn("proyecto principal", server.task_upsert("RC-1", parte="alpha"))
        self.assertIn("no existe en el hub", server.task_upsert("RC-1", parte="gamma"))
        self.assertIn("parte beta creada", server.task_upsert("RC-1", parte="beta",
                                                              status="desarrollo"))
        self.assertIn("no pasa a uat", server.task_upsert("RC-1", parte="beta", status="uat"))
        server.task_upsert("RC-1", parte="beta", status="uat", calidad="7,0", horas="qa")
        datos = json.loads(server.task_trace("RC-1"))
        self.assertEqual(datos["tarea"]["status"], "desarrollo")
        self.assertEqual(datos["tarea"]["checks"], {})
        beta = datos["partes"][0]
        self.assertEqual((beta["project"], beta["status"], beta["checks"]["calidad"]["nota"],
                          beta["checks"]["horas"]), ("beta", "uat", "7,0", ["qa"]))
        self.assertIn(("estado", "beta: desarrollo -> uat"),
                      [(e["kind"], e["text"]) for e in datos["traza"]])

    def test_la_tarea_no_pasa_a_uat_prod_ni_cierre_con_una_parte_atrasada(self):
        server.task_upsert("RC-1", project="alpha", status="qa", calidad="7,0")
        server.task_upsert("RC-1", parte="beta", status="qa")
        self.assertIn("beta esta en qa", server.task_upsert("RC-1", status="uat"))
        server.task_upsert("RC-1", parte="beta", status="uat", calidad="7,0")
        self.assertIn("actualizada", server.task_upsert("RC-1", status="uat"))
        self.assertIn("beta esta en uat", server.task_upsert("RC-1", status="cerrado"))
        refs = {t["ref"]: t for t in json.loads(server.task_list(project="beta"))["tareas"]}
        self.assertEqual([p["status"] for p in refs["RC-1"]["partes"]], ["uat"])

    def test_bloqueado_por_dependencia_es_una_espera_y_frena_a_la_tarea(self):
        server.task_upsert("RC-1", project="alpha", status="desarrollo")
        self.assertIn("actualizada", server.task_upsert(
            "RC-1", status="bloqueado_dependencia", note="esperando el OK de legal"))
        traza = json.loads(server.task_trace("RC-1"))["traza"]
        self.assertIn(("estado", "desarrollo -> bloqueado_dependencia"),
                      [(e["kind"], e["text"]) for e in traza])
        self.assertEqual(json.loads(server.task_list())["por_estado"]["bloqueado_dependencia"], 1)
        server.task_upsert("RC-1", status="qa", calidad="7,0")
        server.task_upsert("RC-1", parte="beta", status="bloqueado_dependencia")
        self.assertIn("beta esta en bloqueado_dependencia",
                      server.task_upsert("RC-1", status="uat"))

    def test_migra_los_estados_viejos(self):
        with server.db() as conn:
            conn.execute("INSERT INTO tasks(ref, status) VALUES ('RC-1', 'listo_dev'), "
                         "('RC-2', 'en_uat')")
        por_estado = json.loads(server.task_list())["por_estado"]
        self.assertEqual((por_estado["qa"], por_estado["uat"]), (1, 1))
        server.task_upsert("RC-3", status="en_desarrollo")
        self.assertEqual(json.loads(server.task_trace("RC-3"))["tarea"]["status"], "desarrollo")


class RepoHeadStdioTestCase(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt" and shutil.which("node"), "requiere Windows y node")
    def test_repo_head_no_se_bloquea_con_lector_de_stdin_pendiente(self):
        repo = Path(__file__).resolve().parents[1]
        esperado = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True).stdout.strip()
        hijo = ("import sys, os, threading, time; sys.path.insert(0, sys.argv[1]); "
                "import server; "
                "threading.Thread(target=sys.stdin.buffer.read, args=(1,), daemon=True).start(); "
                "time.sleep(0.5); t = time.time(); h = server._repo_head(sys.argv[2]); "
                "print(h, round(time.time() - t, 1), flush=True); os._exit(0)")
        lanzador = ("const c = require('child_process').spawn(process.argv[1], "
                    "process.argv.slice(2), {stdio: ['pipe', 'pipe', 'inherit']}); "
                    "let o = ''; c.stdout.on('data', d => o += d); "
                    "const k = setTimeout(() => { c.kill(); console.log('TIMEOUT'); "
                    "process.exit(); }, 8000); "
                    "c.on('exit', () => { clearTimeout(k); console.log(o.trim()); "
                    "process.exit(); });")
        out = subprocess.run(["node", "-e", lanzador, sys.executable, "-c", hijo,
                              str(Path(server.__file__).resolve().parent), str(repo)],
                             capture_output=True, text=True, timeout=30).stdout.split()
        self.assertEqual(out[:1], [esperado])
        self.assertLess(float(out[1]), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
