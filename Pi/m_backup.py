#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Maintenance entry points for the m-landing service.

--snapshot copies tmpfs approved ideas plus the mail retry queue to SD.
--retry-mail processes due Gmail notifications from the tmpfs retry queue.
"""
import argparse

from m_mail import Mailer
from m_store import DEFAULT_ROOT, IdeaStore

# IdeaStore.snapshot() writes this file and a sibling mail_retry.jsonl.
SNAPSHOT_PATH = "/var/lib/m-landing/ideas.jsonl"


def main(argv=None):
    """Run one or both maintenance actions."""
    parser = argparse.ArgumentParser(description="m-landing snapshot and mail retry")
    parser.add_argument("--snapshot", action="store_true",
                        help="write the approved ideas snapshot to SD")
    parser.add_argument("--retry-mail", action="store_true",
                        help="retry due Gmail notifications")
    args = parser.parse_args(argv)
    if not args.snapshot and not args.retry_mail:
        parser.error("choose --snapshot and/or --retry-mail")
    store = IdeaStore(DEFAULT_ROOT)
    if args.snapshot:
        count = store.snapshot(SNAPSHOT_PATH)
        print("snapshot ideas=%d path=%s" % (count, SNAPSHOT_PATH))
    if args.retry_mail:
        sent = Mailer(store).retry_pending()
        print("mail retry delivered=%d" % sent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
