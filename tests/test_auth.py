import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from aifabric import auth
from aifabric.auth import Auth, UserStore, hash_password, verify_password
from aifabric.server import Handler


class PasswordTest(unittest.TestCase):
    def test_hash_roundtrip(self):
        h = hash_password("correct horse", iterations=1000)
        self.assertTrue(verify_password("correct horse", h))
        self.assertFalse(verify_password("wrong", h))
        self.assertFalse(verify_password("x", "garbage"))

    def test_short_password_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                UserStore(os.path.join(d, "u.json")).set_password("a", "short")


class ServerAuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = UserStore(os.path.join(self.tmp.name, "users.json"))
        Handler.auth = Auth(self.store)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, cookie=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        if cookie:
            h["Cookie"] = cookie
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def login(self, user="alice", pw="s3cret-pass", **kw):
        r, data = self.req("POST", "/api/login", {"username": user, "password": pw}, **kw)
        ck = (r.getheader("Set-Cookie") or "").split(";")[0]
        return r, json.loads(data), ck

    def test_open_without_users(self):
        r, _ = self.req("GET", "/")
        self.assertEqual(r.status, 200)
        r, data = self.req("GET", "/api/session")
        self.assertFalse(json.loads(data)["auth"])

    def test_login_flow(self):
        self.store.set_password("alice", "s3cret-pass", "Alice A")
        r, _ = self.req("GET", "/")
        self.assertEqual(r.status, 302)
        self.assertTrue(r.getheader("Location").startswith("/login"))
        self.assertEqual(self.req("GET", "/api/catalog")[0].status, 401)
        self.assertEqual(self.req("POST", "/api/design", {})[0].status, 401)
        self.assertEqual(self.req("GET", "/login")[0].status, 200)
        self.assertEqual(self.req("GET", "/login.js")[0].status, 200)

        r, data, _ = self.login(pw="nope-nope")
        self.assertEqual(r.status, 401)
        self.assertIn("Incorrect", data["error"])

        r, data, ck = self.login()
        self.assertEqual(r.status, 200)
        self.assertEqual(data["display"], "Alice A")
        self.assertIn("HttpOnly", r.getheader("Set-Cookie"))
        self.assertIn("SameSite=Strict", r.getheader("Set-Cookie"))
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck)[0].status, 200)
        self.assertEqual(self.req("GET", "/login", cookie=ck)[0].status, 302)
        r, data = self.req("GET", "/api/session", cookie=ck)
        self.assertEqual(json.loads(data)["user"], "alice")

        self.assertEqual(self.req("POST", "/api/logout", cookie=ck)[0].status, 200)
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck)[0].status, 401)

    def test_deleted_user_loses_session(self):
        self.store.set_password("alice", "s3cret-pass")
        self.store.set_password("bob", "s3cret-pass")
        _, _, ck = self.login()
        self.store.delete("alice")
        self.assertEqual(self.req("GET", "/api/catalog", cookie=ck)[0].status, 401)

    def test_lockout(self):
        self.store.set_password("alice", "s3cret-pass")
        for _ in range(auth.MAX_FAILS):
            self.login(pw="wrong-wrong")
        r, data, _ = self.login()          # right password, but locked out
        self.assertEqual(r.status, 401)
        self.assertIn("Too many", data["error"])

    def test_lockout_is_per_client_behind_proxy(self):
        self.store.set_password("alice", "s3cret-pass")
        for _ in range(auth.MAX_FAILS):
            self.login(pw="wrong-wrong", headers={"X-Real-IP": "10.9.9.9"})
        r, data, _ = self.login(headers={"X-Real-IP": "10.9.9.9"})
        self.assertIn("Too many", data["error"])
        r, _, _ = self.login(headers={"X-Real-IP": "10.1.1.1"})      # another user of the same account
        self.assertEqual(r.status, 200)

    def test_cross_origin_post_refused(self):
        self.store.set_password("alice", "s3cret-pass")
        r, _, _ = self.login(headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)


if __name__ == "__main__":
    unittest.main()
