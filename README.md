# AI Lead Automation: inbox to scored lead sheet and reply drafts

[![tests](https://github.com/hashirkhan21/ai-lead-automation/actions/workflows/tests.yml/badge.svg)](https://github.com/hashirkhan21/ai-lead-automation/actions/workflows/tests.yml)

Small agencies and service businesses lose deals because inquiries sit in a busy inbox next to support
requests, vendor pitches and spam. **leadflow** reads every new email, works out what it is, pulls out the
facts a salesperson needs (company, role, budget, timeline, urgency), scores each lead from 0 to 100 with
the reasons written out, logs everything to a lead sheet, drafts a reply for a person to review, and pings
a webhook (Slack, Teams, Zapier, n8n) when a hot lead lands.

## What it does

- **Triage**: sales lead, support, partnership, vendor pitch, spam or other.
- **Extraction**: company, contact role, need, budget (ranges and "12k" handled), timeline, urgency,
  whether the writer is a decision maker.
- **Explainable scoring**: the model only reads; the score is computed in code from the extracted fields,
  so it is consistent and every point has a reason (`budget $12,000 stated (+30)`).
- **Lead sheet**: `leads.csv`, sorted by score, upserted by message id so re-runs never duplicate rows.
  The `LeadSheet` class is the one place to swap in Google Sheets, Airtable or a CRM.
  Cells that start like a formula (`=`, `+`, `-`, `@`) are saved as plain text, since subjects and names
  come from strangers' emails.
  Columns you add yourself (status, owner, notes) are kept as you wrote them when the tool updates a row.
- **Reply drafts**: `.eml` drafts with the right `To` (the `Reply-To` address when a contact form sent the email), `Subject`, `In-Reply-To` and `References` (so the reply joins the original thread). Nothing is sent:
  a person reviews each draft. Spam and vendor pitches get no draft. Out-of-office replies, bounces and
  mailing-list mail (spotted from `Auto-Submitted`, `Precedence`, `List-Unsubscribe` and similar headers)
  are logged without a model call, a draft or an alert, so the tool never answers a robot.
- **Alerts**: hot leads are posted to any JSON webhook. If the webhook is down, the failure is logged and
  counted in the run report, and the rest of the inbox is still processed. The sheet's `alert` column says
  `sent` or `failed`, and the next run with `--webhook` tries the failed ones again.
- **Safe to run on a schedule**: processed message ids are stored, so a cron job or n8n trigger only
  handles new mail. Progress is saved every 10 emails and when a run is interrupted, and an email that
  fails is logged and retried on the next run instead of stopping the rest.
- **Never stalls**: if the model times out or returns bad JSON, a rule-based extractor takes over for that email.

## Architecture

```mermaid
flowchart LR
    A[IMAP inbox or .eml folder] --> B[Parser]
    B --> C{LLM configured?}
    C -- yes --> D[LLM extraction<br/>strict JSON schema]
    C -- no / error --> E[Rule-based extraction]
    D --> F[Validation]
    E --> F
    F --> G[Scoring engine<br/>deterministic + reasons]
    G --> H[Lead sheet CSV / Sheets / CRM]
    G --> I[Reply drafter<br/>LLM or template]
    I --> J[.eml drafts for review]
    G -- hot lead --> K[Webhook alert]
```

| Module | Role |
| --- | --- |
| `leadflow/sources.py` | Reads `.eml` files or the last 7 days of IMAP mail (read-only, does not mark as read) |
| `leadflow/llm.py` | One client for Anthropic, any OpenAI-compatible API (OpenAI, Groq, Ollama, vLLM) or offline |
| `leadflow/analyzer.py` | Prompt, JSON validation, rule-based fallback, scoring |
| `leadflow/drafter.py` | Reply drafts (LLM, or templates in offline mode) |
| `leadflow/sinks.py` | Lead sheet, draft files, webhook |
| `leadflow/pipeline.py` | Orchestration, de-duplication, run report |

## Run it

```bash
pip install -r requirements-dev.txt
python scripts/make_sample_inbox.py          # writes 10 fictional emails to sample_data/inbox
python -m leadflow --inbox sample_data/inbox --out output --signature "Your Name"
pytest -q
```

The demo runs with no API key: `LLM_PROVIDER` defaults to `offline`, which uses the rule-based extractor and
reply templates. To use a model, copy `.env.example`, set the variables, and run the same command:

```bash
export LLM_PROVIDER=anthropic        # or openai (also for Groq, Together, Ollama, vLLM via LLM_BASE_URL)
export LLM_MODEL=<a model your provider offers>
export LLM_API_KEY=...
python -m leadflow --inbox sample_data/inbox --out output --webhook https://hooks.slack.com/services/...
```

For a live mailbox: set `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` (use an app password) and run with `--imap`.
It reads the last `IMAP_SINCE_DAYS` (default 7) days, including mail someone has already opened, and skips
anything handled in an earlier run. Each run reads up to 50 new messages, newest first, so a backlog is
worked through over the next runs. The IMAP path is tested against a fake server, not a live mailbox.
Run it from cron, GitHub Actions or an n8n "Execute Command" node every few minutes.

## Sample output

Offline backend on the 10-email sample inbox (fictional senders):

```
leadflow: backend=offline
  sales_lead   hot    92  Sarah Mitchell: Need an AI chatbot for customer order tracking
  sales_lead   cold   40  James Okoro: Quote for automating my Shopify reports
  sales_lead   hot    90  Priya Nair: Automate invoice processing ASAP
  sales_lead   cold   35  Tom Becker: Exploring AI for our design agency
  support      low     0  Elena Garcia: Dashboard login not working since yesterday
  partnership  low     0  Marcus Lee: Partnership: referral program for AI projects
  vendor_pitch low     0  Kevin Shaw: 10x your agency's pipeline
  spam         low     0  Prize Department: Congratulations winner! Claim your crypto reward
  sales_lead   hot   100  Aisha Rahman: Need help with appointment reminders
  support      low     0  Daniel Kim: Invoice is wrong for November

processed 10, skipped 0 already seen, 8 drafts, 0 alerts in 0.02s
categories: {'sales_lead': 5, 'support': 2, 'partnership': 1, 'vendor_pitch': 1, 'spam': 1}
leads by priority: {'hot': 3, 'cold': 2}
sheet: output/leads.csv  drafts: output/drafts/
```

Top row of `output/leads.csv`:

| sender | company | role | budget | timeline | score | reasons |
| --- | --- | --- | --- | --- | --- | --- |
| Aisha Rahman | MediBook Clinics | COO | 15000 | within 3 weeks | 100 (hot) | inbound sales inquiry (+20); budget $15,000 stated (+30); high urgency (+20); writer is a decision maker (+15); company identified (+5); clear scope (+10) |

A generated draft (`output/drafts/lead_002_demo_example.eml`):

```
Hi James,

Thanks for your message about "Quote for automating my Shopify reports". This is the kind of work we do,
and I'd like to understand it a little better before suggesting an approach:

- When would you ideally like this live?
- Which tools and data sources does your team use today?

If it's easier, I'm happy to jump on a 20-minute call this week.

Best,
Hashir
```

On this sample inbox the rule-based extractor labels all 10 emails correctly (checked in
`tests/test_leadflow.py` against `sample_data/labels.json`). Ten hand-written emails is a smoke test, not a
benchmark: with real mail, use the LLM backend and spot-check the sheet for the first week.

## Tests

GitHub Actions runs the suite on Python 3.11 and 3.13 for every push and pull request (no API keys needed).

`pytest -q` covers category labels on the sample inbox, scoring bounds and reasons, budget range parsing,
LLM JSON handling (with a fake model), fallback when the model fails, and idempotent re-runs. It also
checks Reply-To and HTML-only mail, auto-replies and bounces getting no draft, sheet cells that look like
formulas, columns you add to the sheet, webhook failures, checkpointing, and CLI error messages.
`tests/test_imap.py` runs the IMAP reader against a fake server; it has not been run against a live
mailbox in this repo.
`tests/test_llm_client.py` fakes the HTTP layer to check the LLM client's retry rules: rate limits,
5xx errors and timeouts are retried, a bad key fails at once.


## Extending

- Push leads to HubSpot, Pipedrive or Google Sheets: implement `upsert()` / `save()` like `LeadSheet`.
- Send approved drafts: add a Gmail or SMTP sender behind a human approval step.
- Change what "hot" means: edit `score_lead()` in `leadflow/analyzer.py`; the reasons update automatically.
