"""The structured questions asked about every ticket.

This is the heart of the decision-model pattern: instead of prompting a chat
model and parsing free text, you declare the questions and the allowed answers
up front, and the model returns probabilities. One request can carry up to 32
questions over the same context; this prototype uses four.
"""

from __future__ import annotations

from .engine import CATEGORY_KEYWORDS
from .models import DecisionQuestion, QuestionKind

CATEGORIES = tuple(CATEGORY_KEYWORDS.keys()) + ("other",)


def triage_questions() -> list[DecisionQuestion]:
    return [
        DecisionQuestion(
            id="category",
            kind=QuestionKind.CHOICE,
            prompt="Which category best describes this IT support ticket?",
            options=CATEGORIES,
        ),
        DecisionQuestion(
            id="escalate_l2",
            kind=QuestionKind.BOOLEAN,
            prompt="Should this ticket be escalated from L1 to L2 support?",
        ),
        DecisionQuestion(
            id="urgency",
            kind=QuestionKind.SCORE,
            prompt="How urgent is this ticket for the user's ability to work? (0=low, 1=critical)",
            score_min=0.0,
            score_max=1.0,
        ),
        DecisionQuestion(
            id="language",
            kind=QuestionKind.CHOICE,
            prompt="In which language is the ticket written?",
            options=("it", "en"),
        ),
    ]
