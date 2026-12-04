"""Login for the web UI: a local user file with PBKDF2 password hashes, roles, one-time set-password links,
access requests and in-memory sessions.

Users live in a JSON file (default ``users.local.json`` next to the package, override with
``--users`` or ``AIFABRIC_USERS``); access requests in ``requests.local.json`` beside it. Both are git-ignored.
Manage users with ``python -m aifabric user ...`` or the admin page. Sessions are random tokens held in memory,
so restarting the server signs everyone out.

User record: {"hash", "display", "email", "role": "admin"|"user", "disabled", "created", "token"}.
Users created before roles existed (no "role") are admins: they could only be added from the server's CLI.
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
ROLES = ("admin", "user")
WELCOME_TTL = 72 * 3600          # set-password link in the approval email
RESET_TTL = 2 * 3600             # "forgot password" link

_FILE_LOCK = threading.RLock()   # one writer at a time for the JSON files (threaded server)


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
    except (ValueError, TypeError, AttributeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# a hash to check against when the user does not exist, so timing does not reveal valid names
_DUMMY = hash_password(secrets.token_hex(8))


class _JsonFile:
    key = ""

    def __init__(self, path: str):
        self.path = path

    def load(self) -> dict:
        with _FILE_LOCK:
            if not os.path.isfile(self.path):
                return {}
            with open(self.path) as fh:
                return json.load(fh).get(self.key, {})

    def save(self, data: dict) -> None:
        with _FILE_LOCK:
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump({self.key: data}, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.path)

    def update(self, fn):
        """Load, let fn change the dict in place, save; returns fn's result."""
        with _FILE_LOCK:
            data = self.load()
            out = fn(data)
            self.save(data)
            return out


class UserStore(_JsonFile):
    key = "users"

    def __init__(self, path: str = DEFAULT_USERS_FILE):
        super().__init__(path)

    @staticmethod
    def role_of(u: dict) -> str:
        return u.get("role") or "admin"

    def resolve(self, name: str, users: dict = None):
        """User name for a login name or an email address (case-insensitive), else None."""
        users = self.load() if users is None else users
        if name in users:
            return name
        low = name.strip().lower()
        for n, u in users.items():
            if n.lower() == low or (u.get("email") or "").lower() == low:
                return n
        return None

    def set_password(self, name: str, password: str, display: str = None, role: str = None,
                     email: str = None) -> None:
        if len(password) < MIN_PASSWORD:
            raise ValueError("password must be at least %d characters" % MIN_PASSWORD)

        def fn(users):
            entry = users.get(name, {"created": int(time.time())})
            entry["hash"] = hash_password(password)
            entry.pop("token", None)
            for k, v in (("display", display), ("role", role), ("email", email)):
                if v is not None:
                    entry[k] = v
            users[name] = entry
        self.update(fn)

    def create(self, name: str, display: str, email: str, role: str = "user") -> None:
        """A user who cannot sign in until they set a password through a link."""
        def fn(users):
            entry = users.get(name, {"created": int(time.time())})
            entry.update({"display": display, "email": email, "role": entry.get("role") or role})
            entry.pop("disabled", None)
            users[name] = entry
        self.update(fn)

    def patch(self, name: str, **fields) -> bool:
        def fn(users):
            if name not in users:
                return False
            for k, v in fields.items():
                if v is None:
                    users[name].pop(k, None)
                else:
                    users[name][k] = v
            return True
        return self.update(fn)

    def delete(self, name: str) -> bool:
        def fn(users):
            return users.pop(name, None) is not None
        return self.update(fn)

    def check(self, name: str, password: str):
        """Return (user name, record) on a correct password for an enabled user, else None."""
        users = self.load()
        n = self.resolve(name, users)
        u = users.get(n) if n else None
        stored = (u or {}).get("hash")
        ok = verify_password(password, stored or _DUMMY)
        if u and stored and ok and not u.get("disabled"):
            return n, u
        return None

    # ---- one-time set-password links ------------------------------------------------------
    def issue_token(self, name: str, ttl: int, purpose: str) -> str:
        token = secrets.token_urlsafe(32)
        if not self.patch(name, token={"hash": _token_hash(token), "expires": int(time.time() + ttl),
                                       "purpose": purpose}):
            raise KeyError(name)
        return token

    def token_user(self, token: str):
        """(name, record) for a live token, else None."""
        if not token:
            return None
        h = _token_hash(token)
        now = time.time()
        for n, u in self.load().items():
            t = u.get("token") or {}
            if t.get("hash") and hmac.compare_digest(t["hash"], h) and t.get("expires", 0) > now \
                    and not u.get("disabled"):
                return n, u
        return None

    def consume_token(self, token: str, password: str):
        """Set the password for a live token (single use); returns the user name or None."""
        if len(password) < MIN_PASSWORD:
            raise ValueError("Use at least %d characters." % MIN_PASSWORD)
        with _FILE_LOCK:
            hit = self.token_user(token)
            if not hit:
                return None
            self.set_password(hit[0], password)      # also removes the token
            return hit[0]


class RequestStore(_JsonFile):
    """Access requests: id -> {name, email, team, reason, ip, created, status, decided_by, decided_at}."""
    key = "requests"

    def __init__(self, path: str = None):
        super().__init__(path or os.path.join(os.path.dirname(DEFAULT_USERS_FILE), "requests.local.json"))

    def add(self, name: str, email: str, team: str, reason: str, ip: str):
        """Returns (id, created_new). A second request from an email with one pending reuses it."""
        def fn(reqs):
            for rid, r in reqs.items():
                if r["email"] == email and r["status"] == "pending":
                    r.update({"name": name, "team": team, "reason": reason, "updated": int(time.time())})
                    return rid, False
            rid = secrets.token_hex(6)
            reqs[rid] = {"name": name, "email": email, "team": team, "reason": reason, "ip": ip,
                         "created": int(time.time()), "status": "pending"}
            return rid, True
        return self.update(fn)

    def decide(self, rid: str, status: str, by: str):
        def fn(reqs):
            r = reqs.get(rid)
            if not r or r["status"] != "pending":
                return None
            r.update({"status": status, "decided_by": by, "decided_at": int(time.time())})
            return dict(r)
        return self.update(fn)


class Throttle:
    """At most `limit` events per key in `window` seconds (in memory)."""

    def __init__(self, limit: int, window: int):
        self.limit, self.window = limit, window
        self.hits = {}
        self.lock = threading.Lock()

    def allow(self, key) -> bool:
        now = time.time()
        with self.lock:
            q = [t for t in self.hits.get(key, []) if t > now - self.window]
            ok = len(q) < self.limit
            if ok:
                q.append(now)
            self.hits[key] = q
            return ok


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

    def start_session(self, user: str, remember: bool = False):
        ttl = REMEMBER_TTL if remember else SESSION_TTL
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions[token] = {"user": user, "expires": time.time() + ttl, "ttl": ttl}
        return token, ttl

    def login(self, user: str, password: str, ip: str, remember: bool = False):
        """Return (token, ttl, user name, record) or raise PermissionError(message)."""
        key = user.strip().lower()
        wait = self.locked_for(key, ip)
        if wait:
            raise PermissionError("Too many failed attempts. Try again in %d min." % max(1, (wait + 59) // 60))
        hit = self.store.check(user, password)
        if not hit:
            with self.lock:
                f = self.fails.setdefault((key, ip), [0, time.time()])
                f[0] += 1
            raise PermissionError("Incorrect username or password.")
        with self.lock:
            self.fails.pop((key, ip), None)
        token, ttl = self.start_session(hit[0], remember)
        return token, ttl, hit[0], hit[1]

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
