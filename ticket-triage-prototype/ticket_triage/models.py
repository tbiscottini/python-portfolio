"""Data models for the ticket-triage prototype.

The shapes deliberately mirror a *decision model* API (e.g. GitHub Copilot
``decisions.ask``): you send one shared context plus a batch of structured
questions, and you get back a probability for every possible answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class QuestionKind(str, Enum):
    BOOLEAN = "boolean"          # yes / no
    CHOICE = "choice"            # pick one of N options
    SCORE = "score"              # numeric score in a range


@dataclass(frozen=True)
class Ticket:
    """One synthetic service-desk ticket. Never put real customer data here."""

    id: str
    text: str
    channel: str = "portal"      # portal | phone | email | chat
    language: str = "it"         # it | en
    requester_role: str = "employee"


@dataclass(frozen=True)
class DecisionQuestion:
    """A single structured question, as sent to a decision model."""

    id: str
    kind: QuestionKind
    prompt: str
    options: tuple[str, ...] = ()          # for CHOICE
    score_min: float = 0.0                 # for SCORE
    score_max: float = 1.0


@dataclass
class DecisionAnswer:
    """Probabilities returned for one question.

    ``probabilities`` maps every possible answer to a probability in [0, 1].
    For SCORE questions the single key is ``"score"`` and the value is the
    normalised score itself.
    """

    question_id: str
    probabilities: dict[str, float]

    @property
    def best(self) -> str:
        return max(self.probabilities, key=self.probabilities.get)

    @property
    def confidence(self) -> float:
        return max(self.probabilities.values())


@dataclass
class TriageResult:
    ticket_id: str
    language: str
    category: str
    category_confidence: float
    priority: str                  # P1 | P2 | P3 | P4
    escalate_l2: bool
    escalate_probability: float
    urgency_score: float           # 0..1
    next_action: str
    answers: list[DecisionAnswer] = field(default_factory=list)

    def as_row(self) -> dict[str, object]:
        """Flat row, ready for CSV / Power BI."""
        return {
            "ticket_id": self.ticket_id,
            "language": self.language,
            "category": self.category,
            "category_confidence": round(self.category_confidence, 3),
            "priority": self.priority,
            "escalate_l2": self.escalate_l2,
            "escalate_probability": round(self.escalate_probability, 3),
            "urgency_score": round(self.urgency_score, 3),
            "next_action": self.next_action,
        }
