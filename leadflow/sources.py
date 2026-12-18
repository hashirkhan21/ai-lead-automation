"""Where emails come from: a folder of .eml files (demo) or an IMAP mailbox."""
from __future__ import annotations

import email
import email.policy
import imaplib
import re
from email.utils import parseaddr
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator

from .models import Email


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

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


def _parse(raw: bytes, fallback_id: str) -> Email:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(msg.get("From", ""))
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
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
        received_at=msg.get("Date", ""),
        reply_to=reply_to,
        automated=automated_reason(msg, addr, reply_to),
    )


def read_folder(folder: str | Path) -> Iterator[Email]:
    for path in sorted(Path(folder).glob("*.eml")):
        yield _parse(path.read_bytes(), path.stem)


def read_imap(host: str, user: str, password: str, mailbox: str = "INBOX", limit: int = 50) -> Iterator[Email]:
    """Read unseen messages over IMAP (read-only; does not mark them as read)."""
    conn = imaplib.IMAP4_SSL(host)
    try:
        conn.login(user, password)
        conn.select(mailbox, readonly=True)
        _, data = conn.search(None, "UNSEEN")
        ids = data[0].split()[-limit:]
        for num in ids:
            _, parts = conn.fetch(num, "(BODY.PEEK[])")
            yield _parse(parts[0][1], num.decode())
    finally:
        conn.logout()
