#!/usr/bin/env python3
"""Claude hooks: catch a known bug class at the EDIT, not at the commit.

  post   PostToolUse on Edit|Write|MultiEdit. Runs hazard_scan (yaml/jinja) or
         sec_scan (py/sh/yaml) and reports only the hits in the edited file.
         Exit 2 = the findings go back to Claude as feedback (the edit stays).
  stop   Stop hook. Files THIS session edited that are still uncommitted, or a
         branch ahead of its upstream → one reminder (🚀 commit + push first),
         with the scans' hits in those files. Respects ``stop_hook_active`` so it
         can never loop.

Hooks fail open: any error → exit 0 (pre-commit is still the gate).
"""

import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

HAZARD_EXT = (".yaml", ".yml", ".jinja")
SEC_EXT = (".py", ".sh", ".yaml", ".yml")
WATCH_PREFIX = (
    "automations/",
    "packages/",
    "script_pkg/",
    "scripts/",
    "custom_templates/",
    "dashboards/",
    "rosters/",
    "ejerskab/",
    ".claude/",
    "docs/",
    "addons/",
    "CLAUDE.md",
    "BACKLOG.md",
    "system_design.md",
    "configuration.yaml",
    "scripts.yaml",
    "Makefile",
    "pyproject.toml",
)


def _rel(path):
    try:
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(ROOT))
    except ValueError:
        return None
    return None if rel.startswith("..") else rel


def findings(rels):
    """Scan hits that point into one of ``rels``."""
    rels = [r for r in rels if r]
    out = []
    if any(r.endswith(HAZARD_EXT) for r in rels):
        import hazard_scan

        hazard_scan._CACHE.clear()
        for name, fn in hazard_scan.CHECKS.items():
            if name == "baseline_grew":
                continue
            with redirect_stdout(io.StringIO()):
                hits = fn()
            out += [f"[{name}] {h}" for h in hits if any(h.startswith(r + ":") for r in rels)]
    sec = [r for r in rels if r.endswith(SEC_EXT) and os.path.exists(os.path.join(ROOT, r))]
    if sec:
        import sec_scan

        out += sec_scan.scan(ROOT, files=sec)
    return out


def post(payload):
    ti = payload.get("tool_input") or {}
    rel = _rel(ti.get("file_path") or ti.get("notebook_path") or "")
    if not rel or not rel.endswith(HAZARD_EXT + SEC_EXT):
        return 0
    hits = findings([rel])
    if not hits:
        return 0
    print(
        f"scan_hook: {len(hits)} kendt(e) fejlklasse(r) i {rel} — ret nu, pre-commit "
        "blokerer ellers (bevidst → allowlisten i scannet, med et hvorfor):",
        file=sys.stderr,
    )
    for h in hits[:15]:
        print("  " + h, file=sys.stderr)
    return 2


def _edited_files(transcript):
    files = set()
    try:
        with open(transcript, encoding="utf-8") as f:
            for line in f:
                if '"file_path"' not in line:
                    continue
                try:
                    msg = json.loads(line).get("message") or {}
                except ValueError:
                    continue
                for c in msg.get("content") or []:
                    if (
                        isinstance(c, dict)
                        and c.get("type") == "tool_use"
                        and c.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit")
                    ):
                        rel = _rel((c.get("input") or {}).get("file_path") or "")
                        if rel:
                            files.add(rel)
    except OSError:
        pass
    return files


def _git(*args):
    return subprocess.run(
        ["git", "-C", ROOT, *args], capture_output=True, text=True, timeout=10
    ).stdout


def stop(payload):
    if payload.get("stop_hook_active"):
        return 0
    edited = {
        r for r in _edited_files(payload.get("transcript_path") or "") if r.startswith(WATCH_PREFIX)
    }
    dirty = set()
    for line in _git("status", "--porcelain").splitlines():
        path = line[3:].split(" -> ")[-1].strip('"')
        if path in edited:
            dirty.add(path)
    ahead = _git("rev-list", "--count", "@{u}..HEAD").strip()
    ahead = int(ahead) if ahead.isdigit() else 0
    if not dirty and not ahead:
        return 0
    msg = ["stop_guard (🚀 commit + push FØRST):"]
    if dirty:
        msg.append(f"  Ucommittet fra denne session: {', '.join(sorted(dirty)[:10])}")
    if ahead:
        msg.append(f"  {ahead} commit(s) ikke pushet.")
    hits = findings(sorted(dirty))
    if hits:
        msg.append("  Scan-fund i dem:")
        msg += ["    " + h for h in hits[:10]]
    msg.append(
        "  Committ + push (validér først), eller sig kort hvorfor det skal vente "
        "(fx brugeren bad om ikke at committe)."
    )
    print("\n".join(msg), file=sys.stderr)
    return 2


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "post"
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    try:
        return post(payload) if mode == "post" else stop(payload)
    except Exception:  # noqa: BLE001 — a hook must never break the session
        return 0


if __name__ == "__main__":
    sys.exit(main())
