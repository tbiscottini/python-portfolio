"""Turn decision-model answers into an actionable triage decision."""

from __future__ import annotations

from .engine import NEXT_ACTIONS, DecisionEngine
from .models import Ticket, TriageResult
from .questions import triage_questions


def _priority(urgency: float, escalate_probability: float) -> str:
    """Map urgency + escalation risk to an ITSM-style priority."""
    combined = 0.7 * urgency + 0.3 * escalate_probability
    if combined >= 0.75:
        return "P1"
    if combined >= 0.55:
        return "P2"
    if combined >= 0.35:
        return "P3"
    return "P4"


def triage_ticket(engine: DecisionEngine, ticket: Ticket) -> TriageResult:
    answers = engine.ask(ticket, triage_questions())
    by_id = {a.question_id: a for a in answers}

    category = by_id["category"].best
    escalate_p = by_id["escalate_l2"].probabilities.get("yes", 0.0)
    urgency = by_id["urgency"].probabilities.get("score", 0.0)
    language = by_id["language"].best

    return TriageResult(
        ticket_id=ticket.id,
        language=language,
        category=category,
        category_confidence=by_id["category"].confidence,
        priority=_priority(urgency, escalate_p),
        escalate_l2=escalate_p >= 0.5,
        escalate_probability=escalate_p,
        urgency_score=urgency,
        next_action=NEXT_ACTIONS.get(category, NEXT_ACTIONS["other"]),
        answers=answers,
    )


def triage_all(engine: DecisionEngine, tickets: list[Ticket]) -> list[TriageResult]:
    return [triage_ticket(engine, t) for t in tickets]
