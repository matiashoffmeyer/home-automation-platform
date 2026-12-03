"""server.py end to end on 127.0.0.1 (both handlers, a temporary DATA_DIR).

cd addons/folketing && python3 -m unittest test_server.py
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="folketing_test_")
os.environ.update(
    DATA_DIR=TMP,
    WWW_DIR=os.path.join(os.path.dirname(os.path.abspath(__file__)), "www"),
    INTERN_NOEGLE="k" * 32,
    HA_URL="http://127.0.0.1:9",  # the webhook poke goes nowhere
)
import server  # noqa: E402

TOKEN = "T" * 32
DOC = {
    "alle": [
        {"id": "11", "n": "L 1", "k": "Et", "st": False, "u": "https://www.ft.dk/x"},
        {"id": "12", "n": "B 2", "k": "To", "st": True, "u": "", "s": "FOR", "v": True,
         "f": ["S"], "i": ["V"]},
    ],
    "push": [{"id": "11", "nummer": "L 1", "type": "Lovforslag", "kort": "Et", "url": ""}],
    "besvaret": 1,
}  # fmt: skip


def start(cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def call(url, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json",
                                                          **(headers or {})})  # fmt: skip
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, json.loads(raw) if "json" in r.headers.get("Content-Type", "") else raw
    except urllib.error.HTTPError as e:
        return e.code, None


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.load()
        cls.pub_srv, cls.pub = start(server.Public)
        cls.int_srv, cls.int = start(server.Intern)
        cls.key = {"X-Noegle": "k" * 32}
        code, _ = call(cls.int + "/int/sync", {"personer": {"gaest": {
            "token": TOKEN, "doc": DOC, "tekster": {"11": "Resumé et"}}}}, cls.key)  # fmt: skip
        assert code == 200

    @classmethod
    def tearDownClass(cls):
        cls.pub_srv.shutdown()
        cls.int_srv.shutdown()

    def test_intern_needs_key(self):
        self.assertEqual(call(self.int + "/int/status")[0], 403)
        self.assertEqual(call(self.int + "/int/status", headers={"X-Noegle": "nope"})[0], 403)

    def test_unknown_token_is_404(self):
        self.assertEqual(call(self.pub + "/t/" + "U" * 32 + "/api/doc")[0], 404)
        self.assertEqual(call(self.pub + "/t/short/")[0], 404)
        self.assertEqual(call(self.pub + "/")[0], 404)
        self.assertEqual(call(self.pub + "/int/status", headers=self.key)[0], 404)

    def test_static_and_headers(self):
        req = urllib.request.Request(f"{self.pub}/t/{TOKEN}/sw.js")
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.headers["Service-Worker-Allowed"], f"/t/{TOKEN}/")
            self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        code, m = call(f"{self.pub}/t/{TOKEN}/manifest.webmanifest")
        self.assertEqual(code, 200)
        code, png = call(f"{self.pub}/t/{TOKEN}/ikon-192.png")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(call(self.pub + "/health")[1], {"ok": True})

    def test_answer_overlays_and_reaches_status(self):
        code, d = call(f"{self.pub}/t/{TOKEN}/api/svar", {"sag": "11", "svar": "imod"})
        self.assertEqual(code, 200)
        r = next(x for x in d["alle"] if x["id"] == "11")
        self.assertEqual((r["s"], r.get("ny")), ("IMOD", True))
        self.assertEqual(d["push"], [])  # answered → its notification goes
        # Changing an answer HA already knows drops the parties' votes until HA syncs.
        code, d = call(f"{self.pub}/t/{TOKEN}/api/svar", {"sag": "12", "svar": "IMOD"})
        r = next(x for x in d["alle"] if x["id"] == "12")
        self.assertNotIn("f", r)
        _, st = call(self.int + "/int/status", headers=self.key)
        self.assertEqual(st["personer"]["gaest"]["svar"]["11"]["svar"], "IMOD")
        # A proposal that is not on his page is refused.
        self.assertEqual(
            call(f"{self.pub}/t/{TOKEN}/api/svar", {"sag": "99", "svar": "FOR"})[0], 400
        )
        self.assertEqual(
            call(f"{self.pub}/t/{TOKEN}/api/svar", {"sag": "11", "svar": "JA"})[0], 400
        )

    def test_text_and_vapid(self):
        self.assertEqual(call(f"{self.pub}/t/{TOKEN}/api/tekst?id=11")[1]["tekst"], "Resumé et")
        self.assertEqual(call(f"{self.pub}/t/{TOKEN}/api/tekst?id=12")[0], 404)
        key = call(f"{self.pub}/t/{TOKEN}/api/vapid")[1]["key"]
        self.assertEqual(
            len(server.webpush.b64u(server.webpush.public_bytes(server.vapid_d))), len(key)
        )

    def test_subscribe_only_push_services(self):
        bad = {"sub": {"endpoint": "http://homeassistant:8123/api/x"}}
        self.assertEqual(call(f"{self.pub}/t/{TOKEN}/api/abonner", bad)[0], 400)
        ok = {"sub": {"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}}
        code, r = call(f"{self.pub}/t/{TOKEN}/api/abonner", ok)
        self.assertEqual((code, r["enheder"]), (200, 1))
        code, r = call(f"{self.pub}/t/{TOKEN}/api/abonner", ok)  # same device again
        self.assertEqual(r["enheder"], 1)
        code, r = call(f"{self.pub}/t/{TOKEN}/api/afmeld", {"endpoint": ok["sub"]["endpoint"]})
        self.assertEqual(r["enheder"], 0)

    def test_push_without_devices(self):
        code, r = call(self.int + "/int/push", {"id": "gaest", "grund": "ny"}, self.key)
        self.assertEqual((code, r["sendt"], r["enheder"]), (200, 0, 0))
        _, r = call(self.int + "/int/push", {"id": "ingen", "grund": "ny"}, self.key)
        self.assertEqual(r["sendt"], 0)

    def test_sync_rejects_bad_ids(self):
        code, st = call(self.int + "/int/sync", {"personer": {"Bad Id!": {"token": TOKEN},
                                                              "x": {"token": "kort"}}}, self.key)  # fmt: skip
        self.assertEqual(code, 200)
        self.assertNotIn("Bad Id!", st["personer"])
        self.assertNotIn("x", st["personer"])


if __name__ == "__main__":
    unittest.main()
