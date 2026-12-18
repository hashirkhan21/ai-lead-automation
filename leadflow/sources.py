"""Where emails come from: a folder of .eml files (demo) or an IMAP mailbox."""
from __future__ import annotations

import email
import email.policy
import imaplib
from email.utils import parseaddr
from pathlib import Path
from typing import Iterator

from .models import Email


def _parse(raw: bytes, fallback_id: str) -> Email:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(msg.get("From", ""))
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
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
