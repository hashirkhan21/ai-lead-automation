"""The automation: inbox -> triage -> score -> sheet + drafts + alerts."""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .analyzer import analyze, score_lead
from .drafter import draft_reply
from .llm import LLMClient
from .models import Email, LeadAnalysis
from .sinks import LeadSheet, notify_webhook, resend_failed_alerts, write_draft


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
    alerts_resent: int = 0           # alerts that failed on an earlier run and went through this time
    failed: int = 0
    automated: int = 0               # auto-replies, bounces and list mail: logged only
    by_category: Counter = field(default_factory=Counter)
    by_priority: Counter = field(default_factory=Counter)
    seconds: float = 0.0


def processed_ids(out_dir: str | Path) -> set[str]:
    """Message ids handled by earlier runs into this output folder."""
    path = Path(out_dir) / ".processed.json"
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text()))
    except (json.JSONDecodeError, TypeError):
        # Damaged state file: the sheet lists every handled email too, so nothing is re-alerted.
        print(f"  ! {path} is damaged; using the message ids in leads.csv instead")
        return set(LeadSheet(Path(out_dir) / "leads.csv").rows)


def run(emails: Iterable[Email], llm: LLMClient, cfg: RunConfig) -> RunReport:
    t0 = time.perf_counter()
    out = Path(cfg.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    state_path = out / ".processed.json"
    seen: set[str] = processed_ids(out) if not cfg.reprocess else set()
    sheet = LeadSheet(out / "leads.csv")
    report = RunReport()

    def checkpoint() -> None:
        sheet.save()
        tmp = state_path.with_name(state_path.name + ".tmp")
        tmp.write_text(json.dumps(sorted(seen)))
        os.replace(tmp, state_path)  # never a half-written file, even if the run is killed here

    try:
        if cfg.webhook_url:
            sent, still = resend_failed_alerts(cfg.webhook_url, sheet)
            report.alerts_resent, report.alerts_failed = sent, still
        for mail in emails:
            if mail.message_id in seen:
                report.skipped += 1
                continue
            try:
                draft_file, alert = "", ""
                if mail.automated:  # logged, but no model call, no draft and no alert
                    a = score_lead(LeadAnalysis("other", f"Automated message ({mail.automated})", analyzed_by="headers"))
                    a.next_action = "No reply: automated message"
                    report.automated += 1
                    body = None
                else:
                    a = analyze(mail, llm)
                    body = draft_reply(mail, a, llm, cfg.signature)
                if body:
                    draft_file = write_draft(out / "drafts", mail, body, cfg.from_addr)
                    report.drafts += 1
                if a.priority == "hot" and cfg.webhook_url:
                    if notify_webhook(cfg.webhook_url, mail, a):
                        report.alerts += 1
                        alert = "sent"
                    else:
                        report.alerts_failed += 1
                        alert = "failed"
            except Exception as exc:  # one bad email must not stop the inbox; it is retried next run
                report.failed += 1
                print(f"  ! failed on {mail.message_id} ({mail.subject[:50]!r}), will retry next run: {exc!r}")
                continue
            sheet.upsert(mail, a, draft_file, alert)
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
