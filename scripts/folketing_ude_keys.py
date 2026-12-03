#!/usr/bin/env python3
"""The Folketing add-on's keys from the secrets store into its options (user-spec 2026-11-26).

The add-on (addons/folketing) reads `intern_noegle` and `tailscale_authkey` from its
options; a reinstall empties them, so this puts them back. Never prints a value, only
which options changed.

  python3 scripts/folketing_ude_keys.py            set what differs (read at the next start)
  python3 scripts/folketing_ude_keys.py --restart  ...and restart the add-on when something
                                                   changed (ask first: live_godkend.py spørg
                                                   … --genstart)
"""

import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ha_secrets  # noqa: E402

ADDON = "local_folketing"
NOEGLE = "folketing_ude_noegle"  # secrets_contract.py wants the keys as constants
AUTHKEY = "folketing_tailscale_authkey"


def supervisor(path, body=None):
    req = urllib.request.Request(
        f"http://supervisor{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}",
            "Content-Type": "application/json",
        },
        method="GET" if body is None else "POST",
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--restart", action="store_true", help="restart the add-on after a change")
    a = ap.parse_args()
    opts = supervisor(f"/addons/{ADDON}/info")["data"]["options"]
    vals = {
        "intern_noegle": ha_secrets.get(NOEGLE, required=False),
        # Only needed until the node has joined; an empty one is fine afterwards.
        "tailscale_authkey": ha_secrets.get(AUTHKEY, required=False),
    }
    if not vals["intern_noegle"]:
        print(f"{NOEGLE}: not set (scripts/secret_set.py generate {NOEGLE})")
        return 1
    changed = []
    for opt, val in vals.items():
        if val and opts.get(opt) != val:
            opts[opt] = val
            changed.append(opt)
    if not vals["tailscale_authkey"]:
        print(f"{AUTHKEY}: not set yet (scripts/secret_set.py ask {AUTHKEY} …)")
    if not changed:
        print("the add-on's keys match the secrets store")
        return 0
    supervisor(f"/addons/{ADDON}/options", {"options": opts})
    print(f"set: {', '.join(changed)}")
    if a.restart:
        supervisor(f"/addons/{ADDON}/restart", {})
        print("restarted")
    else:
        print("the add-on reads them at its next start")
    return 0


if __name__ == "__main__":
    sys.exit(main())
