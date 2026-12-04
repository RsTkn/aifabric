"""Outgoing email for access requests and set-password links, through an SMTP relay (no login).

Settings come from the environment (the systemd unit loads them from /etc/aifabric.env) or `serve` flags:
  AIFABRIC_SMTP_HOST    relay host, e.g. relay.supermicro.com (unset = email off; links show on the admin page)
  AIFABRIC_SMTP_PORT    default 25
  AIFABRIC_SMTP_TLS     "starttls" to upgrade the connection when the relay offers it (default: try, never require)
  AIFABRIC_MAIL_FROM    From address, e.g. "AI Fabric Designer <owner@example.com>"
  AIFABRIC_ADMIN_EMAIL  where new access requests are announced (comma-separated for several)
  AIFABRIC_PUBLIC_URL   base URL used in links, e.g. http://us-d-hwsonic130.example.com
  AIFABRIC_EMAIL_DOMAINS  domains allowed to request access, comma-separated (empty = any)
"""
from __future__ import annotations

import os
import smtplib
import sys
import threading
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import List


def _clean(s) -> str:
    """One line of text for a header or body field (no CR/LF injection)."""
    return " ".join(str(s or "").split())


class MailConfig:
    def __init__(self, host=None, port=None, sender=None, admin=None, public_url=None, domains=None, tls=None):
        env = os.environ.get
        self.host = host if host is not None else (env("AIFABRIC_SMTP_HOST") or "")
        self.port = int(port or env("AIFABRIC_SMTP_PORT") or 25)
        self.tls = (tls or env("AIFABRIC_SMTP_TLS") or "auto").lower()
        self.sender = sender or env("AIFABRIC_MAIL_FROM") or ""
        admin = admin if admin is not None else (env("AIFABRIC_ADMIN_EMAIL") or "")
        self.admins = [a.strip() for a in admin.split(",") if a.strip()]
        if not self.sender and self.admins:
            self.sender = "AI Fabric Designer <%s>" % self.admins[0]
        self.public_url = (public_url or env("AIFABRIC_PUBLIC_URL") or "").rstrip("/")
        doms = domains if domains is not None else (env("AIFABRIC_EMAIL_DOMAINS") or "")
        self.domains = [d.strip().lower().lstrip("@") for d in doms.split(",") if d.strip()]

    @property
    def enabled(self) -> bool:
        return bool(self.host and self.sender)

    def domain_ok(self, email: str) -> bool:
        return not self.domains or email.rsplit("@", 1)[-1].lower() in self.domains


class Mailer:
    def __init__(self, cfg: MailConfig):
        self.cfg = cfg
        self.sent = []          # (to, subject) of the last messages, for the admin page / tests
        self.errors = []

    def build(self, to: List[str], subject: str, text: str) -> EmailMessage:
        m = EmailMessage()
        m["From"] = self.cfg.sender
        m["To"] = ", ".join(to)
        m["Subject"] = _clean(subject)
        m["Date"] = formatdate(localtime=True)
        m["Message-ID"] = make_msgid(domain=(self.cfg.sender.rsplit("@", 1)[-1].strip("> ") or None))
        m["Auto-Submitted"] = "auto-generated"
        m.set_content(text)
        return m

    def send_now(self, to: List[str], subject: str, text: str) -> None:
        """Send synchronously; raises on failure (used by `aifabric mail-test`)."""
        if not self.cfg.enabled:
            raise RuntimeError("email is not configured (set AIFABRIC_SMTP_HOST and AIFABRIC_MAIL_FROM)")
        msg = self.build(to, subject, text)
        with smtplib.SMTP(self.cfg.host, self.cfg.port, timeout=60) as s:
            s.ehlo()
            if self.cfg.tls == "starttls" or (self.cfg.tls == "auto" and s.has_extn("starttls")):
                try:
                    s.starttls()
                    s.ehlo()
                except (smtplib.SMTPException, OSError):
                    if self.cfg.tls == "starttls":
                        raise
            s.send_message(msg)
        self.sent.append((list(to), msg["Subject"]))

    def send(self, to: List[str], subject: str, text: str) -> bool:
        """Queue a message on a background thread. False when email is off."""
        to = [t for t in to if t]
        if not self.cfg.enabled or not to:
            return False

        def run():
            try:
                self.send_now(to, subject, text)
            except Exception as e:                  # relay down / rejected: log, the admin page has the link
                self.errors.append((list(to), subject, str(e)))
                print("mail to %s failed: %s" % (", ".join(to), e), file=sys.stderr, flush=True)
        threading.Thread(target=run, daemon=True).start()
        return True

    # ---- messages -----------------------------------------------------------------------------
    def link(self, path: str) -> str:
        return (self.cfg.public_url or "") + path

    def request_received(self, req: dict, rid: str) -> bool:
        body = ("New access request for AI Fabric Designer\n\n"
                "Name:   %s\nEmail:  %s\nTeam:   %s\nReason: %s\nFrom:   %s\n\n"
                "Approve or reject it here:\n%s\n" % (
                    _clean(req["name"]), _clean(req["email"]), _clean(req.get("team")) or "-",
                    _clean(req.get("reason")) or "-", _clean(req.get("ip")), self.link("/admin.html#req-" + rid)))
        return self.send(self.cfg.admins, "Access request: %s (%s)" % (req["name"], req["email"]), body)

    def welcome(self, name: str, email: str, username: str, token: str, hours: int) -> bool:
        body = ("Hi %s,\n\nYour access to AI Fabric Designer has been approved.\n\n"
                "Username: %s\n\nSet your password with this link (valid for %d hours, works once):\n%s\n\n"
                "Then sign in at %s\n" % (_clean(name), username, hours,
                                          self.link("/set-password.html#" + token), self.link("/login")))
        return self.send([email], "Your AI Fabric Designer access", body)

    def reset(self, name: str, email: str, username: str, token: str, hours: int) -> bool:
        body = ("Hi %s,\n\nSomeone (hopefully you) asked to reset the password for %s on AI Fabric Designer.\n\n"
                "Choose a new password with this link (valid for %d hours, works once):\n%s\n\n"
                "If you did not ask for this, ignore this email; your password stays the same.\n" % (
                    _clean(name), username, hours, self.link("/set-password.html#" + token)))
        return self.send([email], "Reset your AI Fabric Designer password", body)

    def rejected(self, name: str, email: str, note: str) -> bool:
        body = ("Hi %s,\n\nYour request for access to AI Fabric Designer was not approved.%s\n\n"
                "Reply to this email if you have questions.\n" % (
                    _clean(name), ("\n\nNote: " + _clean(note)) if note else ""))
        return self.send([email], "Your AI Fabric Designer access request", body)


def mailer_from_env(**overrides) -> Mailer:
    return Mailer(MailConfig(**overrides))
