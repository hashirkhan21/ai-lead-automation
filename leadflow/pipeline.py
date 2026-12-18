"""The automation: inbox -> triage -> score -> sheet + drafts + alerts."""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .analyzer import analyze
from .drafter import draft_reply
from .llm import LLMClient
from .models import Email
from .sinks import LeadSheet, notify_webhook, write_draft


@dataclass
class RunConfig:
    out_dir: Path
    signature: str = "Hashir"
    from_addr: str = "hello@youragency.example"
    webhook_url: str = ""
    reprocess: bool = False
    checkpoint_every: int = 10       # save the sheet and processed ids every N emails


@dataclass
class RunReport:
    processed: int = 0
    skipped: int = 0
    drafts: int = 0
    alerts: int = 0
    alerts_failed: int = 0
    failed: int = 0
    by_category: Counter = field(default_factory=Counter)
    by_priority: Counter = field(default_factory=Counter)
    seconds: float = 0.0


def run(emails: Iterable[Email], llm: LLMClient, cfg: RunConfig) -> RunReport:
    t0 = time.perf_counter()
    out = Path(cfg.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    state_path = out / ".processed.json"
    seen: set[str] = set(json.loads(state_path.read_text())) if state_path.exists() and not cfg.reprocess else set()
    sheet = LeadSheet(out / "leads.csv")
    report = RunReport()

    def checkpoint() -> None:
        sheet.save()
        state_path.write_text(json.dumps(sorted(seen)))

    try:
        for mail in emails:
            if mail.message_id in seen:
                report.skipped += 1
                continue
            try:
                a = analyze(mail, llm)
                draft_file = ""
                body = draft_reply(mail, a, llm, cfg.signature)
                if body:
                    draft_file = write_draft(out / "drafts", mail, body, cfg.from_addr)
                    report.drafts += 1
                if a.priority == "hot" and cfg.webhook_url:
                    if notify_webhook(cfg.webhook_url, mail, a):
                        report.alerts += 1
                    else:
                        report.alerts_failed += 1
            except Exception as exc:  # one bad email must not stop the inbox; it is retried next run
                report.failed += 1
                print(f"  ! failed on {mail.message_id} ({mail.subject[:50]!r}), will retry next run: {exc!r}")
                continue
            sheet.upsert(mail, a, draft_file)
            seen.add(mail.message_id)
            report.processed += 1
            report.by_category[a.category] += 1
            if a.category == "sales_lead":
                report.by_priority[a.priority] += 1
            print(f"  {a.category:<12} {a.priority:<5} {a.score:>3}  {mail.sender_name}: {mail.subject}")
            if report.processed % cfg.checkpoint_every == 0:
                checkpoint()
    finally:
        # saved even if the run is interrupted, so a re-run never re-sends alerts for handled mail
        checkpoint()
    report.seconds = time.perf_counter() - t0
    return report
