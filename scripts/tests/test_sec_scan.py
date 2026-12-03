"""sec_scan: each pattern is caught in the file types it lives in, comments and fixes pass."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sec_scan as S  # noqa: E402

BAD = {
    "scripts/a.sh": "set -x\n",
    "scripts/b.sh": "set -euxo pipefail\n",
    "scripts/c.sh": 'curl -sv -H "Authorization: Bearer $T" http://x\n',
    "scripts/d.sh": "curl -sk https://x\n",
    "scripts/e.sh": "cd www && python3 -m http.server 8000 &\n",
    "scripts/f.py": "print(ha_secrets.get('router_admin_password'))\n",
    "scripts/g.sh": 'echo "token: $SUPERVISOR_TOKEN"\n',
    "packages/h.yaml": "shell_command:\n  x: curl --insecure https://x\n",
    "scripts/i.sh": "wget --no-check-certificate https://x\n",
    "scripts/j.sh": "bash -x scripts/ha_health.sh\n",
}
GOOD = {
    "scripts/a.sh": "set -euo pipefail\n# set -x for debugging\n",
    "scripts/c.sh": 'curl -s -H "Authorization: Bearer $T" http://x\n',
    "scripts/d.sh": "curl -s --connect-timeout 5 https://x\n",
    "scripts/e.sh": "python3 -m http.server -b 127.0.0.1 8000 &\n",
    "scripts/f.py": "r.login(ha_secrets.get('u'), ha_secrets.get('p'))\n",
    "scripts/g.sh": 'echo "SUPERVISOR_TOKEN mangler" >&2\necho "use \\$TOKEN"\n',
    "scripts/tests/test_x.py": "BLOCK = ['bash -x a.sh', 'curl -k x']\n",
}


def scan(files):
    with tempfile.TemporaryDirectory() as d:
        for rel, text in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        return S.scan(d)


class Scan(unittest.TestCase):
    def test_bad(self):
        for rel, text in BAD.items():
            with self.subTest(rel=rel):
                self.assertEqual(len(scan({rel: text})), 1, text)

    def test_good(self):
        self.assertEqual(scan(GOOD), [])

    def test_allow(self):
        self.assertEqual(scan({"scripts/hoejttaler_bt.py": BAD["scripts/f.py"]}), [])

    def test_house_is_clean(self):
        self.assertEqual(S.scan(), [])


if __name__ == "__main__":
    unittest.main()
