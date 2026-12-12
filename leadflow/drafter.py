"""Write a reply draft for each email that deserves one."""
from __future__ import annotations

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
Never promise prices, dates or features. Sign off as "{signature}"."""


def template_draft(email: Email, a: LeadAnalysis, signature: str) -> str:
    first = email.sender_name.split()[0] if email.sender_name else "there"
    if a.category == "support":
        body = (
            f"Thanks for flagging this, and sorry about the trouble (\"{email.subject}\"). "
            "Our support team has your message and will look into it today. If you can, reply with a screenshot "
            "and the time it happened, which will help us find the cause faster."
        )
    elif a.category == "partnership":
        body = "Thanks for reaching out about working together. I've passed this to our founder, who will review it and reply this week."
    else:
        questions = []
        if a.budget_usd is None:
            questions.append("Do you have a budget range in mind?")
        if not a.timeline:
            questions.append("When would you ideally like this live?")
        questions.append("Which tools and data sources does your team use today?")
        qs = "\n".join(f"- {q}" for q in questions[:3])
        body = (
            f"Thanks for your message about \"{email.subject}\". This is the kind of work we do, "
            f"and I'd like to understand it a little better before suggesting an approach:\n\n{qs}\n\n"
            "If it's easier, I'm happy to jump on a 20-minute call this week."
        )
    return f"Hi {first},\n\n{body}\n\nBest,\n{signature}"


def draft_reply(email: Email, a: LeadAnalysis, llm: LLMClient, signature: str) -> str | None:
    if a.category in NO_REPLY:
        return None
    if not llm.is_offline:
        try:
            ctx = (
                f"From: {email.sender_name}\nSubject: {email.subject}\n\n{email.body[:4000]}\n\n"
                f"Triage: category={a.category}, need={a.need!r}, budget={a.budget_usd}, timeline={a.timeline!r}"
            )
            return llm.complete(SYSTEM_PROMPT.format(signature=signature), ctx, max_tokens=400).strip()
        except LLMError as exc:
            print(f"  ! LLM draft failed for {email.message_id}, using template: {exc}")
    return template_draft(email, a, signature)
