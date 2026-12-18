"""IMAP reading with a fake server (no network)."""
import imaplib

import pytest

from leadflow import sources
from leadflow.sources import read_imap

SEEN = b"From: Sam <sam@acme.com>\r\nSubject: Need a quote\r\nMessage-ID: <q1@acme.com>\r\n\r\nWe need a chatbot.\r\n"
NO_ID = b"From: Ana <ana@x.example>\r\nSubject: Hello\r\n\r\nHi there.\r\n"


class FakeIMAP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout, self.calls = host, port, timeout, []
        self.mail = {b"41": SEEN, b"42": NO_ID}
        FakeIMAP.instances.append(self)

    def login(self, user, password):
        self.calls.append(("login", user))

    def select(self, mailbox, readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return ("OK", [b"2"]) if mailbox == "INBOX" else ("NO", [b"no such mailbox"])

    def uid(self, command, *args):
        self.calls.append(("uid", command) + args)
        if command == "SEARCH":
            return "OK", [b" ".join(self.mail)]
        return "OK", [(b"1 (UID " + args[0] + b" BODY[] {99}", self.mail[args[0]]), b")"]

    def logout(self):
        self.calls.append(("logout",))


@pytest.fixture
def fake(monkeypatch):
    FakeIMAP.instances.clear()
    monkeypatch.setattr(sources.imaplib, "IMAP4_SSL", FakeIMAP)
    return FakeIMAP


def test_reads_recent_mail_read_only_including_already_opened(fake):
    mails = list(read_imap("imap.example.com", "me", "pw", since_days=3))
    conn = fake.instances[0]
    assert conn.timeout == 30 and conn.port == 993
    assert ("select", "INBOX", True) in conn.calls
    search = next(c for c in conn.calls if c[:2] == ("uid", "SEARCH"))
    assert "SINCE" in search and "UNSEEN" not in search  # opened mail is still triaged
    assert all("PEEK" in c[3] for c in conn.calls if c[:2] == ("uid", "FETCH"))
    assert [m.message_id for m in mails] == ["q1@acme.com", "imap-uid-42"]  # stable id without Message-ID
    assert conn.calls[-1] == ("logout",)


def test_missing_mailbox_is_an_error_and_still_logs_out(fake):
    with pytest.raises(imaplib.IMAP4.error, match="Archive"):
        list(read_imap("imap.example.com", "me", "pw", mailbox="Archive"))
    assert fake.instances[0].calls[-1] == ("logout",)


def test_cli_reports_mailbox_errors_without_a_traceback(fake, monkeypatch, tmp_path, capsys):
    from leadflow.__main__ import main

    def refuse(self, user, password):
        raise imaplib.IMAP4.error("AUTHENTICATIONFAILED Invalid credentials")

    monkeypatch.setattr(FakeIMAP, "login", refuse)
    for k, v in {"IMAP_HOST": "imap.example.com", "IMAP_USER": "me", "IMAP_PASSWORD": "pw", "LLM_PROVIDER": "offline"}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as exit_:
        main(["--imap", "--out", str(tmp_path)])
    assert exit_.value.code == 1
    assert "could not read the mailbox: AUTHENTICATIONFAILED" in capsys.readouterr().err

    monkeypatch.setenv("IMAP_SINCE_DAYS", "a week")
    with pytest.raises(SystemExit):
        main(["--imap", "--out", str(tmp_path)])
    assert "IMAP_SINCE_DAYS must be a whole number" in capsys.readouterr().err
