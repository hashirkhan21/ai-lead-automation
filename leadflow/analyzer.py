"""Classify, extract and score an email.

The LLM (when configured) does the reading: category, company, need, budget,
timeline, urgency, decision-maker. Scoring is always done in code from those
fields, so every score is explainable and consistent across model versions.
If the LLM is offline or returns something invalid, a rule-based extractor
takes over so the pipeline never stalls.
"""
from __future__ import annotations

import json
import re

from .drafter import subject_topic
from .llm import LLMClient, LLMError
from .models import CATEGORIES, Email, LeadAnalysis

SYSTEM_PROMPT = f"""You triage a small agency's inbox. Read one email and return ONLY a JSON object:
{{
  "category": one of {list(CATEGORIES)},
  "summary": "one sentence, max 25 words",
  "company": "sender's company or empty string",
  "contact_role": "sender's job title or empty string",
  "need": "what they want built or fixed, max 15 words",
  "budget_usd": integer or null (convert ranges to the lower bound, k=1000),
  "timeline": "their deadline in their words, or empty string",
  "urgency": "high" | "medium" | "low" | "unknown",
  "decision_maker": true if they own the budget or decision (founder, CEO, head of, director, owner),
  "sentiment": "positive" | "neutral" | "negative"
}}
Rules: use only facts stated in the email; never invent a budget or company.
A request to buy our services is a sales_lead. A request for help with an existing product is support.
Someone selling us something is a vendor_pitch."""

# ---------------------------------------------------------------- rule-based

_KEYWORDS = {
    "spam": ["crypto", "guaranteed ranking", "winner", "claim your", "seo package", "backlinks", "lottery"],
    "vendor_pitch": ["we help agencies", "our platform", "book a demo", "white-label", "i'd love to show you", "our team can"],
    "partnership": ["partnership", "partner with", "referral", "co-marketing", "collaborate"],
    "support": ["not working", "error", "bug", "broken", "login issue", "refund", "can't access", "crashed", "invoice is wrong"],
    "sales_lead": ["looking for", "need help", "build", "quote", "proposal", "hire", "project", "automate", "chatbot", "budget"],
}
_ROLE_RE = re.compile(
    r"\b(Founder|Co-?Founder|CEO|CTO|COO|Owner|Director[\w ]*|Head of [\w ]+|VP [\w ]+|(?:[A-Z][a-z]+ )?Manager|Engineer|Consultant)\b",
)
_DECISION_RE = re.compile(r"founder|ceo|cto|coo|owner|director|head of|vp ", re.I)
_AMOUNT = r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|thousand|million)?\b"
_UPPER = r"(?:\s*(?:-|to|–)\s*(?:\$|usd\s?)?\s?(\d[\d,]*(?:\.\d+)?)\s*(k|m|thousand|million)?\b)?"
# "$5k", "$5-10k", "$1.5 million", "USD 8,000", "8,000 USD"
_MONEY_RE = re.compile(
    r"(?:\$\s?|\busd\s?)" + _AMOUNT + _UPPER + r"|\b" + _AMOUNT + _UPPER + r"\s*(?:usd|dollars)\b", re.I
)
_RATE_RE = re.compile(r"\s*(?:/\s*|per\s+|an?\s+)(?:h|hr|hour|day)\b", re.I)
_TIMELINE_RE = re.compile(
    r"(asap|urgent(?:ly)?|this week|next week|by (?:end of )?(?:the )?(?:month|quarter|q[1-4])|"
    r"by (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*(?: \d{1,2})?|"
    r"within \d+ (?:days|weeks|months)|in \d+ (?:days|weeks|months)|before [\w ]{3,20})",
    re.I,
)


def _scale(suffix: str | None) -> int:
    s = (suffix or "").lower()
    return 1_000_000 if s in ("m", "million") else 1000 if s in ("k", "thousand") else 1


def _first_money(text: str) -> int | None:
    """First project budget in the text, as the lower bound of a range.

    "$5-10k" is read as $5,000 (the k covers both ends), and hourly or monthly
    rates like "$40/hour" are skipped because they are not a project budget.
    """
    for m in _MONEY_RE.finditer(text):
        g = m.groups()
        low, low_k, high, high_k = g[0:4] if g[0] else g[4:8]
        if _RATE_RE.match(text, m.end()):
            continue
        value = float(low.replace(",", ""))
        if low_k:
            value *= _scale(low_k)
        elif high_k and high and value < float(high.replace(",", "")):
            value *= _scale(high_k)  # "$5-10k": the k covers both ends
        return int(value)
    return None


def _signature_block(body: str) -> list[str]:
    lines = [l.strip() for l in body.strip().splitlines() if l.strip()]
    return lines[-4:]


# Free mail providers: the domain says nothing about the sender's company ("Icloud" is not a client).
PERSONAL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "ymail.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net",
    "gmx.de", "web.de", "mail.com", "zoho.com", "yandex.com", "yandex.ru", "mail.ru", "qq.com", "163.com",
    "fastmail.com", "hey.com", "tutanota.com",
}


def is_personal_domain(domain: str) -> bool:
    """True for free mail, including country variants such as yahoo.co.uk, hotmail.fr or outlook.com.au."""
    domain = domain.lower()
    if domain in PERSONAL_DOMAINS:
        return True
    provider, _, rest = domain.partition(".")
    return (provider in {"gmail", "yahoo", "hotmail", "outlook", "live", "gmx", "yandex"}
            and re.fullmatch(r"(?:co\.|com\.)?[a-z]{2}", rest) is not None)


def rule_based_analysis(email: Email) -> LeadAnalysis:
    text = f"{email.subject}\n{email.body}"
    low = text.lower()
    scores = {cat: sum(kw in low for kw in kws) for cat, kws in _KEYWORDS.items()}
    category = max(scores, key=lambda c: (scores[c], c == "sales_lead"))
    if scores[category] == 0:
        category = "other"

    sig = _signature_block(email.body)
    role = ""
    company = ""
    for line in sig:
        m = _ROLE_RE.search(line)
        if m and not role:
            role = m.group(0).strip()
            # "Head of Ops, Acme Ltd" or "CEO @ Acme"
            rest = re.split(r",|@| at | - | \| ", line[m.end():], maxsplit=1)
            if len(rest) > 1 and rest[1].strip():
                company = rest[1].strip()
    if not company and email.domain and not is_personal_domain(email.domain):
        company = email.domain.split(".")[0].replace("-", " ").title()

    tl = _TIMELINE_RE.search(text)
    timeline = tl.group(0) if tl else ""
    urgency = "unknown"
    if timeline:
        t = timeline.lower()
        urgency = "high" if any(w in t for w in ("asap", "urgent", "this week", "next week")) or re.search(r"\b[1-9] days|\b[1-3] weeks", t) else "medium"

    first_sentence = re.split(r"(?<=[.!?])\s", email.body.strip().replace("\n", " "), maxsplit=1)[0]
    return LeadAnalysis(
        category=category,
        summary=first_sentence[:160],
        company=company,
        contact_role=role,
        need=subject_topic(email.subject)[:80],
        budget_usd=_first_money(text),
        timeline=timeline,
        urgency=urgency,
        decision_maker=bool(_DECISION_RE.search(role)),
        sentiment="negative" if category == "support" else "neutral",
        analyzed_by="rules",
    ).validate()


# ------------------------------------------------------------------ scoring

def score_lead(a: LeadAnalysis) -> LeadAnalysis:
    """Deterministic 0-100 lead score with human-readable reasons."""
    if a.category != "sales_lead":
        a.score, a.priority = 0, "low"
        a.score_reasons = [f"not a sales lead ({a.category})"]
        return a
    score, reasons = 20, ["inbound sales inquiry (+20)"]
    if a.budget_usd is not None:
        pts = 30 if a.budget_usd >= 10_000 else 20 if a.budget_usd >= 3_000 else 10
        score += pts
        reasons.append(f"budget ${a.budget_usd:,} stated (+{pts})")
    else:
        reasons.append("no budget stated (+0)")
    pts = {"high": 20, "medium": 12, "low": 4}.get(a.urgency, 0)
    if pts:
        score += pts
        reasons.append(f"{a.urgency} urgency (+{pts})")
    if a.decision_maker:
        score += 15
        reasons.append("writer is a decision maker (+15)")
    if a.company:
        score += 5
        reasons.append("company identified (+5)")
    if a.need and len(a.need.split()) >= 3:
        score += 10
        reasons.append("clear scope (+10)")
    a.score = min(score, 100)
    a.score_reasons = reasons
    a.priority = "hot" if a.score >= 75 else "warm" if a.score >= 50 else "cold"
    return a


NEXT_ACTION = {
    "hot": "Reply within 1 hour and offer a call",
    "warm": "Reply today with 2-3 qualifying questions",
    "cold": "Send the info reply; follow up in 5 days",
    "support": "Forward to support and acknowledge",
    "partnership": "Flag for founder review",
    "vendor_pitch": "Archive (no reply)",
    "spam": "Archive (no reply)",
    "other": "Review manually",
}


def analyze(email: Email, llm: LLMClient) -> LeadAnalysis:
    analysis: LeadAnalysis | None = None
    if not llm.is_offline:
        try:
            data = llm.complete_json(SYSTEM_PROMPT, _email_prompt(email), max_tokens=600)
            fields = {k: data.get(k) for k in LeadAnalysis.__dataclass_fields__ if k in data}
            analysis = LeadAnalysis(**fields).validate()
            analysis.analyzed_by = "llm"
        except (LLMError, TypeError) as exc:
            print(f"  ! LLM analysis failed for {email.message_id}, using rules: {exc}")
    if analysis is None:
        analysis = rule_based_analysis(email)
    analysis = score_lead(analysis)
    key = analysis.priority if analysis.category == "sales_lead" else analysis.category
    analysis.next_action = NEXT_ACTION[key]
    return analysis


def _email_prompt(email: Email) -> str:
    return json.dumps(
        {"from": f"{email.sender_name} <{email.sender_email}>", "subject": email.subject, "body": email.body[:6000]},
        ensure_ascii=False,
    )
