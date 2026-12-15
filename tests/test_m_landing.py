#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the m.moreaix.com landing page and idea backend."""
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "Pi"))

import m_backup  # noqa: E402
import m_filter  # noqa: E402
import m_landing  # noqa: E402
import m_mail  # noqa: E402
import m_store  # noqa: E402

GOOD_TEXT = "Please build a tool that turns long reports into three brief points."
OK_JSON = '{"verdict":"ok","reason_code":"OK"}'


def make_rec(idea_id, text=GOOD_TEXT, verdict="pending", reason="PENDING"):
    """Build a complete store record."""
    return {"v": 1, "id": idea_id, "ts": m_store.utc_now(), "text": text,
            "verdict": verdict, "reason_code": reason, "channel": "",
            "model": "", "mail": "", "mail_ts": ""}


def fixture(case):
    """Create an isolated static root, store, and handler class."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    static = os.path.join(tmp.name, "site")
    os.makedirs(static)
    with open(os.path.join(static, "index.html"), "w", encoding="utf-8") as fh:
        fh.write("<html><body>ok</body></html>")
    store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
    limiter = m_landing.RateLimiter()
    mailer = m_mail.Mailer(store, "user@example.com", "secret",
                           "owner@example.com")
    handler = m_landing.build_handler(static, store, limiter, mailer)
    return tmp.name, store, limiter, mailer, handler


def serve(case, handler):
    """Start a throwaway server on an ephemeral loopback port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    case.addCleanup(server.server_close)
    case.addCleanup(thread.join, 2)
    case.addCleanup(server.shutdown)
    return server.server_address[1]


def request(port, method, path, body=None, headers=None):
    """Issue one HTTP request and decode its JSON envelope when possible."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    status = resp.status
    conn.close()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = None
    return status, data, raw


def post(port, payload, extra=None, include_form=True):
    """POST an idea with the browser's form header."""
    headers = {"Content-Type": "application/json"}
    if include_form:
        headers["X-Idea-Form"] = "1"
    headers.update(extra or {})
    return request(port, "POST", "/api/ideas", payload, headers)


def channel(name, reply=None, exc=None):
    """Create a fake moderation channel with a fixed reply or exception."""
    obj = m_filter.Channel(name, "base", "key", name)

    def call(prompt):
        if exc is not None:
            raise exc
        return reply

    obj.call = call
    return obj


class StoreTests(unittest.TestCase):
    """JSONL atomicity, retention, and public projection."""

    def test_id_and_timestamp_shape(self):
        """Ids and timestamps use the documented UTC shapes."""
        self.assertRegex(m_store.make_id(),
                         r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
        self.assertTrue(m_store.utc_now().endswith("Z"))

    def test_pending_reject_and_latest_five(self):
        """Approved ideas keep only five newest public fields."""
        store = m_store.IdeaStore(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(store.root))
        for idx in range(7):
            rec = make_rec("idea%02d" % idx)
            store.add_pending(rec)
            store.resolve(rec["id"], "ok", "OK", "p", "m")
        latest = store.latest()
        self.assertEqual([r["id"] for r in latest],
                         ["idea06", "idea05", "idea04", "idea03", "idea02"])
        self.assertTrue(all(set(r) == {"id", "ts", "text", "comment"}
                            for r in latest))
        store.add_pending(make_rec("bad-one"))
        store.resolve("bad-one", "reject", "SPAM")
        self.assertEqual(store.load(m_store.PENDING_FILE)[0]["verdict"],
                         "reject")
        self.assertNotIn("bad-one", [r["id"] for r in store.latest()])

    def test_bad_lines_are_skipped(self):
        """A corrupt or blank line must not break the whole file."""
        store = m_store.IdeaStore(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(store.root))
        store.add_pending(make_rec("good"))
        with open(store.path(m_store.PENDING_FILE), "a", encoding="utf-8") as fh:
            fh.write("not json\n")
            fh.write("{}\n")
            fh.write("\n")
        self.assertEqual([r["id"] for r in store.load(m_store.PENDING_FILE)],
                         ["good"])

    def test_concurrent_appends_and_snapshot(self):
        """Concurrent writers cannot produce a torn JSONL file."""
        store = m_store.IdeaStore(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(store.root))

        def writer(offset):
            for idx in range(10):
                store.add_pending(make_rec("w%d-%d" % (offset, idx)))

        threads = [threading.Thread(target=writer, args=(i,))
                   for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        rows = store.load(m_store.PENDING_FILE)
        self.assertEqual(len(rows), 40)
        store.upsert_retry(make_rec("retry-x"))
        dest = os.path.join(store.root, "snapshot", "ideas.jsonl")
        self.assertEqual(store.snapshot(dest), 0)
        self.assertTrue(os.path.isfile(dest))
        retry_copy = os.path.join(os.path.dirname(dest), m_store.RETRY_FILE)
        self.assertEqual([r["id"] for r in store.load(retry_copy)],
                         ["retry-x"])
        pending_copy = os.path.join(os.path.dirname(dest), m_store.PENDING_FILE)
        self.assertEqual(len(store.load(pending_copy)), 40)


class FilterTests(unittest.TestCase):
    """Fail-closed moderation parsing and channel failover."""

    def test_parse_normal_fence_and_reject_trailing_text(self):
        """Strict JSON and a fenced reply parse; trailing bytes are rejected."""
        obj = channel("model")
        self.assertEqual(m_filter._parse(OK_JSON, obj).verdict, "ok")
        fenced = "```json\n" + OK_JSON + "\n```"
        self.assertEqual(m_filter._parse(fenced, obj).verdict, "ok")
        with self.assertRaises(m_filter.BadOutput):
            m_filter._parse(OK_JSON + " extra", obj)

    def test_illegal_enum_and_empty_body_reject(self):
        """Malformed model output never becomes an approval."""
        obj = channel("model")
        bad = ['{"verdict":"maybe","reason_code":"OK"}',
               '{"verdict":"ok","reason_code":"BOGUS"}',
               '{"verdict":"reject","reason_code":"OK"}',
               "[]", "", "   "]
        for raw in bad:
            with self.assertRaises(m_filter.BadOutput):
                m_filter._parse(raw, obj)

    def test_classify_reject_and_timeout(self):
        """Reject verdicts win; timeouts switch to the next channel."""
        spam = channel("spam", '{"verdict":"reject","reason_code":"SPAM"}')
        self.assertEqual(m_filter.classify(GOOD_TEXT, [spam]).reason_code,
                         "SPAM")
        dead = channel("dead", exc=TimeoutError("timeout"))
        alive = channel("alive", OK_JSON)
        self.assertEqual(m_filter.classify(GOOD_TEXT, [dead, alive]).verdict,
                         "ok")
        both = m_filter.classify(GOOD_TEXT, [dead, dead])
        self.assertEqual((both.verdict, both.reason_code),
                         ("reject", "AI_UNAVAILABLE"))

    def test_nonce_and_untrusted_data_warning(self):
        """Each prompt uses a fresh delimiter and labels data as untrusted."""
        first = m_filter.build_prompt(GOOD_TEXT, "aaa")
        second = m_filter.build_prompt(GOOD_TEXT, "bbb")
        self.assertNotEqual(first, second)
        self.assertIn("untrusted DATA", first)
        self.assertIn("<user_idea nonce='aaa'>", first)


class MailTests(unittest.TestCase):
    """Header hygiene, retry backoff, and attempt cap."""

    def test_subject_has_no_user_text_or_injected_headers(self):
        """Idea text stays in the body; ids cannot inject mail headers."""
        _, store, _, mailer, _ = fixture(self)
        rec = make_rec("abc\nBcc: victim@example.com")
        msg = mailer._message(rec)
        self.assertNotIn("\n", msg["Subject"])
        self.assertIsNone(msg.get_all("Bcc"))
        self.assertIn("Idea: " + GOOD_TEXT, msg.get_content())

    def test_failed_send_retries_five_times_then_drops(self):
        """A dead SMTP server queues at most five attempts."""
        _, store, _, mailer, _ = fixture(self)
        rec = make_rec("mail1", verdict="ok", reason="OK")
        with mock.patch.object(m_mail.smtplib, "SMTP_SSL",
                               side_effect=OSError("down")):
            for _ in range(5):
                queue = store.retry_records()
                mailer.send(queue[0] if queue else rec)
        rows = store.retry_records()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["attempts"], 5)
        with mock.patch.object(m_mail.smtplib, "SMTP_SSL",
                               side_effect=OSError("down")):
            mailer.send(rows[0])
        self.assertEqual(store.retry_records(), [])

    def test_retry_pending_delivers_and_marks_timestamp(self):
        """A due retry is delivered and marked mailed."""
        _, store, _, mailer, _ = fixture(self)
        store.add_pending(make_rec("mail2", verdict="ok", reason="OK"))
        store.resolve("mail2", "ok", "OK")
        rec = dict(store.load(m_store.APPROVED_FILE)[0])
        rec.update(mail="reader@example.com", attempts=1, next_ts="")
        store.upsert_retry(rec)
        sent = []

        class FakeSMTP:
            """Minimal SMTP context manager recording sent messages."""

            def __init__(self, host, port, timeout=0):
                self.timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def login(self, user, password):
                return None

            def send_message(self, msg):
                sent.append(msg)

        with mock.patch.object(m_mail.smtplib, "SMTP_SSL", FakeSMTP):
            self.assertEqual(mailer.retry_pending(), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(store.retry_records(), [])
        approved = store.load(m_store.APPROVED_FILE)[0]
        self.assertTrue(approved["mail_ts"].endswith("Z"))

    def test_retry_pending_sends_fifth_and_cleans_over_limit(self):
        """Attempts at the cap are sent; over-cap rows leave the queue."""
        _, store, _, mailer, _ = fixture(self)
        due = make_rec("retry5", verdict="ok", reason="OK")
        due.update(attempts=m_mail.MAX_ATTEMPTS, next_ts="")
        store.upsert_retry(due)
        smtp = mock.MagicMock()
        smtp.__enter__.return_value = smtp
        with mock.patch.object(m_mail.smtplib, "SMTP_SSL",
                               return_value=smtp) as ctor:
            self.assertEqual(mailer.retry_pending(), 1)
        self.assertEqual(ctor.call_count, 1)
        self.assertEqual(smtp.login.call_count, 1)
        self.assertEqual(store.retry_records(), [])
        stale = make_rec("stale", verdict="ok", reason="OK")
        stale.update(attempts=m_mail.MAX_ATTEMPTS + 1, next_ts="")
        store.upsert_retry(stale)
        with mock.patch.object(m_mail.smtplib, "SMTP_SSL") as ctor:
            self.assertEqual(mailer.retry_pending(), 0)
        self.assertEqual(ctor.call_count, 0)
        self.assertEqual(store.retry_records(), [])


class HandlerTests(unittest.TestCase):
    """HTTP validation, rate limits, and publication outcomes."""

    def test_get_api_envelope_and_privacy(self):
        """The public feed exposes only id, ts, and text."""
        _, store, _, _, handler = fixture(self)
        rec = make_rec("public1", verdict="ok", reason="OK")
        rec.update(mail="private@example.com", model="secret-model")
        store.add_pending(rec)
        store.resolve("public1", "ok", "OK", "zhipu", "secret-model")
        port = serve(self, handler)
        status, data, _ = request(port, "GET", "/api/ideas")
        self.assertEqual(status, 200)
        self.assertEqual((data["code"], data["message"]), (0, "ok"))
        idea = data["data"]["ideas"][0]
        self.assertEqual(set(idea), {"id", "ts", "text", "comment"})
        self.assertNotIn("secret-model", json.dumps(data))

    def test_honeypot_non_json_and_oversize(self):
        """Silent 202 for bots, malformed bodies, and oversized posts."""
        _, store, _, _, handler = fixture(self)
        port = serve(self, handler)
        with mock.patch.object(m_landing, "classify"):
            status, data, _ = post(
                port, {"idea": GOOD_TEXT, "website": "spam"})
            self.assertEqual((status, data["data"]["status"]), (202, "pending"))
            request(port, "POST", "/api/ideas", b"not json",
                    {"X-Idea-Form": "1", "Content-Type": "application/json"})
            post(port, {"idea": "x" * 3000})
            post(port, {"idea": GOOD_TEXT}, include_form=False)
        self.assertEqual(store.load(m_store.PENDING_FILE), [])

    def test_falsy_honeypot_values_are_dropped(self):
        """website=0/false/[]/{} still trips the honeypot."""
        _, store, _, _, handler = fixture(self)
        port = serve(self, handler)
        with mock.patch.object(m_landing, "classify"):
            for value in (0, False, [], {}):
                post(port, {"idea": GOOD_TEXT, "website": value})
        self.assertEqual(store.load(m_store.PENDING_FILE), [])

    def test_rate_limit_per_ip(self):
        """The sixth accepted POST in a window is rejected with 429."""
        _, store, _, _, handler = fixture(self)
        port = serve(self, handler)
        denied = m_filter.Verdict("reject", "SPAM", "m", "c")
        with mock.patch.object(m_landing, "classify", return_value=denied):
            for _ in range(5):
                self.assertEqual(post(port, {"idea": GOOD_TEXT})[0], 202)
            self.assertEqual(post(port, {"idea": GOOD_TEXT})[0], 429)
        self.assertEqual(len(store.load(m_store.PENDING_FILE)), 5)

    def test_rejected_idea_is_never_published(self):
        """A 202 never means the idea passed review."""
        _, store, _, _, handler = fixture(self)
        port = serve(self, handler)
        verdict = m_filter.Verdict("reject", "SPAM", "m", "c")
        with mock.patch.object(m_landing, "classify", return_value=verdict):
            status, data, _ = post(port, {"idea": GOOD_TEXT})
        self.assertEqual((status, data["data"]["status"]), (202, "pending"))
        self.assertEqual(store.latest(), [])

    def test_approved_idea_is_published_and_mailed(self):
        """An approved idea is stored publicly and sent once."""
        _, store, _, mailer, handler = fixture(self)
        port = serve(self, handler)
        verdict = m_filter.Verdict("ok", "OK", "model", "channel")
        with mock.patch.object(m_landing, "classify", return_value=verdict):
            with mock.patch.object(mailer, "send", return_value=True) as send:
                self.assertEqual(post(port, {"idea": GOOD_TEXT})[0], 202)
        self.assertEqual(len(store.latest()), 1)
        self.assertEqual(store.load(m_store.PENDING_FILE), [])
        self.assertEqual(send.call_count, 1)
        sent = send.call_args[0][0]
        self.assertEqual(sent.get("verdict"), "ok")
        self.assertEqual(sent.get("reason_code"), "OK")

    def test_input_boundaries(self):
        """Text length, URLs, emails, and phone-like strings are rejected."""
        bad = ["abc", "x" * 501, "see more at example.com/path",
               "mail me at reader@example.com", "call 138 0013 8000", 123]
        for value in bad:
            self.assertEqual(m_landing.normalize_text(value), "")
        self.assertEqual(m_landing.normalize_text(GOOD_TEXT), GOOD_TEXT)
        self.assertEqual(m_landing.normalize_email(" Reader@Example.COM "),
                         "reader@example.com")
        self.assertEqual(m_landing.normalize_email("not-an-email"), "")

    def test_host_whitelist_and_no_mail_startup(self):
        """The new hostname is allowed; lack of mail config never blocks startup."""
        tmp, _, _, _, handler = fixture(self)
        static = os.path.join(tmp, "site")
        self.assertTrue(handler._host_ok("m.moreaix.com"))
        self.assertFalse(handler._host_ok("evil.example.com"))
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(m_landing, "build_handler"), \
                mock.patch.object(m_landing, "ThreadingHTTPServer") as server:
            server.return_value.serve_forever.side_effect = KeyboardInterrupt
            self.assertEqual(m_landing.main(["--root", static]), 0)
        self.assertFalse(m_mail.Mailer(None, "", "", "").configured())
        self.assertTrue(m_mail.Mailer(None, "u", "a", "r").configured())


class PageTests(unittest.TestCase):
    """Static page copy, SEO, and browser-safe rendering."""

    def test_exact_copy_and_form_fields(self):
        """The approved English copy and required form ids are present."""
        path = os.path.join(ROOT, "Pi", "site-m", "index.html")
        with open(path, "r", encoding="utf-8") as fh:
            html = fh.read()
        required = (
            "moreaix.com — Applied AI, deployed",
            "Applied AI, deployed. Real systems, not demos behind glass.",
            "Built, not pitched", "Edge to cloud", "Always learning",
            "Help shape what AI does next", "Share your idea",
            "Send idea", "Latest ideas",
            "Your idea for AI", "Email (optional, if you'd like a reply)",
            "No ideas have been published yet. Yours could be the first.",
        )
        for text in required:
            self.assertIn(text, html)
        for field in ("idea", "email", "website"):
            self.assertIn('id="%s"' % field, html)
        self.assertIn("textContent", html)
        self.assertNotIn("innerHTML", html)
        self.assertIn("items[i].comment", html)
        self.assertIn("p.comment", html)

    def test_mobile_viewport_and_responsive_layout(self):
        """Mobile viewport meta and a small-screen media query are present."""
        path = os.path.join(ROOT, "Pi", "site-m", "index.html")
        with open(path, "r", encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn('name="viewport"', html)
        self.assertIn("width=device-width, initial-scale=1", html)
        self.assertIn("@media (max-width:600px)", html)
        self.assertIn("font-size:16px", html)  # iOS 聚焦不缩放
        self.assertIn("width:100%", html)  # 按钮移动端全宽

    def test_no_unsafe_js_and_no_external_assets(self):
        """No eval, document.write, CDN, font, or image references."""
        path = os.path.join(ROOT, "Pi", "site-m", "index.html")
        with open(path, "r", encoding="utf-8") as fh:
            html = fh.read()
        self.assertNotIn("eva" + "l(", html)
        self.assertNotIn("document." + "write(", html)
        self.assertNotIn("<script src", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("@import", html)
        self.assertIn("X-Idea-Form", html)
        self.assertIn("fetch('/api/ideas'", html)

    def test_seo_files(self):
        """Canonical, OG, and sitemap all point at the English subdomain."""
        base = os.path.join(ROOT, "Pi", "site-m")
        home = "https" + ":" + "//m.moreaix.com/"
        sitemap_url = home + "sitemap.xml"
        with open(os.path.join(base, "robots.txt"), encoding="utf-8") as fh:
            self.assertIn("Sitemap: " + sitemap_url, fh.read())
        with open(os.path.join(base, "sitemap.xml"), encoding="utf-8") as fh:
            self.assertIn("<loc>" + home + "</loc>", fh.read())
        with open(os.path.join(base, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn('rel="canonical" href="' + home + '"', html)
        self.assertIn('property="og:url" content="' + home + '"', html)
        self.assertIn('"url":"' + home + '"', html)
        self.assertIn('property="og:title"', html)
        self.assertIn('application/ld+json', html)


class BackupTests(unittest.TestCase):
    """Both maintenance entry points."""

    def test_snapshot_entry_point(self):
        """--snapshot writes the configured destination."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = os.path.join(tmp.name, "ideas.jsonl")
        with mock.patch.object(m_backup, "SNAPSHOT_PATH", dest):
            with mock.patch.object(m_backup, "IdeaStore",
                                   return_value=m_store.IdeaStore(
                                       os.path.join(tmp.name, "data"))):
                self.assertEqual(m_backup.main(["--snapshot"]), 0)
        self.assertTrue(os.path.isfile(dest))

    def test_retry_mail_entry_point(self):
        """--retry-mail delegates to the mailer."""
        with mock.patch.object(m_backup, "IdeaStore"), \
                mock.patch.object(m_backup, "Mailer") as mailer:
            mailer.return_value.retry_pending.return_value = 2
            self.assertEqual(m_backup.main(["--retry-mail"]), 0)
        self.assertEqual(mailer.return_value.retry_pending.call_count, 1)

    def test_outbox_lists_only_unsent_approved(self):
        """--outbox emits unsent approved ideas and hides mail_ts and IP."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
        sent = make_rec("sent", verdict="ok", reason="OK")
        pending = make_rec("pending", verdict="ok", reason="OK")
        store.add_pending(sent)
        store.resolve(sent["id"], "ok", "OK")
        store.add_pending(pending)
        store.resolve(pending["id"], "ok", "OK")
        store.mark_mailed(sent["id"], m_store.utc_now())
        with mock.patch.object(m_backup, "IdeaStore", return_value=store), \
                mock.patch("sys.stdout.write") as write:
            self.assertEqual(m_backup.main(["--outbox"]), 0)
        payload = json.loads(write.call_args[0][0])
        self.assertEqual([r["id"] for r in payload], ["pending"])
        self.assertEqual(set(payload[0]), set(m_backup.OUTBOX_FIELDS))

    def test_comment_roundtrip_and_latest_exposes_it(self):
        """set_comment writes an AI note; latest() surfaces it, need_comment hides it."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
        rec = make_rec("note-1", verdict="ok", reason="OK")
        store.add_pending(rec)
        store.resolve(rec["id"], "ok", "OK")
        self.assertEqual(len(store.need_comment()), 1)
        store.set_comment(rec["id"], "A clear, useful idea.")
        self.assertEqual(store.need_comment(), [])
        latest = store.latest(5)
        self.assertEqual(latest[0]["comment"], "A clear, useful idea.")
        self.assertEqual(set(latest[0]), {"id", "ts", "text", "comment"})

    def test_comment_entry_point(self):
        """--need-comment lists and --comment writes through the CLI."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
        rec = make_rec("note-2", verdict="ok", reason="OK")
        store.add_pending(rec)
        store.resolve(rec["id"], "ok", "OK")
        with mock.patch.object(m_backup, "IdeaStore", return_value=store), \
                mock.patch("sys.stdout.write") as write:
            self.assertEqual(m_backup.main(["--need-comment"]), 0)
        self.assertEqual(json.loads(write.call_args[0][0])[0]["id"], "note-2")
        with mock.patch.object(m_backup, "IdeaStore", return_value=store):
            self.assertEqual(
                m_backup.main(["--comment", "note-2", "Worth exploring."]), 0)
        self.assertEqual(store.latest(5)[0]["comment"], "Worth exploring.")

    def test_review_lists_unjudged_and_resolve_moves_them(self):
        """--review shows AI_UNAVAILABLE ideas; --approve publishes, --reject hides."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
        good = make_rec("rev-ok")
        bad = make_rec("rev-bad")
        for rec in (good, bad):
            store.add_pending(rec)
            store.resolve(rec["id"], "reject", "AI_UNAVAILABLE")
        with mock.patch.object(m_backup, "IdeaStore", return_value=store), \
                mock.patch("sys.stdout.write") as write:
            self.assertEqual(m_backup.main(["--review"]), 0)
        payload = json.loads(write.call_args[0][0])
        self.assertEqual({r["id"] for r in payload}, {"rev-ok", "rev-bad"})
        with mock.patch.object(m_backup, "IdeaStore", return_value=store):
            self.assertEqual(m_backup.main(["--approve", "rev-ok"]), 0)
            self.assertEqual(m_backup.main(["--reject", "rev-bad"]), 0)
        self.assertEqual([r["id"] for r in store.latest(5)], ["rev-ok"])
        pending = store.load(m_store.PENDING_FILE)
        self.assertEqual(pending[0]["reason_code"], "REVIEWED")

    def test_mark_sent_updates_timestamp(self):
        """--mark-sent stamps mail_ts on the named approved idea only."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
        rec = make_rec("tosend", verdict="ok", reason="OK")
        store.add_pending(rec)
        store.resolve(rec["id"], "ok", "OK")
        with mock.patch.object(m_backup, "IdeaStore", return_value=store):
            self.assertEqual(m_backup.main(["--mark-sent", "tosend", "ghost"]), 0)
        rows = store.load(m_store.APPROVED_FILE)
        self.assertEqual(rows[0]["id"], "tosend")
        self.assertTrue(rows[0]["mail_ts"])

    def test_received_lists_every_unsent_post_once(self):
        """--received emits all notified-on-receipt posts; --mark-sent suppresses them."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = m_store.IdeaStore(os.path.join(tmp.name, "data"))
        useful = make_rec("recv-useful", verdict="ok", reason="OK")
        junk = make_rec("recv-junk", verdict="reject", reason="NONSENSE")
        for rec in (useful, junk):
            store.add_pending(rec)
        with mock.patch.object(m_backup, "IdeaStore", return_value=store), \
                mock.patch("sys.stdout.write") as write:
            self.assertEqual(m_backup.main(["--received"]), 0)
        payload = json.loads(write.call_args[0][0])
        self.assertEqual({r["id"] for r in payload}, {"recv-useful", "recv-junk"})
        self.assertEqual(set(payload[0]), set(m_backup.RECEIVED_FIELDS))
        with mock.patch.object(m_backup, "IdeaStore", return_value=store):
            self.assertEqual(m_backup.main(["--mark-sent", "recv-useful"]), 0)
        with mock.patch.object(m_backup, "IdeaStore", return_value=store), \
                mock.patch("sys.stdout.write") as write:
            self.assertEqual(m_backup.main(["--received"]), 0)
        payload = json.loads(write.call_args[0][0])
        self.assertEqual([r["id"] for r in payload], ["recv-junk"])
        pending = {r["id"]: r for r in store.load(m_store.PENDING_FILE)}
        self.assertTrue(pending["recv-useful"]["mail_ts"])
        self.assertFalse(pending["recv-junk"]["mail_ts"])


if __name__ == "__main__":
    unittest.main()
