"""Login for the web UI: a local user file with PBKDF2 password hashes and in-memory sessions.

Users live in a JSON file (default ``users.local.json`` next to the package, override with
``--users`` or ``AIFABRIC_USERS``). It is git-ignored; manage it with ``python -m aifabric user ...``.
Sessions are random tokens held in memory, so restarting the server signs everyone out.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_USERS_FILE = os.environ.get("AIFABRIC_USERS") or os.path.join(ROOT, "users.local.json")

ITERATIONS = 260000
SESSION_TTL = 12 * 3600          # seconds a session stays valid without activity
REMEMBER_TTL = 30 * 24 * 3600    # "keep me signed in"
MAX_FAILS = 5                    # failed logins per user+IP before a lockout
LOCKOUT = 300                    # seconds
COOKIE = "aifabric_session"
MIN_PASSWORD = 8


def hash_password(password: str, salt: bytes = None, iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (iterations, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iters))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


# a hash to check against when the user does not exist, so timing does not reveal valid names
_DUMMY = hash_password(secrets.token_hex(8))


class UserStore:
    def __init__(self, path: str = DEFAULT_USERS_FILE):
        self.path = path

    def load(self) -> dict:
        if not os.path.isfile(self.path):
            return {}
        with open(self.path) as fh:
            return json.load(fh).get("users", {})

    def save(self, users: dict) -> None:
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"users": users}, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    def set_password(self, name: str, password: str, display: str = None) -> None:
        if len(password) < MIN_PASSWORD:
            raise ValueError("password must be at least %d characters" % MIN_PASSWORD)
        users = self.load()
        entry = users.get(name, {"created": int(time.time())})
        entry["hash"] = hash_password(password)
        if display is not None:
            entry["display"] = display
        users[name] = entry
        self.save(users)

    def delete(self, name: str) -> bool:
        users = self.load()
        if name not in users:
            return False
        del users[name]
        self.save(users)
        return True

    def check(self, name: str, password: str):
        """Return the user's record on a correct password, else None."""
        u = self.load().get(name)
        ok = verify_password(password, u["hash"] if u else _DUMMY)
        return u if (u and ok) else None


class Auth:
    def __init__(self, store: UserStore):
        self.store = store
        self.sessions = {}          # token -> {"user", "expires", "ttl"}
        self.fails = {}             # (user, ip) -> [count, first_fail_time]
        self.lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.store.load())

    def locked_for(self, user: str, ip: str) -> int:
        with self.lock:
            f = self.fails.get((user, ip))
            if not f or f[0] < MAX_FAILS:
                return 0
            left = int(f[1] + LOCKOUT - time.time())
            if left <= 0:
                del self.fails[(user, ip)]
                return 0
            return left

    def login(self, user: str, password: str, ip: str, remember: bool = False):
        """Return (token, ttl, record) or raises PermissionError(message)."""
        wait = self.locked_for(user, ip)
        if wait:
            raise PermissionError("Too many failed attempts. Try again in %d min." % max(1, (wait + 59) // 60))
        rec = self.store.check(user, password)
        with self.lock:
            if not rec:
                f = self.fails.setdefault((user, ip), [0, time.time()])
                f[0] += 1
                raise PermissionError("Incorrect username or password.")
            self.fails.pop((user, ip), None)
            ttl = REMEMBER_TTL if remember else SESSION_TTL
            token = secrets.token_urlsafe(32)
            self.sessions[token] = {"user": user, "expires": time.time() + ttl, "ttl": ttl}
            return token, ttl, rec

    def user_for(self, token: str):
        if not token:
            return None
        with self.lock:
            s = self.sessions.get(token)
            if not s:
                return None
            now = time.time()
            if s["expires"] < now:
                del self.sessions[token]
                return None
            s["expires"] = now + s["ttl"]  # sliding expiry
            return s["user"]

    def logout(self, token: str) -> None:
        with self.lock:
            self.sessions.pop(token, None)

    def drop_user(self, user: str) -> None:
        with self.lock:
            for t in [t for t, s in self.sessions.items() if s["user"] == user]:
                del self.sessions[t]
