#!/usr/bin/env python3
"""Move the house between the two machines (OptiPlex <-> NUC), B252/B253.

The person at the machines only replugs: power, network and the two USB sticks.
Claude runs everything else with this script, from the machine that is running
the house now.

  python3 scripts/skift.py find                  -> which machines answer on the LAN
  python3 scripts/skift.py nulstil <ip> --ja     -> make an OLD main a clean reserve
                                                   (stop its add-ons, optionally fetch its DB,
                                                   wipe the data disk -> onboarding)
  python3 scripts/skift.py overfoer <ip> --ja    -> move the house to the reserve at <ip>
  python3 scripts/skift.py fortryd --ja          -> undo overfoer on THIS machine
                                                   (only before its power is pulled)
  python3 scripts/skift.py efter                 -> on the new main: check + repair the
                                                   machine-bound bits

`overfoer` and `nulstil` stop the house; start them detached (they outlive the
SSH session, which dies with the Tailscale add-on):
  setsid nohup python3 scripts/skift.py overfoer <ip> --ja > /share/skift/log.txt 2>&1 &

Why each step exists (27/11 migration): docs/skifte_drejebog.md, "Hvorfor".
Tokens and the backup key are read here and never printed.
"""

import asyncio
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import ha_secrets

LAN = "192.168.0."
MAIN_IP = "192.0.2.151"
VACATE_IP = "192.0.2.103"  # the old main parks here until its power is pulled
GATEWAY = "192.168.0.1"
CONFIG = "/homeassistant"
LOGDIR = "/share/skift"
NEUTER_SUFFIX = ".skiftet"
SELF_SLUG = "a0d7b954_ssh"
# add-ons with their own tailscaled: they lose the control plane when the IP changes
TAILSCALE_EMBEDDED = ["local_trailbuddy", "local_folketing"]
STOP_FIRST = "a0d7b954_tailscale"  # same node identity on both machines
OTBR = "core_openthread_border_router"
# the two sticks the person moves; by-id paths follow the stick, not the machine
STICKS = {
    "ZBT-2 (Zigbee)": "usb-Nabu_Casa_ZBT-2_911599ED786C-if00",
    "Sonoff (Thread)": "usb-Itead_Sonoff_Zigbee_3.0_USB_Dongle_Plus_V2_1ce022a8cbf3ef11a8f8c51b6d9880ab-if00-port0",
}
ZHA_ENTRY = "01KN9E1XNA0E19B99YAQ33EE3X"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def token():
    return ha_secrets.get("ha_api_token")


def backup_password():
    with open(f"{CONFIG}/.storage/backup") as f:
        return json.load(f)["data"]["config"]["create_backup"]["password"]


# ---------- HTTP helpers ----------


def http(url, data=None, method=None, auth=True, timeout=20):
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = "Bearer " + token()
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode(errors="replace")


def sup(path, data=None, method=None, timeout=60):
    """THIS machine's Supervisor (SSH add-on, role manager: no datadisk wipe)."""
    req = urllib.request.Request(
        "http://supervisor" + path,
        data=None if data is None else json.dumps(data).encode(),
        headers={
            "Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"],
            "Content-Type": "application/json",
        },
        method=method or ("POST" if data is not None else "GET"),
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


async def _ws_supervisor(ip, calls, timeout):
    import websockets

    async with websockets.connect(f"ws://{ip}:8123/api/websocket", max_size=None) as w:
        await w.recv()
        await w.send(json.dumps({"type": "auth", "access_token": token()}))
        if json.loads(await w.recv()).get("type") != "auth_ok":
            raise RuntimeError(f"{ip}: token afvist")
        out = []
        for i, (endpoint, method, data) in enumerate(calls, 1):
            msg = {"id": i, "type": "supervisor/api", "endpoint": endpoint, "method": method}
            if data is not None:
                msg["data"] = data
            msg["timeout"] = timeout
            await w.send(json.dumps(msg))
            while True:
                r = json.loads(await asyncio.wait_for(w.recv(), timeout + 30))
                if r.get("id") == i:
                    break
            if not r.get("success"):
                raise RuntimeError(f"{ip} {endpoint}: {r.get('error')}")
            out.append(r.get("result"))
        return out


def remote_sup(ip, endpoint, method="get", data=None, timeout=120):
    """ANOTHER machine's Supervisor, through its HA core (admin token, full access)."""
    return asyncio.run(_ws_supervisor(ip, [(endpoint, method, data)], timeout))[0]


# ---------- discovery ----------


def probe(ip):
    try:
        ob = http(f"http://{ip}:8123/api/onboarding", auth=False, timeout=3)
        if isinstance(ob, list) and not all(s.get("done") for s in ob):
            return ip, "reserve (velkomst-skærm)"
    except urllib.error.HTTPError as e:
        if e.code not in (401, 404):  # onboarding done (views gone after onboarding)
            return ip, f"svarer {e.code}"
    except OSError:
        return ip, None
    try:
        c = http(f"http://{ip}:8123/api/config", timeout=5)
        return ip, f"HUSET kører ({c.get('version')}, {c.get('state')})"
    except urllib.error.HTTPError as e:
        return ip, f"HA, men husets token afvises ({e.code})"
    except OSError:
        return ip, None


def find():
    with concurrent.futures.ThreadPoolExecutor(64) as ex:
        res = [r for r in ex.map(probe, [LAN + str(i) for i in range(2, 255)]) if r[1]]
    return res


def own_ips():
    info = sup("/network/info")["data"]
    return {
        a.split("/")[0]
        for i in info["interfaces"]
        for a in (i.get("ipv4") or {}).get("address", [])
    }


def primary_iface_local():
    for i in sup("/network/info")["data"]["interfaces"]:
        if i.get("primary"):
            return i["interface"]
    raise RuntimeError("ingen primær netværksflade")


def static_ipv4(ip):
    return {
        "ipv4": {
            "method": "static",
            "address": [f"{ip}/24"],
            "gateway": GATEWAY,
            "nameservers": [GATEWAY],
        }
    }


def router_reserve(mac):
    """The router's .103 reservation follows the main: a wiped old main on DHCP would
    otherwise get .103 back (27/11). Sagemcom API as in scripts/gaeste_wifi.py."""
    from gaeste_wifi import Router

    body = {
        "enable": 1,
        "macaddress": mac.lower(),
        "hostname": "homeassistant",
        "ipaddress": MAIN_IP,
    }
    r = Router()
    r.login(ha_secrets.get("router_admin_user"), ha_secrets.get("router_admin_password"))
    try:
        for c in r._kald("GET", "/api/v1/dhcp/clients")[0]["dhcp"]["clients"]:
            if c["ipaddress"] == MAIN_IP:
                r._kald("PUT", f"/api/v1/dhcp/clients/{c['id']}", body)
                return
        r._kald("POST", "/api/v1/dhcp/clients", body)
    finally:
        r.logout()


def ip_free(ip):
    return subprocess.run(["ping", "-c", "2", "-W", "1", ip], capture_output=True).returncode != 0


def push(ip, msg):
    """Push through the machine running the house; silent in AirBnB mode (CLAUDE.md)."""
    try:
        mode = http(f"http://{ip}:8123/api/states/input_select.house_mode")["state"]
        if mode == "AirBnB":
            log("push sprunget over (AirBnB):", msg)
            return
        http(
            f"http://{ip}:8123/api/services/notify/mobile_app_phone_a",
            {"title": "Maskine-skift", "message": msg},
        )
    except Exception as e:  # noqa: BLE001 - a missing push must not stop the switch
        log("push fejlede:", e)


def wait(fn, what, timeout, every=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            v = fn()
            if v:
                return v
        except Exception:  # noqa: BLE001, S110 - polling a machine that is rebooting
            pass
        time.sleep(every)
    raise RuntimeError(f"timeout: {what}")


# ---------- nulstil: an old main becomes a clean reserve ----------


def sup_running(ip):
    """A booting Supervisor rejects backups ('system is not running - startup', 27/11)."""
    return wait(
        lambda: remote_sup(ip, "/info").get("state") == "running",
        f"{ip} supervisor kører",
        1800,
        15,
    )


def nulstil(ip, hent_db):
    sup_running(ip)
    log(f"nulstil {ip}: stop add-ons (Tailscale først)")
    addons = remote_sup(ip, "/addons")["addons"]
    order = sorted(addons, key=lambda a: a["slug"] != STOP_FIRST)
    for a in order:
        if a["state"] == "started" and a["slug"] != SELF_SLUG:
            try:
                remote_sup(ip, f"/addons/{a['slug']}/stop", "post")
                log("  stoppet", a["slug"])
            except Exception as e:  # noqa: BLE001
                log("  kunne ikke stoppe", a["slug"], e)
    if hent_db:
        log("backup MED database på den gamle (historikken siden sidste skift)")
        pw = backup_password()
        r = remote_sup(
            ip,
            "/backups/new/partial",
            "post",
            {
                "name": "nulstil-historik",
                "homeassistant": True,
                "homeassistant_exclude_database": False,
                "password": pw,
                "compressed": True,
            },
            timeout=1800,
        )
        slug = r["slug"]
        os.makedirs(LOGDIR, exist_ok=True)
        dst = f"{LOGDIR}/nulstil_{slug}.tar"
        # core's backup download decrypts on the fly -> a plain tar for scripts/db_flet.py
        url = f"http://{ip}:8123/api/backup/download/{slug}?" + urllib.parse.urlencode(
            {"agent_id": "hassio.local", "password": pw}
        )
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token()})
        with urllib.request.urlopen(req, timeout=1800) as r, open(dst, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        log(
            "  hentet",
            dst,
            os.path.getsize(dst) // 2**20,
            "MB -> flet: docs/skifte_drejebog.md, 'Hul i historikken'",
        )
    log("wipe datadisk -> velkomst-skærm (genstarter)")
    try:
        remote_sup(ip, "/os/datadisk/wipe", "post", timeout=60)
    except Exception as e:  # noqa: BLE001 - the connection dies when it reboots
        log("  (forbindelsen lukket:", e, ")")
    found = wait(
        lambda: [r for r in find() if r[1].startswith("reserve")], "reserve dukker op", 1800, 30
    )
    log("reserve klar:", found)


# ---------- overfoer: move the house to the reserve ----------


def overfoer(ip):
    if probe(ip)[1] != "reserve (velkomst-skærm)":
        raise SystemExit(f"{ip} står ikke på velkomst-skærmen: {probe(ip)[1]}")
    os.makedirs(LOGDIR, exist_ok=True)
    pw = backup_password()

    log("1/9 gem restore-state, stop add-ons og HA på DENNE maskine")
    sup("/core/api/services/homeassistant/save_persistent_states", {})
    time.sleep(2)
    addons = sup("/addons")["data"]["addons"]
    for a in sorted(addons, key=lambda a: a["slug"] != STOP_FIRST):
        if a["state"] == "started" and a["slug"] != SELF_SLUG:
            sup(f"/addons/{a['slug']}/stop", {}, timeout=300)
            log("  stoppet", a["slug"])
    sup("/core/stop", {}, timeout=600)
    log("  HA stoppet — huset er nu uden styring indtil 6/8")

    log("2/9 kold backup med database (intet skriver længere)")
    r = sup(
        "/backups/new/full",
        {
            "name": "skift " + time.strftime("%Y-%m-%d %H:%M"),
            "password": pw,
            "compressed": True,
            "homeassistant_exclude_database": False,
        },
        timeout=3600,
    )
    slug = r["data"]["slug"]
    info = sup(f"/backups/{slug}/info")["data"]
    log(
        f"  backup {slug}: {round(info['size'])} MB, add-ons {len(info['addons'])}, mapper {info['folders']}"
    )

    log(f"3/9 upload til {ip}")
    res = subprocess.run(
        [
            "curl",
            "-sS",
            "-m",
            "3600",
            "-F",
            f"file=@/backup/{slug}.tar",
            f"http://{ip}:8123/api/onboarding/backup/upload?agent_id=hassio.local",
        ],
        capture_output=True,
        text=True,
    )
    backup_id = json.loads(res.stdout)["backup_id"]

    log("4/9 genopret på reserven (med database)")
    http(
        f"http://{ip}:8123/api/onboarding/backup/restore",
        {
            "backup_id": backup_id,
            "agent_id": "hassio.local",
            "password": pw,
            "restore_database": True,
            "restore_addons": [a["slug"] for a in info["addons"]],
            "restore_folders": info["folders"],
        },
        auth=False,
        timeout=120,
    )

    def up():
        return http(f"http://{ip}:8123/api/config", timeout=5).get("state") == "RUNNING"

    wait(up, "reserven kører huset", 3600, 20)
    log("  reserven kører huset")

    log("5/9 gør DENNE maskine ufarlig hvis den tændes igen (fortryd: skift.py fortryd)")
    for a in addons:
        if a["slug"] != SELF_SLUG:
            try:
                sup(f"/addons/{a['slug']}/options", {"boot": "manual"})
            except Exception as e:  # noqa: BLE001
                log("  boot=manual fejlede", a["slug"], e)
    for f in (".storage/core.config_entries", "configuration.yaml"):
        os.replace(f"{CONFIG}/{f}", f"{CONFIG}/{f}{NEUTER_SUFFIX}")
    with open(f"{CONFIG}/configuration.yaml", "w") as f:
        f.write(
            "# skift.py: denne maskine er IKKE huset længere (fortryd: skift.py fortryd)\nhomeassistant:\nhttp:\n"
        )

    log(f"6/9 adresser: denne -> {VACATE_IP}, reserven -> {MAIN_IP}")
    if not ip_free(VACATE_IP):
        raise SystemExit(f"{VACATE_IP} er optaget — vælg en anden VACATE_IP")
    sup(f"/network/interface/{primary_iface_local()}/update", static_ipv4(VACATE_IP))
    time.sleep(10)
    prim = next(i for i in remote_sup(ip, "/network/info")["interfaces"] if i.get("primary"))
    iface = prim["interface"]
    try:
        router_reserve(prim["mac"])
        log("  router: .103-reservationen flyttet til", prim["mac"])
    except Exception as e:  # noqa: BLE001 - static .103 still works; fix by hand
        log("  router-reservation fejlede (flyt den selv):", e)
    try:
        remote_sup(ip, f"/network/interface/{iface}/update", "post", static_ipv4(MAIN_IP))
    except Exception as e:  # noqa: BLE001 - the connection dies with the old address
        log("  (forbindelsen lukket:", e, ")")
    wait(up_at(MAIN_IP), f"reserven på {MAIN_IP}", 300, 10)

    log("7/9 add-ons med egen Tailscale genstartes (ny adresse)")
    for s in TAILSCALE_EMBEDDED:
        try:
            remote_sup(MAIN_IP, f"/addons/{s}/restart", "post", timeout=300)
        except Exception as e:  # noqa: BLE001
            log("  ", s, e)

    log("8/9 Thread-routeren skal bruge den NYE maskines netkort")
    iface = next(
        i["interface"]
        for i in remote_sup(MAIN_IP, "/network/info")["interfaces"]
        if i.get("primary")
    )
    opts = remote_sup(MAIN_IP, f"/addons/{OTBR}/info")["options"]
    opts["backbone_interface"] = iface
    remote_sup(MAIN_IP, f"/addons/{OTBR}/options", "post", {"options": opts})
    push(
        MAIN_IP,
        "Huset kører på den nye maskine. Træk strømmen ud af den GAMLE, og flyt ZBT-2 og "
        "Sonoff (med forlængerkablet) over i den nye. Du får en besked når lyset virker igen.",
    )

    log("9/9 venter på at de to USB-stik dukker op på den nye maskine")

    def sticks():
        devs = " ".join(json.dumps(d) for d in remote_sup(MAIN_IP, "/hardware/info")["devices"])
        missing = [n for n, sid in STICKS.items() if sid not in devs]
        return not missing

    try:
        wait(sticks, "USB-stikkene", 4 * 3600, 15)
    except RuntimeError:
        push(MAIN_IP, "Jeg kan stadig ikke se ZBT-2 og Sonoff på den nye maskine. Sidder de i?")
        raise
    time.sleep(10)
    remote_sup(MAIN_IP, f"/addons/{OTBR}/restart", "post", timeout=300)
    http(
        f"http://{MAIN_IP}:8123/api/config/config_entries/entry/{ZHA_ENTRY}/reload", {}, timeout=120
    )
    time.sleep(90)
    push(
        MAIN_IP,
        "Skiftet er færdigt: Zigbee og Thread kører på den nye maskine. Claude tjekker resten.",
    )
    log("færdig — kør skift.py efter på den nye maskine")


def up_at(ip):
    return lambda: http(f"http://{ip}:8123/api/config", timeout=5).get("state") == "RUNNING"


def fortryd():
    for f in (".storage/core.config_entries", "configuration.yaml"):
        if os.path.exists(f"{CONFIG}/{f}{NEUTER_SUFFIX}"):
            os.replace(f"{CONFIG}/{f}{NEUTER_SUFFIX}", f"{CONFIG}/{f}")
    for a in sup("/addons")["data"]["addons"]:
        if a["slug"] != SELF_SLUG:
            sup(f"/addons/{a['slug']}/options", {"boot": "auto"})
    sup(f"/network/interface/{primary_iface_local()}/update", static_ipv4(MAIN_IP))
    time.sleep(10)
    sup("/core/start", {}, timeout=600)
    for a in sup("/addons")["data"]["addons"]:
        if a["slug"] != SELF_SLUG and a["state"] != "started":
            try:
                sup(f"/addons/{a['slug']}/start", {}, timeout=300)
            except Exception as e:  # noqa: BLE001
                log("  ", a["slug"], e)
    log("fortrudt: denne maskine er huset igen (sørg for at reserven er slukket)")


# ---------- efter: on the new main ----------


def efter():
    ok = True
    addons = {a["slug"]: a for a in sup("/addons")["data"]["addons"]}
    for slug, a in addons.items():
        boot = sup(f"/addons/{slug}/info")["data"]["boot"]
        if a["state"] != "started" and boot == "auto":
            log("starter", slug)
            try:
                sup(f"/addons/{slug}/start", {}, timeout=300)
            except Exception as e:  # noqa: BLE001
                ok = False
                log("  fejl", slug, e)
    if not os.path.exists(f"{CONFIG}/.cache/dev-venv/bin/ruff"):
        log("dev_setup.sh (git hooks + ruff)")
        subprocess.run(["bash", f"{CONFIG}/scripts/dev_setup.sh"], capture_output=True)
    # /addons er maskinens eget filtræ (ikke i backuppen): uden kopien står de
    # lokale add-ons som `detached` og kan ikke bygges om (27/11).
    kopieret = False
    for src in sorted(os.listdir(f"{CONFIG}/addons")):
        if os.path.isfile(f"{CONFIG}/addons/{src}/config.yaml") and not os.path.exists(
            f"/addons/{src}"
        ):
            log("kopierer lokalt add-on til /addons:", src)
            shutil.copytree(
                f"{CONFIG}/addons/{src}",
                f"/addons/{src}",
                ignore=shutil.ignore_patterns("__pycache__", "tests"),
            )
            kopieret = True
    if kopieret:
        sup("/store/reload", {}, timeout=300)
    if MAIN_IP not in own_ips():
        log(f"ADVARSEL: denne maskine har ikke {MAIN_IP}")
        ok = False
    log("kør nu ./scripts/ha_health.sh deploy og ./scripts/ha_health.sh nuc")
    return 0 if ok else 1


def main():
    a = sys.argv[1:]
    if a[:1] == ["find"]:
        mine = own_ips()
        for ip, what in find():
            print(ip, what, "(denne)" if ip in mine else "")
        return 0
    if a[:1] == ["efter"]:
        return efter()
    if "--ja" not in a:
        sys.exit(__doc__)
    if a[:1] == ["nulstil"] and len(a) > 1:
        nulstil(a[1], "--hent-db" in a)
    elif a[:1] == ["overfoer"] and len(a) > 1:
        overfoer(a[1])
    elif a[:1] == ["fortryd"]:
        fortryd()
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
