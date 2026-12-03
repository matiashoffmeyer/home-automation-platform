#!/usr/bin/env python3
"""PreToolUse hook: a test server Claude starts binds 127.0.0.1, never every interface.

On 2026-11-14 the only open doors the cyber review found were our own: five
test servers left behind by Claude sessions, listening on 0.0.0.0 (the LAN and
the tailnet). CLAUDE.md said "a test server binds 127.0.0.1 and dies in the
same session", and it still happened, because the rule was text only. A Bash
command that starts a listener without a loopback bind is now rejected with
exit 2, and the reason on stderr is shown to the agent.

Caught: ``python3 -m http.server`` without ``-b/--bind 127.0.0.1|localhost|::1``;
``nc``/``ncat -l`` without a loopback address; ``socat …-LISTEN`` without
``bind=127.0.0.1``; ``--host 0.0.0.0``-style flags on a command line; and in a
heredoc body only a real bind call (``HTTPServer(("", 8000), …)``,
``host="0.0.0.0"``), so code that edits or greps text about 0.0.0.0 passes. Fails open (exit 0) on any error.
See docs/adr/0006-agent-guardrails-as-hooks.md.
"""

import json
import re
import sys

LOOPBACK = r"(?:127\.0\.0\.1|localhost|::1|\[::1\])"
READ_ONLY = {"grep", "rg", "git", "sed", "awk", "cat", "head", "tail", "less", "echo", "printf"}

RULES = [
    (
        re.compile(r"-m\s+http\.server\b"),
        re.compile(rf"(?:-b|--bind)[\s=]+{LOOPBACK}\b"),
        "python3 -m http.server binder 0.0.0.0 uden -b",
    ),
    (
        re.compile(r"\b(?:nc|ncat|netcat)\b[^|;&]*\s-[a-zA-Z]*l"),
        re.compile(LOOPBACK),
        "nc -l lytter på alle interfaces uden en loopback-adresse",
    ),
    (
        re.compile(r"\bsocat\b[^|;&]*-LISTEN:"),
        re.compile(rf"bind={LOOPBACK}"),
        "socat …-LISTEN lytter på alle interfaces uden bind=127.0.0.1",
    ),
    (
        # only in a bind position on a COMMAND line (`--host 0.0.0.0`, `-b 0.0.0.0`)
        re.compile(
            r"(?:--host|--bind|--listen|--addr(?:ess)?|-b|-l|-H)[\s=]+['\"]?0\.0\.0\.0"
            r"|--host[\s=]+(?:''|\"\")"
        ),
        None,
        "bind til alle interfaces",
    ),
]

# Inside a heredoc body (code fed to an interpreter) only a real bind CALL counts:
# a script that edits docs or greps for 0.0.0.0 must pass.
CODE = re.compile(
    r"\(\s*['\"](?:0\.0\.0\.0)?['\"]\s*,\s*(?:\d+|port|PORT)\b"  # ("0.0.0.0", 8000) / ("", port)
    r"|\bhost\s*=\s*['\"]0\.0\.0\.0['\"]"  # app.run(host="0.0.0.0")
)
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def lines_and_bodies(cmd):
    """Split into command lines and heredoc body lines."""
    command, body, end = [], [], None
    for line in cmd.split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
            else:
                body.append(line)
            continue
        command.append(line)
        m = HEREDOC.search(line)
        if m:
            end = m.group(2)
    return "\n".join(command), body


def finding(cmd):
    command, body = lines_and_bodies(cmd)
    for seg in re.split(r"&&|\|\||[;|\n]", command):
        toks = seg.split()
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks = toks[1:]
        if not toks or toks[0].rsplit("/", 1)[-1] in READ_ONLY:
            continue
        for starts, ok, why in RULES:
            if starts.search(seg) and not (ok and ok.search(seg)):
                return why
    for line in body:
        if CODE.search(line) and not re.search(LOOPBACK, line):
            return "en server i koden binder alle interfaces"
    return None


def main():
    try:
        cmd = json.load(sys.stdin).get("tool_input", {}).get("command", "")
    except Exception:
        return 0
    if not isinstance(cmd, str):
        return 0
    why = finding(cmd)
    if not why:
        return 0
    print(
        f"Blokeret af scripts/serve_guard.py: {why}. En test-server binder 127.0.0.1 "
        "og dør i SAMME session (14/11: fem efterladte Claude-servere på 0.0.0.0 var "
        "husets eneste åbne døre). Brug fx `python3 -m http.server -b 127.0.0.1 <port>`. "
        "Skal telefonen nå den over Tailscale, så som secret_set.py: bind 0.0.0.0 i "
        "KODE med et afsender-filter i verify_request, aldrig ad hoc fra en kommando.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
