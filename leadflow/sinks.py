"""Where results go: a lead sheet (CSV), reply drafts (.eml), and an optional webhook."""
from __future__ import annotations

import csv
import email
import hashlib
import json
import os
from email.message import EmailMessage
from pathlib import Path

import httpx

from .models import Email, LeadAnalysis

SHEET_COLUMNS = [
    "message_id", "received_at", "sender_name", "sender_email", "reply_to", "subject", "category", "priority", "score",
    "company", "contact_role", "need", "budget_usd", "timeline", "urgency", "decision_maker",
    "next_action", "score_reasons", "analyzed_by", "draft_file", "alert",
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

    def upsert(self, mail: Email, a: LeadAnalysis, draft_file: str = "", alert: str = "") -> None:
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
            "alert": alert,                 # "sent", "failed" (tried again next run) or "" (no alert)
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(self.rows.values(), key=lambda r: -int(r["score"] or 0))
        # Written beside the sheet and swapped in, so a crash or Ctrl+C mid-save never leaves a cut-off sheet.
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS + self.extra_columns, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows({k: v if k in NUMERIC_COLUMNS or k in self.extra_columns else safe_cell(v) for k, v in r.items()} for r in rows)
        os.replace(tmp, self.path)


def write_draft(folder: str | Path, mail: Email, body: str, from_addr: str) -> str:
    """Save a reply as an .eml draft. Nothing is sent: a person reviews and sends it."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = mail.reply_address
    msg["Subject"] = mail.subject if mail.subject.lower().startswith("re:") else f"Re: {mail.subject}"
    msg["In-Reply-To"] = f"<{mail.message_id}>"
    # Gmail and Outlook thread by References: the original's chain plus the mail being answered.
    msg["References"] = f"{mail.references} <{mail.message_id}>".strip()
    msg["X-Leadflow-Status"] = "draft - review before sending"
    msg.set_content(body, cte="8bit")
    safe = "".join(c if c.isalnum() else "_" for c in mail.message_id)[:60]
    path = folder / f"{safe}.eml"
    if path.exists() and not _draft_answers(path, mail.message_id):
        # Another email's draft got the same name ("a.b@x" and "a_b@x", or a shared 60-character start):
        # give this one its own name instead of overwriting a draft someone may be about to send.
        path = folder / f"{safe}_{hashlib.sha1(mail.message_id.encode()).hexdigest()[:8]}.eml"
    path.write_bytes(bytes(msg))
    return path.name


def _draft_answers(path: Path, message_id: str) -> bool:
    with path.open("rb") as f:
        return email.message_from_binary_file(f).get("In-Reply-To", "").strip() == f"<{message_id}>"


def _alert_text(score, name: str, company: str, need: str, budget, next_action: str) -> str:
    raw = str(budget if budget is not None else "").strip()
    try:
        budget = f"${int(float(raw.replace(',', '').lstrip('$'))):,}" if raw else "not stated"
    except ValueError:  # edited by hand in the sheet, e.g. "5k" or "TBC": shown as written
        budget = raw
    return (f":fire: Hot lead ({score}/100): {name}{' at ' + company if company else ''} - {need}. "
            f"Budget: {budget}. Next: {next_action}")


def _post(url: str, payload: dict, label: str) -> bool:
    try:
        httpx.post(url, json=payload, timeout=10).raise_for_status()
    except httpx.HTTPError as exc:
        # The webhook URL is a secret (anyone with it can post), so only the status or error type is printed.
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        reason = f"HTTP {status}" if status else type(exc).__name__
        print(f"  ! webhook alert failed for {label}: {reason}")
        return False
    return True


def notify_webhook(url: str, mail: Email, a: LeadAnalysis) -> bool:
    """Post hot leads to Slack / Teams / Discord / Zapier / n8n (any JSON webhook).

    Returns False instead of raising when the webhook is down or rejects the
    post, so one broken alert never stops the rest of the inbox being processed.
    The lead is still in the sheet either way, marked alert=failed, and the
    next run tries that alert again (see resend_failed_alerts).
    """
    text = _alert_text(a.score, mail.sender_name, a.company, a.need, a.budget_usd, a.next_action)
    return _post(url, {"text": text, "lead": json.loads(json.dumps(a.to_dict()))}, mail.message_id)


def resend_failed_alerts(url: str, sheet: LeadSheet, skip: set[str] = frozenset()) -> tuple[int, int]:
    """Try again the alerts that failed on an earlier run, from the sheet row. Returns (sent, still_failed)."""
    sent = failed = 0
    for mid, row in sheet.rows.items():
        if row.get("alert") != "failed" or mid in skip:
            continue
        text = _alert_text(row.get("score"), row.get("sender_name", ""), row.get("company", ""),
                           row.get("need", ""), row.get("budget_usd"), row.get("next_action", ""))
        lead = {k: row.get(k, "") for k in SHEET_COLUMNS if k != "alert"}
        if _post(url, {"text": text, "lead": lead}, mid):
            row["alert"], sent = "sent", sent + 1
        else:
            failed += 1
    return sent, failed
