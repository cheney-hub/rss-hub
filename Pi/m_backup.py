#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Maintenance entry points for the m-landing service.

--snapshot copies tmpfs approved ideas plus the mail retry queue to SD.
--retry-mail processes due Gmail notifications from the tmpfs retry queue.
--outbox prints approved ideas still awaiting mail, for the external relay.
--mark-sent records that given idea ids have been forwarded.
"""
import argparse
import json
import sys

from m_mail import Mailer
from m_store import APPROVED_FILE, DEFAULT_ROOT, IdeaStore, utc_now

# IdeaStore.snapshot() writes this file and a sibling mail_retry.jsonl.
SNAPSHOT_PATH = "/var/lib/m-landing/ideas.jsonl"
OUTBOX_FIELDS = ("id", "ts", "text", "mail", "reason_code")
OUTBOX_LIMIT = 10


def _outbox(store, limit):
    """Print approved ideas whose mail_ts is still empty, capped at `limit`."""
    rows = [r for r in store.load(APPROVED_FILE) if not r.get("mail_ts")]
    rows = list(reversed(rows))[:max(0, min(int(limit), OUTBOX_LIMIT))]
    out = [{key: r.get(key, "") for key in OUTBOX_FIELDS} for r in rows]
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return len(out)


def _mark_sent(store, ids):
    """Stamp the given idea ids as mailed and report how many were found."""
    valid = {r["id"] for r in store.load(APPROVED_FILE)}
    done = 0
    now = utc_now()
    for idea_id in ids:
        if idea_id in valid:
            store.mark_mailed(idea_id, now)
            done += 1
    return done


def main(argv=None):
    """Run one maintenance action selected on the command line."""
    parser = argparse.ArgumentParser(description="m-landing maintenance")
    parser.add_argument("--snapshot", action="store_true",
                        help="write the approved ideas snapshot to SD")
    parser.add_argument("--retry-mail", action="store_true",
                        help="retry due Gmail notifications")
    parser.add_argument("--outbox", action="store_true",
                        help="print approved ideas awaiting mail as JSON")
    parser.add_argument("--mark-sent", nargs="+", metavar="ID",
                        help="record these idea ids as forwarded")
    args = parser.parse_args(argv)
    chosen = (args.snapshot, args.retry_mail, args.outbox, bool(args.mark_sent))
    if sum(bool(x) for x in chosen) != 1:
        parser.error("choose exactly one action")
    store = IdeaStore(DEFAULT_ROOT)
    if args.snapshot:
        print("snapshot ideas=%d path=%s" % (store.snapshot(SNAPSHOT_PATH),
                                             SNAPSHOT_PATH))
    elif args.retry_mail:
        print("mail retry delivered=%d" % Mailer(store).retry_pending())
    elif args.outbox:
        _outbox(store, OUTBOX_LIMIT)
    else:
        print("marked sent=%d" % _mark_sent(store, args.mark_sent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
