#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Maintenance entry points for the m-landing service.

--snapshot copies tmpfs approved ideas, pending ideas and mail retries to SD.
--retry-mail processes due Gmail notifications from the tmpfs retry queue.
--outbox prints approved ideas still awaiting mail, for the external relay.
--received prints every pending post still awaiting its one receipt mail.
--mark-sent records that given idea ids have been forwarded.
--review prints ideas the Pi moderator could not judge (AI_UNAVAILABLE).
--approve / --reject resolve a reviewed idea using the external AI's verdict.
--need-comment lists published ideas lacking an AI comment; --comment writes one.
"""
import argparse
import json
import sys

from m_mail import Mailer
from m_store import (APPROVED_FILE, DEFAULT_ROOT, IdeaStore, PENDING_FILE,
                     utc_now)

SNAPSHOT_PATH = "/var/lib/m-landing/ideas.jsonl"
OUTBOX_FIELDS = ("id", "ts", "text", "mail", "reason_code")
RECEIVED_FIELDS = ("id", "ts", "text", "mail", "verdict", "reason_code")
REVIEW_FIELDS = ("id", "ts", "text", "mail")
OUTBOX_LIMIT = 10
REVIEW_LIMIT = 10
REVIEW_CODE = "AI_UNAVAILABLE"


def _emit(rows, fields, limit):
    """Print selected fields of `rows` as a JSON array (bounded)."""
    out = [{key: r.get(key, "") for key in fields}
           for r in list(reversed(rows))[:max(0, min(int(limit), OUTBOX_LIMIT))]]
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return len(out)


def _outbox(store):
    """Print approved ideas whose mail_ts is still empty."""
    rows = [r for r in store.load(APPROVED_FILE) if not r.get("mail_ts")]
    return _emit(rows, OUTBOX_FIELDS, OUTBOX_LIMIT)


def _received(store):
    """Print pending posts not yet notified, regardless of their verdict."""
    rows = [r for r in store.load(PENDING_FILE) if not r.get("mail_ts")]
    return _emit(rows, RECEIVED_FIELDS, OUTBOX_LIMIT)


def _review(store):
    """Print ideas the Pi moderator left unjudged, awaiting external review."""
    rows = [r for r in store.load(PENDING_FILE)
            if r.get("reason_code") == REVIEW_CODE]
    return _emit(rows, REVIEW_FIELDS, REVIEW_LIMIT)


def _resolve(store, ids, verdict, reason):
    """Resolve reviewed ideas; 'ok' publishes, 'reject' marks done without publishing."""
    valid = {r["id"] for r in store.load(PENDING_FILE)
             if r.get("reason_code") == REVIEW_CODE}
    done = 0
    for idea_id in ids:
        if idea_id in valid:
            store.resolve(idea_id, verdict, reason, "external", "ai-review")
            done += 1
    return done


def main(argv=None):
    """Run exactly one maintenance action selected on the command line."""
    parser = argparse.ArgumentParser(description="m-landing maintenance")
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--retry-mail", action="store_true")
    parser.add_argument("--outbox", action="store_true")
    parser.add_argument("--received", action="store_true")
    parser.add_argument("--mark-sent", nargs="+", metavar="ID")
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--approve", nargs="+", metavar="ID")
    parser.add_argument("--reject", nargs="+", metavar="ID")
    parser.add_argument("--need-comment", action="store_true")
    parser.add_argument("--comment", nargs=2, metavar=("ID", "TEXT"))
    args = parser.parse_args(argv)
    chosen = (args.snapshot, args.retry_mail, args.outbox, args.received,
              bool(args.mark_sent), args.review, bool(args.approve),
              bool(args.reject), args.need_comment, bool(args.comment))
    if sum(bool(x) for x in chosen) != 1:
        parser.error("choose exactly one action")
    store = IdeaStore(DEFAULT_ROOT)
    if args.snapshot:
        print("snapshot ideas=%d path=%s" % (store.snapshot(SNAPSHOT_PATH),
                                             SNAPSHOT_PATH))
    elif args.retry_mail:
        print("mail retry delivered=%d" % Mailer(store).retry_pending())
    elif args.outbox:
        _outbox(store)
    elif args.received:
        _received(store)
    elif args.review:
        _review(store)
    elif args.approve:
        print("approved=%d" % _resolve(store, args.approve, "ok", "OK"))
    elif args.reject:
        print("rejected=%d" % _resolve(store, args.reject, "reject", "REVIEWED"))
    elif args.need_comment:
        _emit(store.need_comment(), REVIEW_FIELDS, OUTBOX_LIMIT)
    elif args.comment:
        store.set_comment(args.comment[0], args.comment[1])
        print("comment set id=%s" % args.comment[0])
    else:
        approved = {r["id"] for r in store.load(APPROVED_FILE)}
        pending = {r["id"] for r in store.load(PENDING_FILE)}
        done = 0
        now = utc_now()
        for idea_id in args.mark_sent:
            if idea_id in approved:
                store.mark_mailed(idea_id, now)
                done += 1
            elif idea_id in pending:
                store.mark_notified(idea_id, now)
                done += 1
        print("marked sent=%d" % done)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
