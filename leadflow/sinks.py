"""Where results go: a lead sheet (CSV), reply drafts (.eml), and an optional webhook."""
from __future__ import annotations

import csv
import json
from email.message import EmailMessage
from pathlib import Path

import httpx

from .models import Email, LeadAnalysis

SHEET_COLUMNS = [
    "message_id", "received_at", "sender_name", "sender_email", "reply_to", "subject", "category", "priority", "score",
    "company", "contact_role", "need", "budget_usd", "timeline", "urgency", "decision_maker",
    "next_action", "score_reasons", "analyzed_by", "draft_file",
]


NUMERIC_COLUMNS = {"score", "budget_usd"}
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value) -> str:
    """Stop email text being run as a spreadsheet formula when the sheet is opened.

    Subjects, names and the model's summary come from strangers' emails; a cell such as
    ``=HYPERLINK("http://evil", "Click")`` would be live in Excel or Google Sheets.
    A leading apostrophe makes the cell plain text and is not shown.
    """
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


class LeadSheet:
    """A CSV 'sheet' with upsert by message_id, so re-runs never duplicate rows.

    Swap this class for a Google Sheets / Airtable / HubSpot writer with the same
    ``upsert`` method to push leads into a client's own tools.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.rows: dict[str, dict] = {}
        self.extra_columns: list[str] = []   # columns a person added (status, owner, notes...): kept as they are
        if self.path.exists():
            with self.path.open(newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                self.extra_columns = [c for c in reader.fieldnames or [] if c and c not in SHEET_COLUMNS]
                self.rows = {r["message_id"]: r for r in reader}

    def upsert(self, mail: Email, a: LeadAnalysis, draft_file: str = "") -> None:
        kept = {c: v for c, v in self.rows.get(mail.message_id, {}).items() if c in self.extra_columns}
        self.rows[mail.message_id] = kept | {
            "message_id": mail.message_id,
            "received_at": mail.received_at,
            "sender_name": mail.sender_name,
            "sender_email": mail.sender_email,
            "reply_to": mail.reply_to,
            "subject": mail.subject,
            "category": a.category,
            "priority": a.priority,
            "score": a.score,
            "company": a.company,
            "contact_role": a.contact_role,
            "need": a.need,
            "budget_usd": a.budget_usd if a.budget_usd is not None else "",
            "timeline": a.timeline,
            "urgency": a.urgency,
            "decision_maker": a.decision_maker,
            "next_action": a.next_action,
            "score_reasons": "; ".join(a.score_reasons),
            "analyzed_by": a.analyzed_by,
            "draft_file": draft_file,
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(self.rows.values(), key=lambda r: -int(r["score"] or 0))
        with self.path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS + self.extra_columns, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows({k: v if k in NUMERIC_COLUMNS or k in self.extra_columns else safe_cell(v) for k, v in r.items()} for r in rows)


def write_draft(folder: str | Path, mail: Email, body: str, from_addr: str) -> str:
    """Save a reply as an .eml draft. Nothing is sent: a person reviews and sends it."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = mail.reply_address
    msg["Subject"] = mail.subject if mail.subject.lower().startswith("re:") else f"Re: {mail.subject}"
    msg["In-Reply-To"] = f"<{mail.message_id}>"
    msg["X-Leadflow-Status"] = "draft - review before sending"
    msg.set_content(body, cte="8bit")
    safe = "".join(c if c.isalnum() else "_" for c in mail.message_id)[:60]
    path = folder / f"{safe}.eml"
    path.write_bytes(bytes(msg))
    return path.name


def notify_webhook(url: str, mail: Email, a: LeadAnalysis) -> bool:
    """Post hot leads to Slack / Teams / Discord / Zapier / n8n (any JSON webhook).

    Returns False instead of raising when the webhook is down or rejects the
    post, so one broken alert never stops the rest of the inbox being processed.
    The lead is still in the sheet either way.
    """
    text = (
        f":fire: Hot lead ({a.score}/100): {mail.sender_name}"
        f"{' at ' + a.company if a.company else ''} - {a.need}. "
        f"Budget: {('$' + format(a.budget_usd, ',')) if a.budget_usd else 'not stated'}. Next: {a.next_action}"
    )
    try:
        httpx.post(url, json={"text": text, "lead": json.loads(json.dumps(a.to_dict()))}, timeout=10).raise_for_status()
    except httpx.HTTPError as exc:
        print(f"  ! webhook alert failed for {mail.message_id}: {exc}")
        return False
    return True
