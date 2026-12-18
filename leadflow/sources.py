"""Where emails come from: a folder of .eml files (demo) or an IMAP mailbox."""
from __future__ import annotations

import email
import email.policy
import imaplib
from datetime import date, timedelta
import re
from email.utils import parseaddr, parsedate_to_datetime
from datetime import timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Collection, Iterator

from .models import Email


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol",
             "blockquote", "pre", "dt", "dd", "hr", "section", "article"}
    CELL = {"td", "th"}   # web-form mails send fields as table rows: "<td>Name</td><td>Sam</td>"

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in self.CELL:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    lines = [" ".join(l.split()) for l in "".join(p.parts).splitlines()]
    return "\n".join(l for l in lines if l)


# Only bounce senders: a no-reply address alone is not enough (web forms and spam use them too).
_ROBOT_SENDERS = ("mailer-daemon@", "postmaster@")
_AUTO_SUBJECT = re.compile(r"^(automatic reply|auto(?:matic)?[- ]?reply|out of (?:the )?office|undeliverable|"
                           r"delivery status notification|mail delivery (?:failed|subsystem))\b", re.I)


def automated_reason(msg, addr: str, reply_to: str = "") -> str:
    """Name the sign that a message was sent by a machine, or return "" for a person's mail.

    Replying to an out-of-office or a bounce can start a mail loop, and newsletters are not leads,
    so these are logged but never drafted to or alerted on.
    """
    auto = str(msg.get("Auto-Submitted", "")).strip().lower()
    if auto and auto != "no":
        return f"Auto-Submitted: {auto}"
    if msg.get("X-Autoreply") or msg.get("X-Autorespond"):
        return "auto-reply header"
    if str(msg.get("Precedence", "")).strip().lower() in ("bulk", "junk", "list", "auto_reply"):
        return f"Precedence: {str(msg.get('Precedence')).strip().lower()}"
    if msg.get("List-Unsubscribe") or msg.get("List-Id"):
        return "mailing list"
    if addr.lower().startswith(_ROBOT_SENDERS) and not reply_to:
        return "bounce from a mail server"
    if _AUTO_SUBJECT.match(str(msg.get("Subject", "")).strip()):
        return "auto-reply or bounce subject"
    return ""


def iso_date(header: str) -> str:
    """RFC 2822 Date header to ISO 8601 UTC ("2026-12-07T09:15:00Z"), so the sheet sorts and filters by date.

    A date with no time zone is taken as UTC; a header that cannot be read is kept as written.
    """
    try:
        dt = parsedate_to_datetime(header)
    except (TypeError, ValueError, IndexError):
        return header.strip()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _content(part) -> str:
    """Body text; a charset Python does not know (a typo, or a rare legacy one) falls back to UTF-8
    with replacement characters rather than failing the mail on every run."""
    try:
        return part.get_content()
    except LookupError:
        data = part.get_payload(decode=True) or b""
        return data.decode("utf-8", errors="replace")


def _parse(raw: bytes, fallback_id: str) -> Email:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(msg.get("From", ""))
    part = msg.get_body(preferencelist=("plain", "html"))
    body = _content(part) if part else ""
    if part is not None and part.get_content_type() == "text/html":
        body = html_to_text(body)  # HTML-only mail (many web forms, Outlook) would otherwise be scored on tags
    reply_name, reply_to = parseaddr(msg.get("Reply-To", ""))
    reply_to = reply_to.lower() if "@" in reply_to and reply_to.lower() != addr.lower() else ""
    if reply_to and reply_name:
        name = reply_name  # a contact form sends "From: Website Form"; the person is in Reply-To
    return Email(
        message_id=(msg.get("Message-ID") or fallback_id).strip("<>"),
        sender_name=name or addr.split("@")[0],
        sender_email=addr.lower(),
        subject=msg.get("Subject", "").strip(),
        body=body.strip(),
        received_at=iso_date(str(msg.get("Date", ""))) if msg.get("Date") else "",
        reply_to=reply_to,
        automated=automated_reason(msg, addr, reply_to),
        references=" ".join(str(msg.get("References", "")).split()),
    )


def read_folder(folder: str | Path) -> Iterator[Email]:
    for path in sorted(Path(folder).glob("*.eml")):
        yield _parse(path.read_bytes(), path.stem)


def _message_ids(conn, uids: list[bytes]) -> dict[bytes, str]:
    """UID -> message id as _parse would give it, from the Message-ID headers alone."""
    _, parts = conn.uid("FETCH", b",".join(uids), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
    ids = {}
    for p in parts or []:
        if isinstance(p, tuple) and (m := re.search(rb"UID (\d+)", p[0])):
            header = email.message_from_bytes(p[1], policy=email.policy.default).get("Message-ID")
            ids[m.group(1)] = str(header).strip("<>") if header else f"imap-uid-{m.group(1).decode()}"
    return ids


def read_imap(host: str, user: str, password: str, mailbox: str = "INBOX", limit: int = 50,
              since_days: int = 7, port: int = 993, timeout: float = 30,
              skip_ids: Collection[str] = ()) -> Iterator[Email]:
    """Read the last ``since_days`` of mail over IMAP, read-only (nothing is marked as read).

    It does not search only UNSEEN: a lead someone already opened on their phone would never be
    triaged. Mail handled in an earlier run is skipped by the pipeline's processed-id state instead.
    UIDs are used, so the fallback id of a message without a Message-ID stays the same between runs.

    ``skip_ids`` are message ids already processed. Their Message-ID headers are read first (one small
    request), so ``limit`` counts only new mail: on a busy inbox the newest 50 messages may all be done
    already, and without this the older new ones would never be read.
    """
    since = (date.today() - timedelta(days=since_days)).strftime("%d-%b-%Y")
    conn = imaplib.IMAP4_SSL(host, port, timeout=timeout)
    try:
        conn.login(user, password)
        status, _ = conn.select(mailbox, readonly=True)
        if status != "OK":
            raise imaplib.IMAP4.error(f"mailbox {mailbox!r} not found")
        _, data = conn.uid("SEARCH", None, "SINCE", since)
        uids = data[0].split() if data and data[0] else []
        if skip_ids and uids:
            ids = _message_ids(conn, uids)
            uids = [u for u in uids if ids.get(u, f"imap-uid-{u.decode()}") not in skip_ids]
        uids = uids[-limit:]
        for uid in uids:
            _, parts = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw:
                yield _parse(raw, f"imap-uid-{uid.decode()}")
    finally:
        try:
            conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
