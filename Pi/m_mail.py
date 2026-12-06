#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gmail notification for approved ideas, with a bounded retry queue.

Credentials come only from the local environment file loaded by systemd.
Logs contain an idea id, a status word, and an exception class name only:
never an idea body, an email address, or a password.
"""
import datetime as _dt
import os
import smtplib
import sys
from email.message import EmailMessage

from m_store import utc_now

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT = 15
MAX_ATTEMPTS = 5
BACKOFF_MINUTES = (1, 5, 15, 30, 60)
_HEADER_CHARS = frozenset("-_.@+")


def credentials():
    """Read mail settings from the process environment."""
    return (os.environ.get("GMAIL_USER", "").strip(),
            os.environ.get("GMAIL_APP_PASSWORD", "").strip(),
            os.environ.get("IDEA_MAIL_TO", "cheneywong@gmail.com").strip())


def _safe_header(value):
    """Keep header values single-line and ASCII even if input is hostile."""
    text = str(value or "")
    return "".join(ch for ch in text
                   if ch.isascii() and (ch.isalnum() or ch in _HEADER_CHARS))[:200]


def _log(status, idea_id, exc=None):
    """Emit one compact, content-free line."""
    detail = "" if exc is None else " error=%s" % type(exc).__name__
    sys.stderr.write("[m-mail] id=%s status=%s%s\n"
                     % (_safe_header(idea_id), status, detail))


def _body(rec):
    """Build the plain-text notification body."""
    return "\n".join((
        "Status: %s/%s" % (rec.get("verdict", ""), rec.get("reason_code", "")),
        "Submitted: %s" % rec.get("ts", ""),
        "Idea: %s" % rec.get("text", ""),
        "Email(not published): %s" % (rec.get("mail") or "(none)"),
        "AI reason: %s" % rec.get("reason_code", ""),
        "--",
        "idea id: %s" % rec.get("id", ""),
    ))


def _next_ts(attempts):
    """Return the ISO8601 time at which attempt number `attempts` may run."""
    minutes = BACKOFF_MINUTES[min(max(attempts, 1), len(BACKOFF_MINUTES)) - 1]
    when = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(minutes=minutes)
    return when.isoformat(timespec="seconds").replace("+00:00", "Z")


class Mailer:
    """Send approved ideas and persist failed sends for later retry."""

    def __init__(self, store, user=None, auth=None, recipient=None):
        """Bind a store and optional explicit credentials (tests use these)."""
        self.store = store
        if user is None and auth is None:
            defaults = credentials()
        else:
            defaults = (user, auth, recipient)
        self.user = _safe_header(defaults[0])
        self._auth = str(defaults[1] or "")
        self.recipient = _safe_header(defaults[2])

    def configured(self):
        """Return True when SMTP credentials are present for direct delivery."""
        return bool(self.user and self._auth and self.recipient)

    def _message(self, rec):
        """Compose an EmailMessage; user text never appears in a header."""
        msg = EmailMessage()
        msg["Subject"] = "[idea] " + _safe_header(rec.get("id", ""))
        msg["From"] = self.user
        msg["To"] = self.recipient
        msg.set_content(_body(rec))
        return msg

    def _send_once(self, rec):
        """Attempt one SMTP delivery, returning True on success."""
        if not (self.user and self._auth and self.recipient):
            _log("skipped", rec.get("id", ""))
            return False
        try:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT,
                                  timeout=SMTP_TIMEOUT) as smtp:
                smtp.login(self.user, self._auth)
                smtp.send_message(self._message(rec))
        except Exception as exc:
            _log("failed", rec.get("id", ""), exc)
            return False
        _log("sent", rec.get("id", ""))
        return True

    def _remember(self, rec):
        """Queue a failed send with exponential backoff, at most five tries."""
        idea_id = str(rec.get("id", ""))
        attempts = int(rec.get("attempts", 0) or 0) + 1
        if attempts > MAX_ATTEMPTS:
            self.store.remove_retry(idea_id)
            _log("dropped", idea_id)
            return
        retry = dict(rec)
        retry["attempts"] = attempts
        retry["next_ts"] = _next_ts(attempts)
        self.store.upsert_retry(retry)
        _log("queued", idea_id)

    def send(self, rec):
        """Send one approved idea; failures go to the retry queue."""
        if self._send_once(rec):
            self.store.mark_mailed(str(rec.get("id", "")), utc_now())
            self.store.remove_retry(str(rec.get("id", "")))
            return True
        self._remember(rec)
        return False

    def retry_pending(self):
        """Process due retries and return the number delivered."""
        now = utc_now()
        delivered = 0
        for rec in self.store.retry_records():
            idea_id = str(rec.get("id", ""))
            attempts = int(rec.get("attempts", 0) or 0)
            if attempts > MAX_ATTEMPTS:
                self.store.remove_retry(idea_id)
                _log("dropped", idea_id)
                continue
            if str(rec.get("next_ts", "")) > now:
                continue
            if self._send_once(rec):
                self.store.remove_retry(idea_id)
                self.store.mark_mailed(idea_id, utc_now())
                delivered += 1
            else:
                self._remember(rec)
        return delivered
