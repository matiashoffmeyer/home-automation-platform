"""Web Push without a payload, signed with VAPID, in the standard library only.

A push with no body needs no payload encryption (RFC 8291), only the VAPID
header (RFC 8292): a JWT signed with ES256 (ECDSA on P-256 with SHA-256). The
service worker then fetches what to show from this server. So the only crypto is
P-256 scalar multiplication and ECDSA signing, written out below. The nonce is
deterministic (RFC 6979), so the RFC's own test vectors check the code exactly
(test_webpush.py). The container needs no extra package for it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

# NIST P-256 (secp256r1)
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
)

# Push services a browser hands out endpoints on. Anything else is refused, so a
# token holder cannot make this server POST to an address of their choosing.
PUSH_HOSTS = (
    "fcm.googleapis.com",  # Chrome, Edge on Android, Samsung Internet, Opera
    "push.apple.com",  # Safari and home-screen web apps on iOS 16.4+ (web.push.apple.com)
    "push.services.mozilla.com",  # Firefox (updates.push.services.mozilla.com)
    "notify.windows.com",  # Edge on Windows (wns2-*.notify.windows.com)
)


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0]:
        if (p[1] + q[1]) % P == 0:
            return None
        m = (3 * p[0] * p[0] + A) * pow(2 * p[1], -1, P) % P
    else:
        m = (q[1] - p[1]) * pow(q[0] - p[0], -1, P) % P
    x = (m * m - p[0] - q[0]) % P
    return x, (m * (p[0] - x) - p[1]) % P


def mul(k: int, pt=G):
    r = None
    while k:
        if k & 1:
            r = _add(r, pt)
        pt = _add(pt, pt)
        k >>= 1
    return r


def on_curve(pt) -> bool:
    x, y = pt
    return (y * y - (x * x * x + A * x + B)) % P == 0


def public_bytes(d: int) -> bytes:
    """The uncompressed point 04||X||Y: the browser's applicationServerKey."""
    x, y = mul(d)
    return b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")


def new_key() -> int:
    return secrets.randbelow(N - 1) + 1


def _nonce(d: int, h1: bytes) -> int:
    """RFC 6979 section 3.2 for P-256 + SHA-256 (qlen = hlen = 256)."""
    x = d.to_bytes(32, "big")
    h = (int.from_bytes(h1, "big") % N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        t = int.from_bytes(v, "big")
        if 1 <= t < N:
            return t
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign(d: int, msg: bytes) -> tuple[int, int]:
    h1 = hashlib.sha256(msg).digest()
    z = int.from_bytes(h1, "big")
    k = _nonce(d, h1)
    r = mul(k)[0] % N
    s = pow(k, -1, N) * (z + r * d) % N
    if r == 0 or s == 0:  # astronomically unlikely; RFC 6979 would take the next k
        raise ValueError("degenerate signature")
    return r, s


def verify(pub, msg: bytes, r: int, s: int) -> bool:
    if not (1 <= r < N and 1 <= s < N) or not on_curve(pub):
        return False
    z = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, -1, N)
    pt = _add(mul(z * w % N), mul(r * w % N, pub))
    return pt is not None and pt[0] % N == r


def jwt(d: int, aud: str, sub: str, ttl: int = 12 * 3600) -> str:
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(
        json.dumps(
            {"aud": aud, "exp": int(time.time()) + ttl, "sub": sub}, separators=(",", ":")
        ).encode()
    )
    r, s = sign(d, f"{head}.{body}".encode())
    return f"{head}.{body}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def allowed(endpoint: str) -> bool:
    try:
        u = urllib.parse.urlsplit(endpoint)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return (
        u.scheme == "https"
        and not u.username
        and not u.password
        and u.port in (None, 443)
        and len(endpoint) <= 1024
        and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):  # noqa: ANN002, ANN003
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def send(endpoint: str, d: int, sub: str, ttl: int = 2 * 86400, topic: str = "") -> int:
    """POST an empty push. Returns the HTTP status: 201 accepted, 404/410 gone."""
    if not allowed(endpoint):
        return 0
    u = urllib.parse.urlsplit(endpoint)
    aud = f"{u.scheme}://{u.netloc}"
    headers = {
        "TTL": str(ttl),
        "Urgency": "normal",
        "Authorization": f"vapid t={jwt(d, aud, sub)}, k={b64u(public_bytes(d))}",
        "Content-Length": "0",
    }
    if topic:
        headers["Topic"] = topic[:32]
    req = urllib.request.Request(endpoint, data=b"", method="POST", headers=headers)
    try:
        with _opener.open(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError, TimeoutError):
        return -1
