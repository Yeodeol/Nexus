import unittest

import slack_watch
from slack_watch import check, inbound, msg_out


class TestMsgOut(unittest.TestCase):
    def test_sin_adjuntos_no_agrega_la_clave(self):
        out = msg_out({"user": "U1", "text": "hola", "ts": "100.1"})
        self.assertEqual(out, {"user": "U1", "text": "hola", "ts": "100.1"})

    def test_mensaje_solo_imagen_conserva_el_id(self):
        out = msg_out({
            "user": "U1", "text": "", "ts": "100.2",
            "files": [{"id": "F123", "name": "image.png", "mimetype": "image/png"},
                      {"name": "sin_id.png"}],
        })
        self.assertEqual(out["text"], "")
        self.assertEqual(out["files"], [{"id": "F123", "name": "image.png",
                                         "mimetype": "image/png"}])


class TestInbound(unittest.TestCase):
    def test_filtra_propios_subtipos_y_viejos(self):
        msgs = [
            {"user": "YO", "ts": "200"},
            {"user": "U1", "ts": "150"},
            {"user": "U1", "ts": "250", "subtype": "channel_join"},
            {"user": "U1", "ts": "300"},
            {"user": "U1", "ts": "260"},
        ]
        self.assertEqual([m["ts"] for m in inbound(msgs, "200", "YO")], ["260", "300"])


class TestHilos(unittest.TestCase):
    def setUp(self):
        self.llamadas = []
        self.historial = [{"user": "U1", "ts": "100", "latest_reply": "260"}]
        self.hilo = [{"user": "U1", "ts": "100", "thread_ts": "100"},
                     {"user": "YO", "ts": "220", "thread_ts": "100"},
                     {"user": "U1", "ts": "260", "thread_ts": "100"}]

        def call(metodo, params):
            self.llamadas.append(metodo)
            return {"messages": self.historial if metodo == "conversations.history" else self.hilo}
        self.original = slack_watch.call
        slack_watch.call = call
        self.cfg = {"self_user_id": "YO", "watch": [{"name": "Manuela", "dm_channel": "D1"}]}

    def tearDown(self):
        slack_watch.call = self.original

    def test_respuesta_nueva_en_hilo_viejo_despierta_con_thread_ts(self):
        state = {"D1": "200"}
        hits = check(self.cfg, state)
        self.assertEqual(hits[0]["messages"], [{"user": "U1", "text": "", "ts": "260", "thread_ts": "100"}])
        self.assertEqual(state["D1"], "260")

    def test_hilo_sin_respuestas_nuevas_no_se_lee(self):
        state = {"D1": "260"}
        self.assertEqual(check(self.cfg, state), [])
        self.assertNotIn("conversations.replies", self.llamadas)

    def test_respuesta_propia_no_despierta(self):
        self.hilo = self.hilo[:2]
        self.historial[0]["latest_reply"] = "220"
        self.assertEqual(check(self.cfg, {"D1": "200"}), [])


if __name__ == "__main__":
    unittest.main()
