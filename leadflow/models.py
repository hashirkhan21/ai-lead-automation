from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

CATEGORIES = ("sales_lead", "support", "partnership", "vendor_pitch", "spam", "other")


@dataclass
class Email:
    message_id: str
    sender_name: str
    sender_email: str
    subject: str
    body: str
    received_at: str = ""
    reply_to: str = ""                # Reply-To address when it differs from From (web forms, CRMs)
    automated: str = ""               # why the mail looks machine-sent (auto-reply, bounce, list); empty if not
    references: str = ""              # the mail's own References header, so a reply joins the same thread

    @property
    def reply_address(self) -> str:
        return self.reply_to or self.sender_email

    @property
    def domain(self) -> str:
        return self.sender_email.split("@")[-1].lower() if "@" in self.sender_email else ""


@dataclass
class LeadAnalysis:
    category: str
    summary: str
    company: str = ""
    contact_role: str = ""
    need: str = ""
    budget_usd: int | None = None
    timeline: str = ""
    urgency: str = "unknown"          # high | medium | low | unknown
    decision_maker: bool = False
    sentiment: str = "neutral"
    score: int = 0
    score_reasons: list[str] = field(default_factory=list)
    priority: str = "low"             # hot | warm | cold | low
    next_action: str = ""
    analyzed_by: str = "rules"        # rules | llm

    def validate(self) -> LeadAnalysis:
        """Normalise fields, mostly for model output, which is often loosely typed.

        Models write "Sales Lead" for sales_lead, "false" for false, "$12k" for 12000
        and null for empty text; each would otherwise skew the score.
        """
        for name in ("summary", "company", "contact_role", "need", "timeline", "sentiment"):
            value = getattr(self, name)
            setattr(self, name, "" if value is None else str(value).strip())
        self.category = str(self.category or "").strip().lower().replace(" ", "_").replace("-", "_")
        if self.category not in CATEGORIES:
            self.category = "other"
        self.urgency = str(self.urgency or "").strip().lower()
        if self.urgency not in ("high", "medium", "low", "unknown"):
            self.urgency = "unknown"
        self.sentiment = self.sentiment.lower() or "neutral"
        self.decision_maker = _as_bool(self.decision_maker)
        self.budget_usd = _as_budget(self.budget_usd)
        return self

    def to_dict(self) -> dict:
        return asdict(self)


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "y", "1")
    return bool(value)


def _as_budget(value) -> int | None:
    """12000, 12000.0, "12000", "$12,000", "12k" -> 12000; "1.5M" -> 1500000; anything else -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 else None
    m = re.fullmatch(r"\s*\$?\s*(\d[\d,]*(?:\.\d+)?)\s*([kKmM])?\s*(?:usd|USD)?\s*", str(value))
    if not m:
        return None
    amount = float(m.group(1).replace(",", ""))
    scale = {"k": 1000, "m": 1_000_000}.get((m.group(2) or "").lower(), 1)
    return int(amount * scale)
