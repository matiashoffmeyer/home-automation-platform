"""python3 -m unittest addons/folketing/test_webpush.py (run from the add-on folder)."""

import base64
import json
import unittest

import webpush as w

# RFC 6979 appendix A.2.5: ECDSA, 256 bits (prime field), SHA-256.
X = 0xC9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721
UX = 0x60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6
UY = 0x7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299
VECTORS = {
    b"sample": (
        0xEFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716,
        0xF7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8,
    ),
    b"test": (
        0xF1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367,
        0x019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083,
    ),
}


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Curve(unittest.TestCase):
    def test_public_key(self):
        self.assertEqual(w.mul(X), (UX, UY))
        self.assertTrue(w.on_curve((UX, UY)))

    def test_order(self):
        self.assertIsNone(w.mul(w.N))

    def test_rfc6979_vectors(self):
        for msg, (r, s) in VECTORS.items():
            self.assertEqual(w.sign(X, msg), (r, s), msg)
            self.assertTrue(w.verify((UX, UY), msg, r, s))

    def test_verify_rejects(self):
        r, s = VECTORS[b"sample"]
        self.assertFalse(w.verify((UX, UY), b"samplf", r, s))
        self.assertFalse(w.verify((UX, UY), b"sample", r, s ^ 1))

    def test_jwt(self):
        d = w.new_key()
        t = w.jwt(d, "https://fcm.googleapis.com", "https://example.invalid")
        head, body, sig = t.split(".")
        self.assertEqual(json.loads(unb64(head)), {"typ": "JWT", "alg": "ES256"})
        self.assertEqual(json.loads(unb64(body))["aud"], "https://fcm.googleapis.com")
        raw = unb64(sig)
        self.assertEqual(len(raw), 64)
        r, s = int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")
        self.assertTrue(w.verify(w.mul(d), f"{head}.{body}".encode(), r, s))
        pub = w.public_bytes(d)
        self.assertEqual((len(pub), pub[0]), (65, 4))


class Endpoints(unittest.TestCase):
    def test_allowed(self):
        for e in (
            "https://fcm.googleapis.com/fcm/send/abc:def",
            "https://web.push.apple.com/QGxyz",
            "https://updates.push.services.mozilla.com/wpush/v2/gAAA",
            "https://wns2-par02p.notify.windows.com/w/?token=x",
        ):
            self.assertTrue(w.allowed(e), e)

    def test_refused(self):
        for e in (
            "http://fcm.googleapis.com/fcm/send/x",
            "https://fcm.googleapis.com.evil.example/x",
            "https://evilfcm.googleapis.com.example/x",
            "https://user:@fcm.googleapis.com/x",
            "https://fcm.googleapis.com:8443/x",
            "https://supervisor/addons",
            "https://homeassistant:8123/api",
            "file:///etc/passwd",
            "",
        ):
            self.assertFalse(w.allowed(e), e)
        self.assertEqual(w.send("https://supervisor/x", 1, "https://x.invalid"), 0)


if __name__ == "__main__":
    unittest.main()
