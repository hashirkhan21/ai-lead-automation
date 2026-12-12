from __future__ import annotations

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

    def validate(self) -> "LeadAnalysis":
        if self.category not in CATEGORIES:
            self.category = "other"
        if self.urgency not in ("high", "medium", "low", "unknown"):
            self.urgency = "unknown"
        if self.budget_usd is not None:
            try:
                self.budget_usd = int(self.budget_usd)
            except (TypeError, ValueError):
                self.budget_usd = None
        return self

    def to_dict(self) -> dict:
        return asdict(self)
