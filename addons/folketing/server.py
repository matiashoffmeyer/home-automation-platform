#!/usr/bin/env python3
"""Folketinget for people outside the house: a public page and Web Push.

User-spec 2026-11-26: the user's mother's partner gets the same Folketing
questions as the user. He is never on the tailnet or the home wifi, so this
add-on has its own Tailscale Funnel address. The add-on is a thin relay. Home
Assistant (scripts/folketing.py `ude`) owns every Folketing decision: what to
ask, when to push, the agreement figures. It sends each person's finished page
data here and fetches the answers back. Only the page and the push
subscriptions live here. The add-on holds no HA token and no house data.

Public (port 8080, behind Funnel), everything under the person's own link
/t/<token>/ (unknown token → 404):
  GET  /t/<token>/                  the app (index.html, app.js, sw.js, style.css)
  GET  /t/<token>/manifest.webmanifest, ikon-192.png, ikon-512.png, badge.png
  GET  /t/<token>/api/doc           the page data, with answers given here laid on top
  GET  /t/<token>/api/tekst?id=     one proposal's summary (Folketing's own resume)
  GET  /t/<token>/api/vapid         the push public key (applicationServerKey)
  POST /t/<token>/api/svar          {"sag": "123", "svar": "FOR|IMOD|NEUTRAL"}
  POST /t/<token>/api/abonner       {"sub": PushSubscription.toJSON(), "gammel": endpoint?}
  POST /t/<token>/api/afmeld        {"endpoint": ...}
  POST /t/<token>/api/test          one push now, so the sign-up shows it works
  GET  /health                      {"ok": true}: the Funnel watchdog only

Internal (port 8081, Docker network only, header X-Noegle = the intern_noegle option):
  GET  /int/status                  public_url + per person: answers, devices, last seen
  POST /int/sync                    {"personer": {id: {"token", "doc", "tekster"}}}
  POST /int/push                    {"id": person, "grund": "ny|paamind"} → push to all devices

A push has no payload (webpush.py): the service worker fetches api/doc and shows
the person's open questions. After an answer, a sign-up or a removed device, the
add-on calls HA's webhook (the same key) so the page's figures update within
seconds.
"""

from __future__ import annotations

import copy
import gzip
import hmac
import json
import os
import re
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request
import zlib
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import webpush

DATA_DIR = os.environ.get("DATA_DIR", "/data")
WWW = os.environ.get("WWW_DIR", "/www")
PORT = int(os.environ.get("PORT", "8080"))
INTERN_PORT = int(os.environ.get("INTERN_PORT", "8081"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
NOEGLE = os.environ.get("INTERN_NOEGLE", "").strip()
HA_URL = os.environ.get("HA_URL", "http://homeassistant:8123").rstrip("/")
STATE = os.path.join(DATA_DIR, "state.json")
VAPID = os.path.join(DATA_DIR, "vapid.json")

TOKEN = re.compile(r"[A-Za-z0-9_-]{20,80}")
SAG = re.compile(r"\d{1,9}")
SVAR = ("FOR", "IMOD", "NEUTRAL")
MAX_BODY = 8192
MAX_SUBS = 6  # devices per person; the oldest goes first
STATIC = {
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)

lock = threading.RLock()
state: dict = {"personer": {}}
vapid_d = 0
# Per person and action: the times of recent calls (abuse brake, not security).
recent: dict[tuple[str, str], list[float]] = {}


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def load() -> None:
    global state, vapid_d
    try:
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {"personer": {}}
    state.setdefault("personer", {})
    try:
        with open(VAPID, encoding="utf-8") as f:
            vapid_d = int(json.load(f)["d"], 16)
    except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError):
        vapid_d = webpush.new_key()
        _write(VAPID, {"d": format(vapid_d, "064x"), "lavet": now_iso()})
        log("new VAPID key (devices must sign up again)")
    # Self-check: a key that cannot sign would fail every push silently.
    pub = webpush.mul(vapid_d)
    r, s = webpush.sign(vapid_d, b"selftest")
    if not webpush.verify(pub, b"selftest", r, s):
        sys.exit("VAPID self-check failed")


def _write(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def save() -> None:
    with lock:
        _write(STATE, state)


def person_for(token: str):
    """(id, person) for a link token, compared in constant time; else (None, None)."""
    found = (None, None)
    with lock:
        for pid, p in state["personer"].items():
            if hmac.compare_digest(str(p.get("token", "")), token):
                found = (pid, p)
    return found


def brake(pid: str, what: str, most: int, per_s: float) -> bool:
    """True when `what` has been called `most` times within `per_s` seconds."""
    t = time.time()
    with lock:
        lst = [x for x in recent.get((pid, what), []) if t - x < per_s]
        if len(lst) >= most:
            recent[(pid, what)] = lst
            return True
        lst.append(t)
        recent[(pid, what)] = lst
    return False


def doc_for(p: dict) -> dict:
    """HA's page data with the answers given here laid on top (they are newer)."""
    with lock:
        d = copy.deepcopy(p.get("doc") or {})
        lokal = dict(p.get("svar") or {})
        subs = len(p.get("subs") or [])
        test = time.time() < p.get("test_til", 0)
    for r in d.get("alle") or []:
        mit = lokal.get(str(r.get("id")))
        if mit and r.get("s") != mit["svar"]:
            r["s"] = mit["svar"]
            r["ny"] = True  # HA has not seen it yet: the parties' votes follow
            for k in ("v", "f", "i"):
                r.pop(k, None)
    d["push"] = [x for x in d.get("push") or [] if str(x.get("id")) not in lokal]
    d["enheder"] = subs
    d["test"] = test
    return d


# --- Push -------------------------------------------------------------------------


def push_person(pid: str, grund: str) -> dict:
    with lock:
        p = state["personer"].get(pid)
        subs = list((p or {}).get("subs") or [])
    if not p:
        return {"sendt": 0, "fejl": ["ukendt person"]}
    sub_claim = PUBLIC_URL or "https://folketing.invalid"
    sendt, fejl, gone = 0, [], []
    for s in subs:
        code = webpush.send(s["endpoint"], vapid_d, sub_claim, topic="folketing")
        host = urllib.parse.urlsplit(s["endpoint"]).hostname or "?"
        if code in (200, 201, 202):
            sendt += 1
        elif code in (404, 410):
            gone.append(s["endpoint"])
            fejl.append(f"{host}: {code} afmeldt")
        else:
            fejl.append(f"{host}: {code}")
    with lock:
        p = state["personer"].get(pid) or {}
        if gone:
            p["subs"] = [s for s in p.get("subs") or [] if s["endpoint"] not in gone]
        p["sidst_push"] = {"tid": now_iso(), "grund": grund, "sendt": sendt, "fejl": fejl}
    save()
    log(f"push {pid} ({grund}): {sendt}/{len(subs)} sent{'; ' + ', '.join(fejl) if fejl else ''}")
    if gone:
        poke_ha()
    return {"sendt": sendt, "enheder": len(subs), "fejl": fejl}


# --- HA's webhook (debounced) ------------------------------------------------------

_poke_timer: threading.Timer | None = None


def _poke() -> None:
    if not NOEGLE:
        return
    req = urllib.request.Request(
        f"{HA_URL}/api/webhook/{NOEGLE}", data=b"{}", method="POST",
        headers={"Content-Type": "application/json"},
    )  # fmt: skip
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as ex:  # noqa: BLE001 — HA restarting; the hourly sync catches up
        log(f"webhook to HA failed: {type(ex).__name__}")


def poke_ha(delay: float = 4.0) -> None:
    """Ask HA to sync soon; several answers in a row become one sync."""
    global _poke_timer
    with lock:
        if _poke_timer:
            _poke_timer.cancel()
        _poke_timer = threading.Timer(delay, _poke)
        _poke_timer.daemon = True
        _poke_timer.start()


# --- Icons (drawn here, so no binary files in git) ---------------------------------


def _png(w: int, h: int, px) -> bytes:
    rows = []
    for y in range(h):
        row = bytearray(b"\x00")
        for x in range(w):
            row += bytes(px(x, y))
        rows.append(bytes(row))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


def _temple(u: float, v: float) -> bool:
    """A columned building in the unit square: pediment, roof bar, 4 columns, steps."""
    if 0.18 <= v < 0.36:  # pediment (triangle)
        half = (v - 0.18) / 0.18 * 0.34
        return abs(u - 0.5) <= half
    if 0.36 <= v < 0.42:
        return 0.15 <= u <= 0.85
    if 0.45 <= v < 0.72:
        return any(c <= u <= c + 0.08 for c in (0.21, 0.36, 0.56, 0.71))
    if 0.74 <= v < 0.79:
        return 0.15 <= u <= 0.85
    if 0.81 <= v < 0.86:
        return 0.10 <= u <= 0.90
    return False


def icon(size: int, badge: bool = False) -> bytes:
    bg, fg = (31, 58, 95, 255), (255, 255, 255, 255)
    if badge:  # Android's status-bar badge: white on transparent
        return _png(size, size, lambda x, y: fg if _temple(x / size, y / size) else (0, 0, 0, 0))
    return _png(size, size, lambda x, y: fg if _temple(x / size, y / size) else bg)


ICONS: dict[str, bytes] = {}


def icon_bytes(name: str) -> bytes | None:
    if name not in ("ikon-192.png", "ikon-512.png", "badge.png"):
        return None
    if name not in ICONS:
        ICONS[name] = icon(96, badge=True) if name == "badge.png" else icon(int(name[5:8]))
    return ICONS[name]


def manifest(token: str) -> dict:
    base = f"/t/{token}/"
    return {
        "name": "Folketinget",
        "short_name": "Folketinget",
        "description": "Dine svar på Folketingets forslag — og hvem du er mest enig med",
        "lang": "da",
        "start_url": base,
        "scope": base,
        "id": base,
        "display": "standalone",
        "background_color": "#f4f1ea",
        "theme_color": "#1f3a5f",
        "icons": [
            {"src": f"{base}ikon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": f"{base}ikon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }  # fmt: skip


# --- HTTP ---------------------------------------------------------------------------


class Base(BaseHTTPRequestHandler):
    server_version = "folketing"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: ANN001, ANN002
        pass  # paths carry the token: never logged

    def send(self, code: int, body: bytes, ctype: str, cache: str = "no-store", extra=None):
        if (
            len(body) > 1024
            and "gzip" in (self.headers.get("Accept-Encoding") or "")
            and not ctype.startswith("image/")
        ):
            body = gzip.compress(body, 6)
            enc = True
        else:
            enc = False
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)
        if enc:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code: int = 200):
        self.send(
            code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8"
        )

    def nope(self, code: int = 404):
        self.send(code, b"Ikke fundet\n" if code == 404 else b"Nej\n", "text/plain; charset=utf-8")

    def body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n < 0 or n > MAX_BODY:
            return None
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None


class Public(Base):
    def route(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            return None, None, "health"
        m = re.fullmatch(r"/t/([^/]+)/(.*)", path)
        if not m or not TOKEN.fullmatch(m.group(1)):
            return None, None, None
        pid, p = person_for(m.group(1))
        if not p:
            return None, None, None
        return pid, p, m.group(2)

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        pid, p, rest = self.route()
        if rest == "health":
            return self.json({"ok": True})
        if p is None:
            return self.nope()
        token = p["token"]
        if rest in STATIC:
            fil, ctype = STATIC[rest]
            try:
                with open(os.path.join(WWW, fil), "rb") as f:
                    data = f.read()
            except OSError:
                return self.nope()
            extra = {"Service-Worker-Allowed": f"/t/{token}/"} if fil == "sw.js" else None
            return self.send(200, data, ctype, "no-cache", extra)
        if rest == "manifest.webmanifest":
            return self.send(
                200, json.dumps(manifest(token)).encode(), "application/manifest+json", "no-cache"
            )
        png = icon_bytes(rest)
        if png:
            return self.send(200, png, "image/png", "max-age=86400")
        if rest == "api/doc":
            with lock:
                p["sidst_set"] = now_iso()
            return self.json(doc_for(p))
        if rest == "api/tekst":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            sid = (q.get("id") or [""])[0]
            with lock:
                t = (p.get("tekster") or {}).get(sid)
            return self.json({"id": sid, "tekst": t}) if t else self.nope()
        if rest == "api/vapid":
            return self.json({"key": webpush.b64u(webpush.public_bytes(vapid_d))})
        return self.nope()

    def do_POST(self):  # noqa: N802
        pid, p, rest = self.route()
        if p is None or not (rest or "").startswith("api/"):
            return self.nope()
        b = self.body()
        if not isinstance(b, dict):
            return self.nope(400)
        what = rest[4:]
        if what == "svar":
            if brake(pid, "svar", 120, 600):
                return self.nope(429)
            sid, svar = str(b.get("sag", "")), str(b.get("svar", "")).upper()
            with lock:
                kendte = {str(r.get("id")) for r in (p.get("doc") or {}).get("alle") or []}
            if not SAG.fullmatch(sid) or svar not in SVAR or sid not in kendte:
                return self.nope(400)
            with lock:
                p.setdefault("svar", {})[sid] = {"svar": svar, "tid": now_iso()}
            save()
            poke_ha()
            return self.json(doc_for(p))
        if what == "abonner":
            if brake(pid, "abonner", 20, 3600):
                return self.nope(429)
            sub = b.get("sub") or {}
            ep = str(sub.get("endpoint", ""))
            if not webpush.allowed(ep):
                return self.nope(400)
            ua = str(self.headers.get("User-Agent", ""))[:160]
            gammel = str(b.get("gammel") or "")
            with lock:
                subs = [s for s in p.get("subs") or [] if s["endpoint"] not in (ep, gammel)]
                ny = len(subs) == len(p.get("subs") or [])
                subs.append({"endpoint": ep, "tid": now_iso(), "ua": ua})
                p["subs"] = subs[-MAX_SUBS:]
            save()
            if ny:
                log(f"{pid}: new device ({urllib.parse.urlsplit(ep).hostname})")
                poke_ha(1.0)
            return self.json({"ok": True, "enheder": len(p["subs"])})
        if what == "afmeld":
            ep = str(b.get("endpoint", ""))
            with lock:
                p["subs"] = [s for s in p.get("subs") or [] if s["endpoint"] != ep]
            save()
            poke_ha()
            return self.json({"ok": True, "enheder": len(p["subs"])})
        if what == "test":
            if brake(pid, "test", 3, 120):
                return self.nope(429)
            with lock:
                p["test_til"] = time.time() + 120
            return self.json(push_person(pid, "test"))
        return self.nope()


class Intern(Base):
    def ok(self) -> bool:
        k = self.headers.get("X-Noegle") or ""
        if NOEGLE and hmac.compare_digest(k, NOEGLE):
            return True
        self.nope(403)
        return False

    def status(self) -> dict:
        with lock:
            return {
                "public_url": PUBLIC_URL,
                "personer": {
                    pid: {
                        "svar": p.get("svar") or {},
                        "enheder": len(p.get("subs") or []),
                        "sidst_set": p.get("sidst_set"),
                        "sidst_push": p.get("sidst_push"),
                    }
                    for pid, p in state["personer"].items()
                },
            }

    def do_GET(self):  # noqa: N802
        if not self.ok():
            return None
        if urllib.parse.urlsplit(self.path).path == "/int/status":
            return self.json(self.status())
        return self.nope()

    def do_POST(self):  # noqa: N802
        if not self.ok():
            return None
        path = urllib.parse.urlsplit(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n) or b"{}") if 0 <= n <= 8 << 20 else None
        except (ValueError, UnicodeDecodeError):
            b = None
        if not isinstance(b, dict):
            return self.nope(400)
        if path == "/int/sync":
            with lock:
                for pid, x in (b.get("personer") or {}).items():
                    tok = str(x.get("token", ""))
                    if not re.fullmatch(r"[a-z0-9_]{1,40}", pid) or not TOKEN.fullmatch(tok):
                        continue
                    p = state["personer"].setdefault(pid, {})
                    p["token"] = tok
                    p["doc"] = x.get("doc") or {}
                    p["tekster"] = x.get("tekster") or {}
                    p["synk"] = now_iso()
            save()
            return self.json(self.status())
        if path == "/int/push":
            return self.json(push_person(str(b.get("id", "")), str(b.get("grund", ""))[:20]))
        return self.nope()


def serve(cls, port: int) -> None:
    srv = ThreadingHTTPServer(("0.0.0.0", port), cls)
    srv.daemon_threads = True
    srv.serve_forever()


def main() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    load()
    if not NOEGLE:
        log("intern_noegle is empty: Home Assistant cannot sync (scripts/folketing_ude_keys.py)")
    log(f"public {PUBLIC_URL or '(no Funnel)'}; {len(state['personer'])} person(s)")
    threading.Thread(target=serve, args=(Intern, INTERN_PORT), daemon=True).start()
    serve(Public, PORT)


if __name__ == "__main__":
    main()
