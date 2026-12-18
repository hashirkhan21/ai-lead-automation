"""CLI: python -m leadflow --inbox sample_data/inbox --out output"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from .llm import LLMClient
from .pipeline import RunConfig, run
from .sources import read_folder, read_imap


def main() -> None:
    p = argparse.ArgumentParser(description="Triage an inbox into a scored lead sheet and reply drafts.")
    p.add_argument("--inbox", help="folder of .eml files (demo mode)")
    p.add_argument("--imap", action="store_true", help="read unseen mail from IMAP_HOST / IMAP_USER / IMAP_PASSWORD")
    p.add_argument("--out", default="output", help="output folder")
    p.add_argument("--signature", default=os.getenv("LEADFLOW_SIGNATURE", "The Team"))
    p.add_argument("--from-addr", default=os.getenv("LEADFLOW_FROM", "hello@youragency.example"))
    p.add_argument("--webhook", default=os.getenv("LEADFLOW_WEBHOOK_URL", ""), help="Slack/Zapier/n8n webhook for hot leads")
    p.add_argument("--reprocess", action="store_true", help="ignore the processed-message state")
    args = p.parse_args()

    if args.imap:
        emails = read_imap(os.environ["IMAP_HOST"], os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
    elif args.inbox:
        emails = read_folder(args.inbox)
    else:
        p.error("give --inbox FOLDER or --imap")

    llm = LLMClient()
    print(f"leadflow: backend={llm.config.provider}{' (' + llm.config.model + ')' if llm.config.model else ''}")
    r = run(emails, llm, RunConfig(Path(args.out), args.signature, args.from_addr, args.webhook, args.reprocess))
    print(
        f"\nprocessed {r.processed}, skipped {r.skipped} already seen, {r.drafts} drafts, {r.alerts} alerts"
        f"{f' ({r.alerts_failed} failed)' if r.alerts_failed else ''} "
        f"in {r.seconds:.2f}s\ncategories: {dict(r.by_category)}\nleads by priority: {dict(r.by_priority)}\n"
        f"sheet: {Path(args.out) / 'leads.csv'}  drafts: {Path(args.out) / 'drafts'}/"
    )


if __name__ == "__main__":
    main()
