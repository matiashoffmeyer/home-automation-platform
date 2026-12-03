#!/usr/bin/env python3
"""Tiny client for the new main machine (OptiPlex, B252) while it is being set up.

  python3 scripts/optiplex.py status          -> version + state
  python3 scripts/optiplex.py get /api/states  -> GET any REST path
Token: secrets key optiplex_ha_token (via ha_secrets, never printed).
"""

import json
import subprocess
import sys
import urllib.request

import ha_secrets

BASE = "http://192.0.2.196"


def get(path: str):
    r = urllib.request.Request(
        BASE + path, headers={"Authorization": "Bearer " + ha_secrets.get("optiplex_ha_token")}
    )
    return json.load(urllib.request.urlopen(r, timeout=15))


def upload(fil: str) -> int:
    """Stage a backup file on the new machine (no restore). Token goes via curl stdin."""
    cfg = f'header = "Authorization: Bearer {ha_secrets.get("optiplex_ha_token")}"\n'
    return subprocess.run(
        [
            "curl",
            "-s",
            "-m",
            "1500",
            "-K",
            "-",
            "-F",
            f"file=@{fil}",
            "-w",
            "\nHTTP %{http_code}\n",
            BASE + "/api/hassio/backups/new/upload",
        ],
        input=cfg,
        text=True,
    ).returncode


if __name__ == "__main__":
    if sys.argv[1:2] == ["status"]:
        c = get("/api/config")
        print(c["version"], c["state"])
    elif sys.argv[1:2] == ["get"] and len(sys.argv) > 2:
        print(json.dumps(get(sys.argv[2]))[:4000])
    elif sys.argv[1:2] == ["upload"] and len(sys.argv) > 2:
        sys.exit(upload(sys.argv[2]))
    else:
        sys.exit(__doc__)
