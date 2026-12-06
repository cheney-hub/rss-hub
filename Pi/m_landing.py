#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""English landing page and idea collection service for m.moreaix.com.

Runs on a separate loopback port from moreaix-site.service.  Static file
serving, Host checks, URL checks, connection timeouts, and aggregate logging
are inherited from serve.make_handler(); this module only adds GET/POST for
/api/ideas.  Accepted submissions always answer 202 and never reveal whether
an idea was published.
"""
import argparse
import collections
import json
import os
import re
import sys
import threading
import time
import unicodedata
from http.server import ThreadingHTTPServer

import serve
from m_filter import classify
from m_mail import Mailer
from m_store import DEFAULT_ROOT, IdeaStore, LATEST_LIMIT, make_id, utc_now

EXTRA_HOSTS = frozenset(("m.moreaix.com",))
MAX_BODY = 2048
API_PATH = "/api/ideas"
URL_RE = re.compile(r"(?:(?:[a-z0-9-]+\.)+[a-z]{2,})(?:/\S*)?", re.I)
EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?\d[\d\s().-]{7,}\d)")


def normalize_text(raw):
    """Normalize, trim, and pre-reject ideas with contact-like patterns."""
    if not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", raw)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text).strip()
    if not 5 <= len(text) <= 500:
        return ""
    if URL_RE.search(text) or EMAIL_RE.search(text) or PHONE_RE.search(text):
        return ""
    return text


def normalize_email(raw):
    """Return a normalized optional reply address, or an empty string."""
    if not isinstance(raw, str):
        return ""
    email = unicodedata.normalize("NFKC", raw).strip().lower()
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        return ""
    return email


class RateLimiter:
    """Sliding-window POST limiter: per IP and global, in memory only."""

    def __init__(self, per_ip=5, global_limit=20, window=60.0):
        """Create a fresh limiter."""
        self.per_ip = per_ip
        self.global_limit = global_limit
        self.window = window
        self._events = collections.defaultdict(collections.deque)
        self._all = collections.deque()
        self._lock = threading.Lock()

    def _prune(self, now):
        """Drop timestamps outside the window and empty IP buckets."""
        cutoff = now - self.window
        while self._all and self._all[0] <= cutoff:
            self._all.popleft()
        for key in list(self._events):
            queue = self._events[key]
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if not queue:
                del self._events[key]

    def allow(self, ip):
        """Record one POST and say whether it is within both budgets."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            bucket = self._events[str(ip)[:64]]
            if len(bucket) >= self.per_ip or len(self._all) >= self.global_limit:
                return False
            bucket.append(now)
            self._all.append(now)
            return True


class IdeaApiMixin:
    """API layer mixed in front of the Handler returned by serve.make_handler().

    The next class in the MRO is the original static Handler, so all inherited
    checks (Host, URL length, connection timeout, logging, 405 for other
    methods) keep working unchanged.  `idea_store`, `idea_limiter`, and
    `idea_mailer` are installed as class attributes by build_handler().
    """

    @staticmethod
    def _host_ok(value):
        """Extend the inherited Host whitelist with the new hostname."""
        host = (value or "").strip().lower()
        if not host:
            return True
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        else:
            host = host.split(":", 1)[0]
        return host in serve.ALLOWED_HOSTS or host in EXTRA_HOSTS

    def do_GET(self):
        """Serve the static page or the public ideas feed."""
        if self.path.split("?", 1)[0] == API_PATH:
            self._get_ideas()
        else:
            super().do_GET()

    def do_POST(self):
        """Accept idea submissions only on the API path."""
        if self.path.split("?", 1)[0] == API_PATH:
            self._post_idea()
        else:
            self._reject_method()

    def _envelope(self, data, status=200):
        """Write one unified JSON envelope with inherited security headers."""
        body = json.dumps({"code": 0, "data": data, "message": "ok"},
                          ensure_ascii=False, separators=(",", ":"))
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self._cache_cc = "no-cache"
        self._content_encoding = None
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _get_ideas(self):
        """Expose only id, timestamp, and text of approved ideas."""
        if not self._precheck():
            return
        self._envelope({"ideas": self.idea_store.latest(LATEST_LIMIT)})

    def _read_body(self):
        """Parse a small JSON object; anything else is silently ignored."""
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except (TypeError, ValueError):
            return None
        if length <= 0 or length > MAX_BODY:
            return None
        try:
            raw = self.rfile.read(length)
            obj = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return obj if isinstance(obj, dict) else None

    def _build_record(self, payload, text):
        """Build one pending record from validated form fields."""
        return {"v": 1, "id": make_id(), "ts": utc_now(), "text": text,
                "verdict": "pending", "reason_code": "PENDING",
                "channel": "", "model": "",
                "mail": normalize_email(payload.get("email", "")),
                "mail_ts": ""}

    def _post_idea(self):
        """Validate, queue, moderate, and optionally approve one idea."""
        if not self._precheck():
            return
        if not self.idea_limiter.allow(self._client_ip()):
            self._envelope({"status": "rate_limited"}, 429)
            return
        if (self.headers.get("X-Idea-Form") or "").strip() != "1":
            self._accepted()
            return
        payload = self._read_body()
        if payload is None:
            self._accepted()
            return
        website = payload.get("website")
        if website is not None and str(website).strip():
            self._accepted()
            return
        text = normalize_text(payload.get("idea", ""))
        if not text:
            self._accepted()
            return
        rec = self._build_record(payload, text)
        self.idea_store.add_pending(rec)
        verdict = classify(text)
        self.idea_store.resolve(rec["id"], verdict.verdict,
                                verdict.reason_code, verdict.channel,
                                verdict.model)
        if verdict.verdict == "ok":
            self.idea_mailer.send(rec)
        self._accepted()

    def _accepted(self):
        """Always answer 202 without revealing the moderation outcome."""
        self._envelope({"status": "pending"}, 202)


def build_handler(root, store=None, limiter=None, mailer=None):
    """Return a Handler subclass layering the idea API onto serve.py."""
    base = serve.make_handler(root, prefix="")
    handler = type("LandingHandler", (IdeaApiMixin, base), {})
    handler.idea_store = store if store is not None else IdeaStore()
    handler.idea_limiter = limiter if limiter is not None else RateLimiter()
    handler.idea_mailer = (mailer if mailer is not None
                           else Mailer(handler.idea_store))
    return handler


def main(argv=None):
    """Start the loopback HTTP server after checking required mail config."""
    parser = argparse.ArgumentParser(description="m.moreaix.com idea landing page")
    parser.add_argument("--root", default="/dev/shm/rss-hub/m-landing/site",
                        help="directory holding the static HTML page")
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args(argv)
    if not (os.environ.get("GMAIL_USER", "").strip()
            and os.environ.get("GMAIL_APP_PASSWORD", "").strip()):
        sys.exit("missing GMAIL_USER / GMAIL_APP_PASSWORD; refusing to start")
    if not os.path.isdir(args.root):
        sys.exit("static root missing: %s" % args.root)
    handler = build_handler(args.root, IdeaStore(DEFAULT_ROOT))
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    print("m-landing serving on %s:%d" % (args.bind, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
