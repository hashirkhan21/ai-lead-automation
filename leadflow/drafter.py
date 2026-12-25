"""Write a reply draft for each email that deserves one."""
from __future__ import annotations

import re

from .llm import LLMClient, LLMError
from .models import Email, LeadAnalysis

NO_REPLY = {"spam", "vendor_pitch"}

SYSTEM_PROMPT = """You write short, warm first replies for a small AI-automation agency.
Write the email body only (no subject line). 80-140 words. Plain text.
- Thank them and restate their need in one sentence so they know we read it.
- For sales leads: ask the 2-3 most useful qualifying questions that are still unanswered
  (budget, timeline, current tools, data access), then propose a 20-minute call.
- For support: acknowledge the problem, say the support team has it, and ask for any missing detail.
- For partnerships: say the founder will review and reply this week.
- For anything else: a brief thank-you that says we will read it properly and reply; no sales questions.
Never promise prices, dates or features. Sign off as "{signature}"."""


_MAILBOX_NAMES = {"info", "sales", "admin", "contact", "hello", "hi", "support", "team", "office", "enquiries",
                  "inquiries", "accounts", "billing", "website", "noreply", "mail"}


_TITLES = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "professor"}


def greeting_name(sender_name: str) -> str:
    """First name to greet, or "there" when the display name is not a person's name.

    Handles "Smith, Jane" (Outlook directory order), "JANE SMITH", quoted names, and the
    fallback of an address's local part ("jane.smith42"), which reads badly as a greeting.
    """
    name = sender_name.strip().strip('"\'').strip()
    if "," in name:
        last, _, rest = name.partition(",")
        name = rest.strip() or last.strip()
    words = name.split()
    while words and words[0].lower().rstrip(".") in _TITLES:
        words = words[1:]  # "Dr. Jane Doe" -> "Jane"
    first = words[0] if words else ""
    if (not first or not re.fullmatch(r"[^\W\d_][\w'-]*", first) or "@" in name
            or first.lower() in _MAILBOX_NAMES):
        return "there"
    return first if not first.isupper() and not first.islower() else first.capitalize()


_REPLY_PREFIX = re.compile(
    r"^\s*(?:(?:re|fwd?|aw|wg|sv|antw)\s*(?:\[\d+\])?\s*:\s*"
    # tags that company mail gateways add to outside mail: "[EXT]", "[External]", "EXTERNAL:"
    r"|\[(?:ext|external|external email|external sender)\]\s*:?\s*|external\s*:\s*)+",
    re.I,
)


def subject_topic(subject: str) -> str:
    """The subject without "Re:"/"Fwd:" prefixes or "[EXT]" gateway tags, for quoting back
    in a reply; "" if nothing is left."""
    return " ".join(_REPLY_PREFIX.sub("", subject).split())


def _about(subject: str) -> str:
    topic = subject_topic(subject)
    return f' about "{topic}"' if topic else ""


def _with(subject: str) -> str:
    topic = subject_topic(subject)
    return f' with "{topic}"' if topic else ""


def template_draft(email: Email, a: LeadAnalysis, signature: str) -> str:
    first = greeting_name(email.sender_name)
    if a.category == "support":
        body = (
            f"Thanks for flagging this, and sorry about the trouble{_with(email.subject)}. "
            "Our support team has your message and will look into it today. If you can, reply with a screenshot "
            "and the time it happened, which will help us find the cause faster."
        )
    elif a.category == "partnership":
        body = "Thanks for reaching out about working together. I've passed this to our founder, who will review it and reply this week."
    elif a.category != "sales_lead":  # "other": not a request for our services, so no sales questions
        body = f"Thanks for your email{_about(email.subject)}. I'll read it properly and get back to you shortly."
    else:
        questions = []
        if a.budget_usd is None:
            questions.append("Do you have a budget range in mind?")
        if not a.timeline:
            questions.append("When would you ideally like this live?")
        questions.append("Which tools and data sources does your team use today?")
        qs = "\n".join(f"- {q}" for q in questions[:3])
        body = (
            f"Thanks for your message{_about(email.subject)}. This is the kind of work we do, "
            f"and I'd like to understand it a little better before suggesting an approach:\n\n{qs}\n\n"
            "If it's easier, I'm happy to jump on a 20-minute call this week."
        )
    return f"Hi {first},\n\n{body}\n\nBest,\n{signature}"


def clean_model_draft(text: str) -> str:
    """Strip what models add around a reply body: a "Here's a draft:" lead-in, a ``` fence, a "Subject:" line."""
    lead_in = re.compile(r"(?i)^\s*(here'?s|here is|sure|certainly)\b.*\b(draft|reply|email)\b.*:\s*$")
    lines = text.strip().splitlines()
    while lines and (not lines[0].strip() or lead_in.match(lines[0])):
        lines.pop(0)
    t = "\n".join(lines).strip()
    fence = re.fullmatch(r"```[\w-]*\s*\n?(.*?)\n?```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    lines = t.splitlines()
    while lines and (not lines[0].strip() or re.match(r"(?i)^\s*subject\s*:", lines[0])):
        lines.pop(0)
    return "\n".join(lines).strip()


def draft_reply(email: Email, a: LeadAnalysis, llm: LLMClient, signature: str) -> str | None:
    if a.category in NO_REPLY:
        return None
    if not llm.is_offline:
        try:
            ctx = (
                f"From: {email.sender_name}\nSubject: {email.subject}\n\n{email.body[:4000]}\n\n"
                f"Triage: category={a.category}, need={a.need!r}, budget={a.budget_usd}, timeline={a.timeline!r}"
            )
            body = clean_model_draft(llm.complete(SYSTEM_PROMPT.format(signature=signature), ctx, max_tokens=400))
            if len(body) >= 20:
                return body
            print(f"  ! LLM draft for {email.message_id} was empty, using template")
        except LLMError as exc:
            print(f"  ! LLM draft failed for {email.message_id}, using template: {exc}")
    return template_draft(email, a, signature)
