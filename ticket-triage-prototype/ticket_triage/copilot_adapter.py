"""Optional adapter for the real GitHub Copilot decision models.

NOT used by the demo, and intentionally not wired to any credential or network
call. It exists to show exactly where the real integration would plug in.

Background (public preview, announced 12 Dec 2026):
- Decision models answer structured yes/no, multiple-choice and scoring
  questions with a probability per answer, in a single pass.
- Copilot SDK: ``decisions.ask`` RPC, up to 32 questions over shared context;
  ``models.list`` discovers models such as ``gpt-6-luna-decisions`` and
  ``microsoft-decision-1-1``.
- Headless CLI: ``copilot -p --decision`` with the context piped on stdin.
- They do not appear in interactive model pickers; pricing/GA date unpublished.

To go live you would need, at minimum:
1. A GitHub Copilot plan and the Copilot SDK for your language
   (e.g. ``npm install @microsoft/copilot-sdk`` for Node/TypeScript).
2. Authentication handled by the SDK / your organisation's Copilot policy.
3. An approved data path: real customer tickets must NEVER be sent to a
   personal account. In a company this needs IT/security approval and the
   enterprise Copilot configuration, retention and residency checks.

The class below raises on purpose: swapping the mock for the real thing is a
one-line change in ``cli.py`` once the above is in place, because both engines
implement the same ``ask(ticket, questions)`` interface.
"""

from __future__ import annotations

from .models import DecisionAnswer, DecisionQuestion, Ticket


class CopilotDecisionEngine:
    """Skeleton adapter — wire the SDK call where marked TODO."""

    def __init__(self, model: str = "gpt-6-luna-decisions") -> None:
        self.model = model

    def ask(self, ticket: Ticket, questions: list[DecisionQuestion]) -> list[DecisionAnswer]:
        # TODO(real integration):
        #   client = CopilotClient(...)               # SDK auth, org policy
        #   result = client.rpc.decisions.ask({
        #       "model": self.model,
        #       "context": ticket.text,               # shared context
        #       "questions": [serialise(q) for q in questions],   # <= 32
        #   })
        #   return [DecisionAnswer(q.id, probs) for q, probs in result]
        raise NotImplementedError(
            "Real Copilot decision-model calls are not enabled in this prototype. "
            "Use LocalMockDecisionEngine for the offline demo."
        )
