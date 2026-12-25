import json
from pathlib import Path

import pytest

from leadflow.analyzer import analyze, rule_based_analysis, score_lead
from leadflow.llm import LLMClient, LLMConfig, LLMError, extract_json
from leadflow.models import Email, LeadAnalysis
from leadflow.pipeline import RunConfig, run
from leadflow.sources import read_folder

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "sample_data" / "inbox"
LABELS = json.loads((ROOT / "sample_data" / "labels.json").read_text())


class FakeLLM(LLMClient):
    """Stands in for a real model: returns canned JSON / text."""

    def __init__(self, reply: str | Exception):
        self.config = LLMConfig(provider="fake", model="fake")
        self.reply = reply

    def complete(self, system, user, max_tokens=1024):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def offline() -> LLMClient:
    return LLMClient(LLMConfig(provider="offline"))


def test_sample_inbox_categories_match_labels():
    emails = list(read_folder(INBOX))
    assert len(emails) == 10
    for e in emails:
        assert rule_based_analysis(e).category == LABELS[e.message_id], e.subject


def test_scoring_is_explainable_and_bounded():
    a = score_lead(LeadAnalysis(category="sales_lead", summary="", company="Acme", need="build a support chatbot",
                                budget_usd=20000, urgency="high", decision_maker=True))
    assert a.score == 100 and a.priority == "hot"
    assert any("budget" in r for r in a.score_reasons)
    cold = score_lead(LeadAnalysis(category="sales_lead", summary="", need="ideas"))
    assert cold.priority == "cold"
    assert score_lead(LeadAnalysis(category="spam", summary="")).score == 0


def test_budget_ranges_take_lower_bound():
    e = Email("x", "A", "a@b.example", "Quote", "Budget is $5,000 - $8,000.\n\nA\nCEO, B")
    assert rule_based_analysis(e).budget_usd == 5000
    e2 = Email("y", "A", "a@b.example", "Quote", "We can spend $12k on this.")
    assert rule_based_analysis(e2).budget_usd == 12000


def test_llm_json_is_used_and_scored_in_code():
    reply = '```json\n{"category": "sales_lead", "summary": "Wants a bot", "company": "Acme", "need": "customer support chatbot",' \
            ' "budget_usd": 9000, "urgency": "medium", "decision_maker": true, "score": 1}\n```'
    e = Email("m1", "Ann", "ann@acme.example", "Bot", "We need a bot.")
    a = analyze(e, FakeLLM(reply))
    assert a.analyzed_by == "llm" and a.company == "Acme"
    assert a.score == 20 + 20 + 12 + 15 + 5 + 10  # the model's own "score" is ignored


def test_llm_failure_falls_back_to_rules():
    e = Email("m2", "Ann", "ann@acme.example", "Login not working", "I get an error when I log in.")
    a = analyze(e, FakeLLM(LLMError("timeout")))
    assert a.analyzed_by == "rules" and a.category == "support"


def test_extract_json_rejects_non_json():
    with pytest.raises(LLMError):
        extract_json("sorry, I can't help")


def test_pipeline_is_idempotent(tmp_path):
    cfg = RunConfig(out_dir=tmp_path, signature="Test")
    first = run(read_folder(INBOX), offline(), cfg)
    second = run(read_folder(INBOX), offline(), cfg)
    assert first.processed == 10 and first.drafts == 8  # no replies to spam or vendor pitches
    assert second.processed == 0 and second.skipped == 10
    rows = (tmp_path / "leads.csv").read_text().strip().splitlines()
    assert len(rows) == 11  # header + 10, no duplicates
    assert len(list((tmp_path / "drafts").glob("*.eml"))) == 8


def test_real_provider_requires_model():
    with pytest.raises(LLMError):
        LLMClient(LLMConfig(provider="anthropic", model=""))


def test_broken_webhook_does_not_stop_the_run(tmp_path, monkeypatch):
    import httpx

    posted = []

    def down(url, **kwargs):
        posted.append(url)
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "post", down)
    cfg = RunConfig(out_dir=tmp_path, signature="Test", webhook_url="https://hooks.example/lead")
    r = run(read_folder(INBOX), offline(), cfg)
    assert r.processed == 10  # every email still triaged and written to the sheet
    assert r.alerts == 0 and r.alerts_failed == 3 == len(posted)  # one try per hot lead
    assert len((tmp_path / "leads.csv").read_text().strip().splitlines()) == 11


def test_webhook_alert_success_is_counted(tmp_path, monkeypatch):
    import httpx

    def ok(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", ok)
    r = run(read_folder(INBOX), offline(), RunConfig(out_dir=tmp_path, webhook_url="https://hooks.example/lead"))
    assert r.alerts == 3 and r.alerts_failed == 0


def test_loosely_typed_model_output_is_normalised():
    reply = ('{"category": "Sales Lead", "summary": null, "company": null, "need": "lead scoring pipeline", '
             '"budget_usd": "$12k", "urgency": "High", "decision_maker": "false"}')
    a = analyze(Email("m3", "Bo", "bo@x.example", "Leads", "..."), FakeLLM(reply))
    assert a.category == "sales_lead" and a.urgency == "high"
    assert a.decision_maker is False  # the string "false" must not count as a decision maker
    assert a.budget_usd == 12000 and a.company == "" and a.summary == ""
    assert not any("decision maker" in r for r in a.score_reasons)


@pytest.mark.parametrize("raw, expected", [
    (15000, 15000), (7500.0, 7500), ("8000", 8000), ("$5,500", 5500), ("3.5k", 3500),
    ("not stated", None), ("", None), (-1, None), (True, None), (None, None),
])
def test_budget_values_from_a_model(raw, expected):
    assert LeadAnalysis(category="sales_lead", summary="", budget_usd=raw).validate().budget_usd == expected


@pytest.mark.parametrize("argv, env, message", [
    (["--imap"], {}, "IMAP_HOST, IMAP_USER, IMAP_PASSWORD"),
    (["--imap"], {"IMAP_HOST": "imap.example", "IMAP_USER": "me"}, "IMAP_PASSWORD"),
    (["--inbox", "no/such/folder"], {}, "is not a folder"),
    (["--inbox", str(INBOX), "--imap"], {}, "not both"),
    (["--inbox", str(INBOX)], {"LLM_PROVIDER": "anthropic"}, "LLM_MODEL"),
    (["--inbox", str(INBOX), "--webhook", "hooks.zapier.com/x"], {}, "--webhook must be an http(s) URL"),
    (["--inbox", str(INBOX), "--out", str(INBOX / "01-lead-001.eml")], {}, "can't be used as the output folder"),
])
def test_cli_explains_bad_config(monkeypatch, capsys, argv, env, message):
    from leadflow.__main__ import main

    for var in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD", "LLM_PROVIDER", "LLM_MODEL"):
        monkeypatch.delenv(var, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_drafts_go_to_the_reply_to_address(tmp_path):
    # Website contact forms send from a no-reply address and put the visitor in Reply-To.
    raw = (b"From: Website Form <no-reply@forms.example>\r\nReply-To: Lena Fox <lena@foxdesign.example>\r\n"
           b"Subject: Need a quote for a booking chatbot\r\nMessage-ID: <form-1@forms.example>\r\n\r\n"
           b"We are looking for help to build a chatbot. Budget $4,000.\r\n")
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "form.eml").write_bytes(raw)
    mail = next(read_folder(tmp_path / "in"))
    assert mail.reply_to == "lena@foxdesign.example" and mail.reply_address == "lena@foxdesign.example"
    assert mail.automated == ""  # a no-reply sender with a person in Reply-To is still a person's message
    run([mail], offline(), RunConfig(out_dir=tmp_path / "out"))
    draft = next((tmp_path / "out" / "drafts").glob("*.eml")).read_text()
    assert "To: lena@foxdesign.example" in draft and "Hi Lena," in draft
    assert "lena@foxdesign.example" in (tmp_path / "out" / "leads.csv").read_text()


def test_reply_to_equal_to_sender_is_ignored():
    from leadflow.sources import _parse
    m = _parse(b"From: A <a@x.example>\r\nReply-To: a@x.example\r\nSubject: s\r\n\r\nbody", "id")
    assert m.reply_to == "" and m.reply_address == "a@x.example"


def test_html_only_email_is_read_as_text():
    from leadflow.sources import _parse
    raw = (b"From: Omar Haddad <omar@brightdental.example>\r\nSubject: Need a booking chatbot\r\n"
           b"MIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
           b"<html><head><style>p{color:red}</style></head><body><p>Hi, we are looking for help to build a "
           b"chatbot for appointment booking. Budget is $6,000 and we need it within 3 weeks.</p>"
           b"<p>Omar Haddad<br>Founder, Bright Dental</p></body></html>")
    mail = _parse(raw, "html-1")
    assert "<p>" not in mail.body and "color:red" not in mail.body
    a = rule_based_analysis(mail)
    assert a.category == "sales_lead" and a.budget_usd == 6000
    assert a.contact_role == "Founder" and a.company == "Bright Dental"  # signature lines survive as lines


def test_one_bad_email_does_not_stop_the_run_and_is_retried(tmp_path, monkeypatch):
    import leadflow.pipeline as pl

    real = pl.analyze
    bad_id = [m.message_id for m in read_folder(INBOX)][3]

    def flaky(mail, llm):
        if mail.message_id == bad_id:
            raise RuntimeError("boom")
        return real(mail, llm)

    monkeypatch.setattr(pl, "analyze", flaky)
    cfg = RunConfig(out_dir=tmp_path)
    r = run(read_folder(INBOX), offline(), cfg)
    assert r.processed == 9 and r.failed == 1
    monkeypatch.setattr(pl, "analyze", real)
    again = run(read_folder(INBOX), offline(), cfg)
    assert again.processed == 1 and again.skipped == 9  # only the failed one is picked up again


def test_progress_is_saved_when_a_run_is_interrupted(tmp_path):
    def inbox_then_crash():
        for i, mail in enumerate(read_folder(INBOX)):
            if i == 4:
                raise KeyboardInterrupt
            yield mail

    with pytest.raises(KeyboardInterrupt):
        run(inbox_then_crash(), offline(), RunConfig(out_dir=tmp_path))
    assert len(json.loads((tmp_path / ".processed.json").read_text())) == 4
    assert len((tmp_path / "leads.csv").read_text().strip().splitlines()) == 5  # header + 4


def test_sheet_cells_cannot_become_formulas(tmp_path):
    from leadflow.sinks import LeadSheet, safe_cell

    assert safe_cell('=HYPERLINK("http://x","hi")').startswith("'=")
    assert safe_cell("+1 555") == "'+1 555" and safe_cell("@SUM(A1)") == "'@SUM(A1)"
    assert safe_cell("Hello") == "Hello" and safe_cell(None) == ""
    mail = Email("m1", "=cmd|' /C calc'!A0", "a@b.com", "-2+3 quote request", "body", "")
    a = score_lead(rule_based_analysis(mail))
    sheet = LeadSheet(tmp_path / "leads.csv")
    sheet.upsert(mail, a)
    sheet.save()
    sheet.save()  # saving twice must not stack apostrophes
    sheet = LeadSheet(tmp_path / "leads.csv")
    sheet.save()
    row = LeadSheet(tmp_path / "leads.csv").rows["m1"]
    assert row["sender_name"] == "'=cmd|' /C calc'!A0"
    assert row["subject"] == "'-2+3 quote request"
    assert int(row["score"]) == a.score


AUTO_MAILS = {
    "ooo.eml": "From: Dana <dana@acme.com>\nSubject: Automatic reply: Website project\nAuto-Submitted: auto-replied\n"
               "Message-ID: <ooo@acme.com>\n\nI am out of office until Monday. We need a chatbot, budget $9k.\n",
    "bounce.eml": "From: MAILER-DAEMON@mail.example.com\nSubject: Undeliverable: Re: your quote\nMessage-ID: <b@x>\n\n"
                  "Delivery failed.\n",
    "news.eml": "From: Weekly <news@tools.example>\nSubject: Build faster with our platform\nList-Unsubscribe: <mailto:u@x>\n"
                "Message-ID: <n@x>\n\nWe help you build and automate. Budget friendly!\n",
    "person.eml": "From: Sam <sam@acme.com>\nSubject: Need a quote\nMessage-ID: <p@acme.com>\n\n"
                  "We are looking for help to build a chatbot, budget $8k, ASAP.\n\nSam\nCEO, Acme\n",
}


def test_automated_mail_is_logged_but_never_drafted_or_alerted(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for name, text in AUTO_MAILS.items():
        (inbox / name).write_text(text)
    mails = {m.message_id: m for m in read_folder(inbox)}
    assert mails["ooo@acme.com"].automated.startswith("Auto-Submitted")
    assert mails["b@x"].automated and mails["n@x"].automated == "mailing list"
    assert mails["p@acme.com"].automated == ""

    posted = []
    monkeypatch.setattr("leadflow.sinks.httpx.post", lambda *a, **k: posted.append(k) or _Ok())
    report = run(read_folder(inbox), LLMClient(LLMConfig(provider="offline")),
                 RunConfig(tmp_path / "out", webhook_url="https://hooks.example/x"))
    assert report.processed == 4 and report.automated == 3 and report.drafts == 1
    drafts = [p.name for p in (tmp_path / "out" / "drafts").iterdir()]
    assert drafts == ["p_acme_com.eml"]
    assert len(posted) <= 1  # only the real lead can alert


class _Ok:
    def raise_for_status(self):
        return None


@pytest.mark.parametrize("name, expected", [
    ("Jane Smith", "Jane"), ("Smith, Jane", "Jane"), ('"Jane Smith"', "Jane"), ("JANE SMITH", "Jane"),
    ("jane", "Jane"), ("jane.smith42", "there"), ("info", "there"), ("Website Form", "there"), ("", "there"), ("  ", "there"),
    ("Anne-Marie O'Neil", "Anne-Marie"), ("José García", "José"), ("12345", "there"), ("a@b.com", "there"),
    ("McDonald, Ronald", "Ronald"), ("DeShawn Lee", "DeShawn"),
    ("Dr. Jane Doe", "Jane"), ("MR JOHN SMITH", "John"), ("Prof Ana López", "Ana"), ("Ms", "there"),
    ("Dr.", "there"), ("Doctor Who", "Doctor"),
])
def test_greeting_name(name, expected):
    from leadflow.drafter import greeting_name
    assert greeting_name(name) == expected


def test_non_lead_mail_gets_no_sales_pitch():
    from leadflow.drafter import template_draft
    mail = Email("o1", "Ravi Patel", "ravi@x.example", "Thanks for the talk yesterday", "Great to meet you.")
    other = template_draft(mail, LeadAnalysis("other", ""), "Hashir")
    assert "budget" not in other.lower() and "kind of work we do" not in other and other.startswith("Hi Ravi,")
    lead = template_draft(mail, LeadAnalysis("sales_lead", ""), "Hashir")
    assert "budget range" in lead


def test_model_draft_wrapping_is_removed():
    from leadflow.drafter import clean_model_draft, draft_reply

    raw = "Here's a draft reply:\n\n```\nSubject: Re: Chatbot\n\nHi Sam,\n\nThanks for writing.\n\nBest,\nHashir\n```"
    assert clean_model_draft(raw) == "Hi Sam,\n\nThanks for writing.\n\nBest,\nHashir"
    fenced = "```text\nSubject: Quote\nHi Sam,\nThanks for the details.\n```"
    assert clean_model_draft(fenced) == "Hi Sam,\nThanks for the details."
    assert clean_model_draft("Hi Sam, here's my reply: yes.") == "Hi Sam, here's my reply: yes."

    class Blank(LLMClient):
        def __init__(self):
            self.config = LLMConfig(provider="fake", model="fake")

        def complete(self, *a, **k):
            return "```\n```"

    mail = Email("m", "Sam Lee", "sam@acme.com", "Need a chatbot", "We want a chatbot.")
    body = draft_reply(mail, LeadAnalysis("sales_lead", ""), Blank(), "Hashir")
    assert body.startswith("Hi Sam,") and "Hashir" in body  # empty model output falls back to the template


def test_columns_added_by_a_person_survive_reruns(tmp_path):
    import csv as _csv
    out = tmp_path / "out"
    run(read_folder(INBOX), offline(), RunConfig(out_dir=out))
    sheet = out / "leads.csv"
    with sheet.open(newline="") as f:
        rows = list(_csv.DictReader(f))
    header = list(rows[0]) + ["status", "owner"]
    rows[0].update(status="called", owner="Hashir")
    with sheet.open("w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=header, restval="")
        w.writeheader()
        w.writerows(rows)
    run(read_folder(INBOX), offline(), RunConfig(out_dir=out, reprocess=True))  # every lead is rewritten
    with sheet.open(newline="") as f:
        after = {r["message_id"]: r for r in _csv.DictReader(f)}
    assert after[rows[0]["message_id"]]["status"] == "called" and after[rows[0]["message_id"]]["owner"] == "Hashir"
    assert len(after) == len(rows)


@pytest.mark.parametrize("text,expected", [
    ("budget is $5-10k", 5000),
    ("somewhere between $5 to $10k", 5000),
    ("we have about 8,000 USD", 8000),
    ("USD 12k for the build", 12000),
    ("we pay $40/hour, total budget $6k", 6000),
    ("rate is $35 per hour", None),
    ("$2k/month retainer", 2000),
    ("a $1.5 million rollout", 1_500_000),
    ("$2M budget", 2_000_000),
    ("$1-2M range", 1_000_000),
    ("budget of 25 thousand dollars", 25_000),
])
def test_budget_phrasings(text, expected):
    from leadflow.analyzer import _first_money

    assert _first_money(text) == expected


def test_web_form_table_cells_stay_separate_words():
    from leadflow.sources import html_to_text

    html = ("<table><tr><th>Name</th><td>Sam Lee</td></tr><tr><td>Company</td><td>Acme</td></tr>"
            "<tr><td>Budget</td><td>$8,000</td></tr></table><h5>Message</h5><p>We need a chatbot ASAP.</p>")
    assert html_to_text(html).splitlines() == ["Name Sam Lee", "Company Acme", "Budget $8,000",
                                               "Message", "We need a chatbot ASAP."]


def test_drafts_quote_the_subject_without_reply_prefixes():
    from leadflow.drafter import template_draft

    lead = score_lead(LeadAnalysis(category="sales_lead", summary="", need="build a chatbot for us"))
    mail = Email(message_id="m1", sender_name="Sam Lee", sender_email="sam@acme.com",
                 subject="RE: Fwd: Chatbot quote", body="")
    assert 'your message about "Chatbot quote".' in template_draft(mail, lead, "Hashir")

    mail.subject = "Re:"
    draft = template_draft(mail, LeadAnalysis(category="other", summary=""), "Hashir")
    assert "Thanks for your email. I'll read it" in draft and '""' not in draft


@pytest.mark.parametrize("subject, topic", [
    ("Re: [EXT] Website redesign", "Website redesign"),
    ("[EXTERNAL] RE: quote", "quote"),
    ("EXTERNAL: New project", "New project"),
    ("[Project X] kickoff", "[Project X] kickoff"),
    ("External audit help", "External audit help"),
])
def test_subject_topic_drops_mail_gateway_tags(subject, topic):
    from leadflow.drafter import subject_topic
    assert subject_topic(subject) == topic


def test_failed_alerts_are_resent_on_the_next_run(tmp_path, monkeypatch):
    import csv

    import httpx

    posted = []

    def down(url, **kwargs):
        raise httpx.ConnectError("connection refused")

    def ok(url, json=None, **kwargs):
        posted.append(json)
        return httpx.Response(200, request=httpx.Request("POST", url))

    cfg = RunConfig(out_dir=tmp_path, webhook_url="https://hooks.example/lead")
    monkeypatch.setattr(httpx, "post", down)
    assert run(read_folder(INBOX), offline(), cfg).alerts_failed == 3

    monkeypatch.setattr(httpx, "post", ok)
    second = run(read_folder(INBOX), offline(), cfg)
    assert second.skipped == 10 and second.alerts_resent == 3 and second.alerts_failed == 0
    assert all(p["text"].startswith(":fire: Hot lead (") and "Budget:" in p["text"] for p in posted)
    with (tmp_path / "leads.csv").open() as f:
        alerts = [r["alert"] for r in csv.DictReader(f)]
    assert alerts.count("sent") == 3 and "failed" not in alerts

    assert run(read_folder(INBOX), offline(), cfg).alerts_resent == 0 and len(posted) == 3


@pytest.mark.parametrize("header, expected", [
    ("Mon, 07 Dec 2026 14:15:00 +0500", "2026-12-07T09:15:00Z"),
    ("7 Dec 2026 09:15:00 -0000", "2026-12-07T09:15:00Z"),
    ("sometime last week", "sometime last week"),
])
def test_received_dates_are_stored_as_utc_iso(header, expected):
    from leadflow.sources import _parse

    raw = f"From: a@b.example\r\nSubject: hi\r\nDate: {header}\r\n\r\nhello".encode()
    assert _parse(raw, "d-1").received_at == expected


def test_mail_with_an_unknown_charset_is_still_read():
    from leadflow.sources import _parse

    raw = (b"From: Sam <sam@acme.example>\r\nSubject: Chatbot\r\nContent-Type: text/plain; charset=x-unknown-8\r\n\r\n"
           b"We are looking for help to build a chatbot, budget $5k.")
    mail = _parse(raw, "cs-1")
    assert "budget $5k" in mail.body and rule_based_analysis(mail).budget_usd == 5000


def test_reply_prefixes_do_not_count_toward_the_need_or_its_scope_points():
    e = Email("re1", "Ann", "ann@acme.example", "RE: Fwd: chatbot quote", "Looking for a quote on a chatbot.")
    a = score_lead(rule_based_analysis(e))
    assert a.need == "chatbot quote"
    assert not any("clear scope" in r for r in a.score_reasons)


def test_a_damaged_state_file_falls_back_to_the_sheet(tmp_path):
    cfg = RunConfig(out_dir=tmp_path, signature="Test")
    first = run(read_folder(INBOX), offline(), cfg)
    (tmp_path / ".processed.json").write_text('["half-writ')     # as if the run was killed mid-write
    again = run(read_folder(INBOX), offline(), cfg)
    assert again.processed == 0 and again.skipped == first.processed


def test_a_failed_save_keeps_the_previous_sheet(tmp_path, monkeypatch):
    import csv

    from leadflow.sinks import LeadSheet
    run(read_folder(INBOX), offline(), RunConfig(out_dir=tmp_path, signature="Test"))
    before = (tmp_path / "leads.csv").read_text()
    sheet = LeadSheet(tmp_path / "leads.csv")

    def boom(self, rows):
        raise KeyboardInterrupt
    monkeypatch.setattr(csv.DictWriter, "writerows", boom)
    with pytest.raises(KeyboardInterrupt):
        sheet.save()
    assert (tmp_path / "leads.csv").read_text() == before


@pytest.mark.parametrize("budget, shown", [("5000", "$5,000"), ("5000.0", "$5,000"), ("$7,500", "$7,500"),
                                           ("5k", "5k"), ("TBC", "TBC"), ("", "not stated"), (None, "not stated")])
def test_alert_text_shows_a_hand_edited_budget_as_written(budget, shown):
    from leadflow.sinks import _alert_text
    assert f"Budget: {shown}." in _alert_text(80, "Ann", "Acme", "a chatbot", budget, "Call today")


@pytest.mark.parametrize("refs, expected", [
    (b"", "References: <lead-9@acme.example>"),
    (b"References: <first@ours.example>\r\n  <second@acme.example>\r\n",
     "References: <first@ours.example> <second@acme.example> <lead-9@acme.example>"),
])
def test_drafts_carry_references_so_they_join_the_thread(tmp_path, refs, expected):
    import email
    raw = (b"From: Ann Lee <ann@acme.example>\r\nSubject: Chatbot quote\r\nMessage-ID: <lead-9@acme.example>\r\n"
           + refs + b"\r\nWe are looking for help to build a chatbot. Budget $4,000.\r\n")
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "lead.eml").write_bytes(raw)
    run(read_folder(tmp_path / "in"), offline(), RunConfig(out_dir=tmp_path / "out"))
    draft = email.message_from_bytes(next((tmp_path / "out" / "drafts").glob("*.eml")).read_bytes())
    assert f"References: {draft['References']}" == expected
    assert draft["In-Reply-To"] == "<lead-9@acme.example>"


def test_two_emails_whose_ids_look_alike_get_separate_drafts(tmp_path):
    from leadflow.sinks import write_draft
    a = Email("lead.1@acme.example", "Ann", "ann@acme.example", "Quote", "Hi")
    b = Email("lead_1@acme.example", "Bo", "bo@other.example", "Quote", "Hi")
    first = write_draft(tmp_path, a, "draft for Ann", "me@agency.example")
    second = write_draft(tmp_path, b, "draft for Bo", "me@agency.example")
    assert first != second and "draft for Ann" in (tmp_path / first).read_text()
    assert write_draft(tmp_path, a, "new draft for Ann", "me@agency.example") == first  # a re-draft replaces its own


@pytest.mark.parametrize("sender, company", [
    ("ann@icloud.com", ""), ("ann@proton.me", ""), ("ann@yahoo.co.uk", ""), ("ann@hotmail.fr", ""),
    ("ann@outlook.com.au", ""), ("ann@acme-labs.example", "Acme Labs"),
    ("ann@outlookanalytics.com", "Outlookanalytics"), ("ann@live.acme.com", "Live"),
])
def test_free_mail_domains_are_not_taken_as_the_company(sender, company):
    e = Email("fm", "Ann", sender, "Chatbot quote", "We are looking for help to build a chatbot.")
    assert rule_based_analysis(e).company == company


@pytest.mark.parametrize("value,expected", [("1.5M", 1_500_000), ("12k", 12_000), ("$12,000", 12_000), ("TBD", None)])
def test_model_budget_values(value, expected):
    from leadflow.models import _as_budget

    assert _as_budget(value) == expected


def test_failed_webhook_never_prints_the_secret_url(capsys, monkeypatch):
    import httpx

    from leadflow.sinks import _post

    secret = "https://hooks.slack.com/services/T000/B000/SECRETPART"

    def rejected(url, **kwargs):
        resp = httpx.Response(404, request=httpx.Request("POST", url))
        raise httpx.HTTPStatusError("Client error '404' for url " + url, request=resp.request, response=resp)

    monkeypatch.setattr(httpx, "post", rejected)
    assert _post(secret, {}, "lead x") is False
    out = capsys.readouterr().out
    assert "SECRETPART" not in out and "HTTP 404" in out
