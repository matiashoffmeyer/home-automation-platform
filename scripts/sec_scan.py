#!/usr/bin/env python3
"""Security patterns ruff's bandit rules cannot see: shell, YAML and secrets on stdout.

ruff covers the Python side (S104 bind-all, S501/S323 TLS off, S506/S301 unsafe
loads, S602 shell=True; pyproject.toml). This scan covers what lives outside a
Python AST, in every tracked .sh, .py and .yaml file:

  shell_trace    `set -x`, `bash -x`, `curl -v`: xtrace and verbose curl print the
                 expanded Authorization header (2026-11-02: the supervisor token
                 in a transcript). secret_guard stops Claude typing it; this stops
                 it being committed into a script that Claude later runs.
  tls_off        `curl -k`/`--insecure`, `wget --no-check-certificate`.
  http_server    `http.server` started without a loopback bind (2026-11-14: five
                 left-behind test servers on 0.0.0.0 were the house's only open
                 doors). serve_guard.py stops the ad-hoc command; this the script.
  secret_print   a Python `print(` of `ha_secrets.get(...)`, or a shell `echo` of
                 an expanded *TOKEN/PASSWORD/SECRET variable: whoever runs it puts
                 the value on stdout, i.e. in a transcript.

Comments are skipped. Exceptions go in ALLOW with a reason. Exit 1 on findings.
"""

import os
import re
import subprocess
import sys

ROOT = os.environ.get("SEC_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The guards and their tests hold these patterns as DATA.
SKIP = re.compile(
    r"(^|/)tests?/|^scripts/(secret_guard|secret_leak_scan|serve_guard|sec_scan)\.py$"
    r"|^docs/|\.md$"
)

LOOPBACK = r"(?:127\.0\.0\.1|localhost|::1)"
SECRET_VAR = r"\$\{?[A-Za-z_]*(?:TOKEN|PASSWORD|PASSWD|SECRET|API_?KEY)\w*\}?"

CHECKS = {
    "shell_trace": (
        (".sh", ".yaml", ".yml", ".py"),
        re.compile(
            r"(?:^|[;&|]\s*)set\s+-[a-z]*x"
            r"|\bbash\s+-[a-z]*x\b"
            r"|\bcurl\b[^\n#]*\s(?:-[a-zA-Z]*v[a-zA-Z]*\b|--verbose|--trace)"
        ),
        "xtrace/verbose curl printer Authorization-headeren udfoldet",
    ),
    "tls_off": (
        (".sh", ".yaml", ".yml", ".py"),
        re.compile(
            r"\bcurl\b[^\n#]*\s(?:-[a-zA-Z]*k[a-zA-Z]*\b|--insecure)"
            r"|\bwget\b[^\n#]*--no-check-certificate"
        ),
        "TLS-verifikation slået fra",
    ),
    "http_server": (
        (".sh", ".yaml", ".yml", ".py"),
        re.compile(r"http\.server\b(?![^\n]*(?:-b|--bind)[\s=]+" + LOOPBACK + r")[^\n]*\d{2,5}"),
        "http.server uden -b 127.0.0.1 lytter på LAN og tailnet",
    ),
    "secret_print": (
        (".py", ".sh"),
        re.compile(
            r"\bprint\([^\n#]*ha_secrets\.get\("
            r"|^\s*(?:echo|printf)\b[^\n#]*(?<![\\'])" + SECRET_VAR
        ),
        "hemmeligheden lander på stdout = i en transcript",
    ),
}

# (check, path) → reason. Keep it short; every line is an exception to a rule.
ALLOW = {
    ("secret_print", "scripts/hoejttaler_bt.py"): (
        "SSH_ASKPASS-hjælper: ssh læser stdout; afviser kørsel uden SSH_ASKPASS_REQUIRE"
    ),
}


def tracked(root):
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files"], capture_output=True, text=True, check=True
        ).stdout
        return out.split()
    except OSError, subprocess.CalledProcessError:
        files = []
        for d, _, fs in os.walk(root):
            if "/.git" in d or "/.cache" in d:
                continue
            files += [os.path.relpath(os.path.join(d, f), root) for f in fs]
        return files


def comment(line, ext):
    s = line.lstrip()
    return s.startswith("#") or (ext == ".py" and s.startswith(('"""', "'''")))


def scan(root=None, files=None):
    """All tracked files, or just ``files`` (repo-relative, may be untracked)."""
    root = root or ROOT
    hits = []
    for rel in files if files is not None else tracked(root):
        if SKIP.search(rel):
            continue
        ext = os.path.splitext(rel)[1]
        todo = [(k, rx, why) for k, (exts, rx, why) in CHECKS.items() if ext in exts]
        if not todo:
            continue
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="ignore") as f:
                lines = f.read().split("\n")
        except OSError:
            continue
        for n, line in enumerate(lines, 1):
            if comment(line, ext):
                continue
            for k, rx, why in todo:
                if rx.search(line) and (k, rel) not in ALLOW:
                    hits.append(f"[{k}] {rel}:{n}: {why} — {line.strip()[:100]}")
    return hits


def main():
    hits = scan()
    for h in hits:
        print(h)
    if hits:
        print(
            f"\n{len(hits)} fund. Bevidst? → ALLOW i scripts/sec_scan.py med et hvorfor.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
