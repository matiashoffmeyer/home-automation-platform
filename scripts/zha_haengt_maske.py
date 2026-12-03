#!/usr/bin/env python3
"""Maskér en hængt ZHA-occupancy-sensor som `off` (B338, 2026-12-02).

Depot-VALLHORN'en (sleepy end device) taber sine unoccupied-rapporter, så HA
står `on` i timevis og spærrer Dormant m.fl. En ZHA-entity kan ikke polles, og
HA har ingen service der sætter en binary_sensors state. Vi skriver derfor
`off` direkte i state-maskinen (POST /api/states) med de samme attributter.
Næste ægte rapport fra enheden overskriver masken, så den er selvhelende.

Kaldes fra `shell_command.zha_haengt_maske` (packages/valhorn_watchdog.yaml).
Rører kun entities i ALLOWED og kun når de står `on`.
"""

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ha_secrets  # noqa: E402

HA_URL = "http://127.0.0.1:8123"
ALLOWED = {"binary_sensor.depot_valhorn_occupancy"}


def _req(method: str, path: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        HA_URL + path,
        data=data,
        method=method,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ALLOWED:
        print("ukendt entity", file=sys.stderr)
        return 2
    entity = sys.argv[1]
    token = ha_secrets.get(ha_secrets.HA_API_TOKEN)
    cur = _req("GET", f"/api/states/{entity}", token)
    if cur.get("state") != "on":
        print(f"{entity} står {cur.get('state')} — intet at maskere")
        return 0
    attrs = dict(cur.get("attributes") or {})
    attrs["maskeret_haengt"] = True
    _req("POST", f"/api/states/{entity}", token, {"state": "off", "attributes": attrs})
    print(f"{entity}: on → off (maskeret)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
