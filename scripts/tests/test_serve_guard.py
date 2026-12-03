"""serve_guard: a listener Claude starts binds loopback; reading about 0.0.0.0 is fine."""

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import serve_guard as G  # noqa: E402

BLOCK = [
    "python3 -m http.server 8000",
    "cd /tmp && python3 -m http.server 8765 &",
    "python3 -m http.server --bind 0.0.0.0 8000",
    "nc -l 9000",
    "nc -lk -p 9000",
    "socat TCP-LISTEN:9000,fork STDOUT",
    "uvicorn app:app --host 0.0.0.0 --port 8000",
    "flask run --host=0.0.0.0",
    "python3 - <<'EOF'\nfrom http.server import *\nHTTPServer(('', 8000), SimpleHTTPRequestHandler).serve_forever()\nEOF",
    "python3 - <<'EOF'\nHTTPServer(('0.0.0.0', 8000), H).serve_forever()\nEOF",
    "HOST=x python3 srv.py --bind 0.0.0.0",
]
ALLOW = [
    "python3 -m http.server -b 127.0.0.1 8000",
    "python3 -m http.server --bind localhost 8000",
    "nc -l 127.0.0.1 9000",
    "socat TCP-LISTEN:9000,bind=127.0.0.1 STDOUT",
    "uvicorn app:app --host 127.0.0.1",
    "grep -rn '0.0.0.0' scripts/",
    "git log -S 'http.server'",
    "python3 - <<'EOF'\nimport re\nprint(re.findall(r'0\\.0\\.0\\.0', open('x').read()))\nEOF",
    "nc -z 192.0.2.111 8123",
    "curl -s http://127.0.0.1:8123/api/",
    "ruff check --select S104 .",
    # code that edits docs about a bind (2026-12-03: the guard blocked its own ADR line)
    "python3 - <<'EOF'\nt = t.replace(a, '`--host 0.0.0.0`: rejected')\nEOF",
    "python3 - <<'EOF'\nsrv = HTTPServer(('127.0.0.1', 8000), H)\nEOF",
]


class Guard(unittest.TestCase):
    def test_block(self):
        for c in BLOCK:
            with self.subTest(c=c):
                self.assertTrue(G.finding(c))

    def test_allow(self):
        for c in ALLOW:
            with self.subTest(c=c):
                self.assertIsNone(G.finding(c))

    def test_hook_protocol(self):
        script = os.path.join(os.path.dirname(__file__), "..", "serve_guard.py")

        def run(stdin):
            return subprocess.run(
                [sys.executable, script], input=stdin, capture_output=True, text=True
            )

        r = run(json.dumps({"tool_input": {"command": "python3 -m http.server"}}))
        self.assertEqual(r.returncode, 2)
        self.assertIn("127.0.0.1", r.stderr)
        self.assertEqual(run(json.dumps({"tool_input": {"command": "ls"}})).returncode, 0)
        self.assertEqual(run("not json").returncode, 0)  # fails open


if __name__ == "__main__":
    unittest.main()
