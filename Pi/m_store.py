#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idea storage for the m.moreaix.com landing page.

All live state is a group of JSONL files on tmpfs.  Every mutation reads the
whole file, validates each record, and swaps a fully written temporary file in
with os.replace(), so a crash can never leave a half written line behind.  The
only durable copy is the daily snapshot written by m_backup.py.
"""
import datetime as _dt
import json
import os
import secrets
import tempfile
import threading

DEFAULT_ROOT = "/dev/shm/rss-hub/m-landing"
PENDING_FILE = "pending.jsonl"
APPROVED_FILE = "ideas.jsonl"
RETRY_FILE = "mail_retry.jsonl"
MAX_PENDING = 100
MAX_APPROVED = 200
LATEST_LIMIT = 5
FIELDS = ("v", "id", "ts", "text", "verdict", "reason_code",
          "channel", "model", "mail", "mail_ts")


def utc_now():
    """Return the current instant as an ISO8601 UTC string."""
    stamp = _dt.datetime.now(_dt.timezone.utc)
    return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def make_id(now=None):
    """Build an id like 20261206T204500Z-4f3a9c."""
    stamp = (now or utc_now())[:19].replace("-", "").replace(":", "")
    return "%sZ-%s" % (stamp, secrets.token_hex(3))


def _valid(rec):
    """Reject malformed or incomplete records; bad lines are skipped on load."""
    if not isinstance(rec, dict) or rec.get("v") != 1:
        return False
    if not all(isinstance(rec.get(key), str) for key in FIELDS if key != "v"):
        return False
    return bool(rec.get("id")) and bool(rec.get("text"))


def _cap(name):
    """Return the record cap for a JSONL file name."""
    if name == PENDING_FILE:
        return MAX_PENDING
    return MAX_APPROVED


def _write_path(path, records, cap):
    """Atomically write records to path, keeping only the newest `cap` rows."""
    parent = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for rec in records[-cap:]:
                line = json.dumps(rec, ensure_ascii=False, sort_keys=True)
                handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class IdeaStore:
    """Thread-safe JSONL store with pending, approved, and retry queues."""

    def __init__(self, root=DEFAULT_ROOT):
        """Create the store directory with owner-only permissions."""
        self.root = os.path.abspath(root)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        self._lock = threading.RLock()

    def path(self, name):
        """Return the absolute path of one managed JSONL file."""
        return os.path.join(self.root, name)

    def load(self, name):
        """Load valid records, silently skipping broken or unreadable lines."""
        try:
            with open(self.path(name), "r", encoding="utf-8") as handle:
                lines = handle.readlines()
        except OSError:
            return []
        records = []
        for line in lines:
            try:
                rec = json.loads(line)
            except (TypeError, ValueError):
                continue
            if _valid(rec):
                records.append(rec)
        return records

    def _write(self, name, records):
        """Write one managed file under the instance lock."""
        with self._lock:
            _write_path(self.path(name), records, _cap(name))

    def add_pending(self, rec):
        """Append a new unconfirmed idea; never published by GET /api/ideas."""
        if not _valid(rec):
            return False
        with self._lock:
            rows = self.load(PENDING_FILE) + [rec]
            _write_path(self.path(PENDING_FILE), rows, MAX_PENDING)
        return True

    def resolve(self, idea_id, verdict, reason_code, channel="", model=""):
        """Move an idea to approved on 'ok', otherwise mark it rejected.

        Return the updated record on success (None when the id is unknown) so
        callers can mail the same verdict they just persisted.
        """
        with self._lock:
            pending = self.load(PENDING_FILE)
            chosen = None
            rest = []
            for rec in pending:
                if rec["id"] == idea_id:
                    chosen = rec
                else:
                    rest.append(rec)
            if chosen is None:
                return None
            chosen.update(verdict=verdict, reason_code=reason_code,
                          channel=channel, model=model)
            if verdict == "ok":
                rows = self.load(APPROVED_FILE) + [chosen]
                _write_path(self.path(APPROVED_FILE), rows, MAX_APPROVED)
            else:
                rest.append(chosen)
            _write_path(self.path(PENDING_FILE), rest, MAX_PENDING)
        return chosen

    def latest(self, limit=LATEST_LIMIT):
        """Return at most `limit` newest ideas with optional AI comment."""
        count = max(0, min(int(limit), MAX_APPROVED))
        rows = self.load(APPROVED_FILE)[-count:] if count else []
        return [{"id": r["id"], "ts": r["ts"], "text": r["text"],
                 "comment": r.get("comment", "")}
                for r in reversed(rows)]

    def need_comment(self, limit=LATEST_LIMIT):
        """Return approved ideas still lacking an AI comment."""
        count = max(0, min(int(limit), MAX_APPROVED))
        rows = [r for r in self.load(APPROVED_FILE) if not r.get("comment")]
        return [{"id": r["id"], "ts": r["ts"], "text": r["text"]}
                for r in list(reversed(rows))[:count]]

    def set_comment(self, idea_id, comment):
        """Attach an AI review comment to one approved idea."""
        with self._lock:
            rows = self.load(APPROVED_FILE)
            for rec in rows:
                if rec.get("id") == idea_id:
                    rec["comment"] = str(comment)[:500]
            _write_path(self.path(APPROVED_FILE), rows, MAX_APPROVED)

    def snapshot(self, dest):
        """Atomically snapshot approved, pending and mail retry queues."""
        path = os.path.abspath(dest)
        directory = os.path.dirname(path)
        retry_path = os.path.join(directory, RETRY_FILE)
        pending_path = os.path.join(directory, PENDING_FILE)
        os.makedirs(directory or ".", mode=0o700, exist_ok=True)
        with self._lock:
            rows = self.load(APPROVED_FILE)[-MAX_APPROVED:]
            retries = self.load(RETRY_FILE)
            pending = self.load(PENDING_FILE)
            _write_path(path, rows, MAX_APPROVED)
            _write_path(retry_path, retries, MAX_APPROVED)
            _write_path(pending_path, pending, MAX_PENDING)
        return len(rows)

    def retry_records(self):
        """Return all queued mail retry records."""
        return self.load(RETRY_FILE)

    def upsert_retry(self, rec):
        """Insert or replace one mail retry record by idea id."""
        if not _valid(rec):
            return False
        with self._lock:
            rows = [r for r in self.load(RETRY_FILE)
                    if r.get("id") != rec.get("id")]
            _write_path(self.path(RETRY_FILE), rows + [rec], MAX_APPROVED)
        return True

    def remove_retry(self, idea_id):
        """Drop one idea from the mail retry queue."""
        with self._lock:
            rows = [r for r in self.load(RETRY_FILE)
                    if r.get("id") != idea_id]
            _write_path(self.path(RETRY_FILE), rows, MAX_APPROVED)

    def _stamp_mailed(self, name, cap, idea_id, mail_ts):
        """Stamp mail_ts on one record in the named queue."""
        with self._lock:
            rows = self.load(name)
            for rec in rows:
                if rec.get("id") == idea_id:
                    rec["mail_ts"] = mail_ts
            _write_path(self.path(name), rows, cap)

    def mark_mailed(self, idea_id, mail_ts):
        """Record the successful mail timestamp on an approved idea."""
        self._stamp_mailed(APPROVED_FILE, MAX_APPROVED, idea_id, mail_ts)

    def mark_notified(self, idea_id, mail_ts):
        """Record that the receipt mail was sent for a pending idea."""
        self._stamp_mailed(PENDING_FILE, MAX_PENDING, idea_id, mail_ts)
