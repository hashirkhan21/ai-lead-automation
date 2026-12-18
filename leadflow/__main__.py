"""CLI: python -m leadflow --inbox sample_data/inbox --out output"""
from __future__ import annotations

import argparse
import imaplib
import os
import socket
import ssl
from pathlib import Path

from .llm import LLMClient, LLMError
from .pipeline import RunConfig, processed_ids, run
from .sources import read_folder, read_imap


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Triage an inbox into a scored lead sheet and reply drafts.")
    p.add_argument("--inbox", help="folder of .eml files (demo mode)")
    p.add_argument("--imap", action="store_true", help="read the last IMAP_SINCE_DAYS of mail (read-only) from IMAP_HOST / IMAP_USER / IMAP_PASSWORD")
    p.add_argument("--out", default="output", help="output folder")
    p.add_argument("--signature", default=os.getenv("LEADFLOW_SIGNATURE", "The Team"))
    p.add_argument("--from-addr", default=os.getenv("LEADFLOW_FROM", "hello@youragency.example"))
    p.add_argument("--webhook", default=os.getenv("LEADFLOW_WEBHOOK_URL", ""), help="Slack/Zapier/n8n webhook for hot leads")
    p.add_argument("--reprocess", action="store_true", help="ignore the processed-message state")
    args = p.parse_args(argv)

    if args.webhook and not args.webhook.startswith(("https://", "http://")):
        p.error(f"--webhook must be an http(s) URL, got {args.webhook!r}")  # else every hot-lead alert fails
    if args.imap and args.inbox:
        p.error("give --inbox FOLDER or --imap, not both")
    if args.imap:
        missing = [v for v in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD") if not os.getenv(v)]
        if missing:
            p.error(f"--imap needs {', '.join(missing)} set (see .env.example)")
        for var in ("IMAP_SINCE_DAYS", "IMAP_PORT"):
            if not os.getenv(var, "1").isdigit() or int(os.getenv(var, "1")) < 1:
                p.error(f"{var} must be a whole number of 1 or more")
        emails = read_imap(os.environ["IMAP_HOST"], os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"],
                           mailbox=os.getenv("IMAP_MAILBOX", "INBOX"), since_days=int(os.getenv("IMAP_SINCE_DAYS", "7")),
                           port=int(os.getenv("IMAP_PORT", "993")),
                           skip_ids=set() if args.reprocess else processed_ids(args.out))
    elif args.inbox:
        if not Path(args.inbox).is_dir():
            p.error(f"--inbox {args.inbox!r} is not a folder")
        emails = read_folder(args.inbox)
    else:
        p.error("give --inbox FOLDER or --imap")

    try:
        llm = LLMClient()
    except LLMError as exc:
        p.error(str(exc))
    try:  # checked before any mail is read (reading is lazy) or any model is called
        Path(args.out).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        p.error(f"--out {args.out!r} can't be used as the output folder: {exc.strerror or exc}")
    if args.imap and args.from_addr.endswith(".example"):
        print(f"  ! drafts will say From: {args.from_addr}; set LEADFLOW_FROM or --from-addr to your address")
    print(f"leadflow: backend={llm.config.provider}{' (' + llm.config.model + ')' if llm.config.model else ''}")
    try:
        r = run(emails, llm, RunConfig(Path(args.out), args.signature, args.from_addr, args.webhook, args.reprocess))
    except (imaplib.IMAP4.error, ConnectionError, TimeoutError, socket.gaierror, ssl.SSLError) as exc:
        # wrong password, unknown host, refused or timed-out connection
        p.exit(1, f"leadflow: could not read the mailbox: {exc}\n"
                  "Mail handled before the error is saved in the sheet; the rest is read on the next run.\n")
    print(
        f"\nprocessed {r.processed}, skipped {r.skipped} already seen, {r.drafts} drafts, {r.alerts} alerts"
        f"{f' ({r.alerts_failed} failed, tried again next run)' if r.alerts_failed else ''}"
        f"{f', {r.alerts_resent} earlier alerts resent' if r.alerts_resent else ''}"
        f"{f', {r.automated} automated (not replied to)' if r.automated else ''}"
        f"{f', {r.failed} emails failed (retried next run)' if r.failed else ''} "
        f"in {r.seconds:.2f}s\ncategories: {dict(r.by_category)}\nleads by priority: {dict(r.by_priority)}\n"
        f"sheet: {Path(args.out) / 'leads.csv'}  drafts: {Path(args.out) / 'drafts'}/"
    )


if __name__ == "__main__":
    main()
