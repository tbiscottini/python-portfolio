"""Decision-engine interface + local deterministic mock implementation.

A real decision model (GitHub Copilot ``decisions.ask``, public preview since
12 Dec 2026) takes one shared context and up to 32 structured questions and
returns a probability per answer in a single pass. This module defines the
same interface locally so the rest of the prototype never cares whether the
answers come from the mock below or from the real SDK adapter
(see ``copilot_adapter.py``).
"""

from __future__ import annotations

import math
import re
from typing import Protocol

from .models import DecisionAnswer, DecisionQuestion, QuestionKind, Ticket


class DecisionEngine(Protocol):
    """Anything that can answer a batch of structured questions about a ticket."""

    def ask(self, ticket: Ticket, questions: list[DecisionQuestion]) -> list[DecisionAnswer]:
        ...


# --------------------------------------------------------------------------
# Local mock: keyword scoring -> softmax probabilities.
# Deterministic, offline, no dependencies. Good enough to demo the flow and
# to unit-test the pipeline; it is NOT a language model.
# --------------------------------------------------------------------------

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "account_password": (
        "password", "account bloccato", "locked out", "reset", "login",
        "accesso negato", "access denied", "mfa", "authenticator", "pin",
        "credenziali", "credentials", "scaduta", "expired",
    ),
    "network_vpn": (
        "vpn", "rete", "network", "wi-fi", "wifi", "connessione", "connection",
        "internet", "dns", "proxy", "ethernet", "cavo", "disconnette",
        "disconnects", "latenza", "latency",
    ),
    "email_office365": (
        "outlook", "email", "mail", "posta", "teams", "onedrive", "sharepoint",
        "office", "excel", "word", "calendario", "calendar", "casella",
        "mailbox", "allegato", "attachment",
    ),
    "printing": (
        "stampante", "printer", "stampa", "printing", "toner", "carta",
        "paper jam", "inceppata", "spooler", "etichette", "labels",
    ),
    "hardware": (
        "schermo", "screen", "monitor", "batteria", "battery", "tastiera",
        "keyboard", "mouse", "dock", "cuffie", "headset", "non si accende",
        "won't turn on", "rotto", "broken", "ventola", "fan",
    ),
    "business_app": (
        "sap", "erp", "gestionale", "fattura", "invoice", "ordine", "order",
        "transazione", "transaction", "report", "applicativo", "application",
        "crash", "errore", "error code",
    ),
    "permissions": (
        "permessi", "permissions", "accesso alla cartella", "folder access",
        "gruppo", "group membership", "autorizzazione", "approval",
        "condivisa", "shared drive", "lettura", "read-only",
    ),
    "performance": (
        "lento", "slow", "lentezza", "si blocca", "freezes", "freezing",
        "impiega", "takes forever", "cpu", "memoria", "memory", "avvio",
        "startup", "ventola al massimo",
    ),
}

ESCALATION_SIGNALS = (
    "tutti", "everyone", "intero reparto", "whole department", "produzione",
    "production down", "bloccata la linea", "line stopped", "sicurezza",
    "security incident", "ransomware", "phishing", "già provato", "already tried",
    "terza volta", "third time", "urgente", "urgent", "vip", "direttore",
    "executive", "cliente in attesa", "customer waiting",
)

URGENCY_SIGNALS = (
    "urgente", "urgent", "subito", "asap", "bloccato", "blocked", "fermo",
    "down", "non posso lavorare", "can't work", "cannot work", "scadenza",
    "deadline", "riunione tra", "meeting in", "produzione", "production",
)

NEXT_ACTIONS: dict[str, str] = {
    "account_password": "Verify identity, reset password / unlock account, confirm MFA enrolment",
    "network_vpn": "Check VPN client version and gateway, test DNS, re-issue certificate if needed",
    "email_office365": "Check mailbox quota and Outlook profile, test webmail, rebuild profile if corrupted",
    "printing": "Check printer queue/spooler and consumables, re-map printer, test page",
    "hardware": "Run hardware diagnostics, swap peripheral/dock, raise repair if faulty",
    "business_app": "Collect error code and transaction, check known issues, route to app support",
    "permissions": "Verify manager approval, add user to the correct AD group, confirm access",
    "performance": "Check CPU/RAM/disk and startup apps, clear temp files, schedule cleanup",
    "other": "Call the user to clarify symptoms, then re-classify",
}


def _count_hits(text: str, keywords: tuple[str, ...]) -> int:
    # Word-boundary matching so e.g. "posta" does not fire inside "postazione",
    # and negated urgency ("non urgente" / "not urgent") does not count.
    cleaned = text.replace("non urgente", "").replace("not urgent", "")
    return sum(
        1 for kw in keywords
        if re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", cleaned)
    )


def _softmax(scores: dict[str, float], temperature: float = 1.0) -> dict[str, float]:
    if not scores:
        return {}
    peak = max(scores.values())
    exps = {k: math.exp((v - peak) / temperature) for k, v in scores.items()}
    total = sum(exps.values())
    return {k: v / total for k, v in exps.items()}


class LocalMockDecisionEngine:
    """Deterministic keyword-based stand-in for a real decision model."""

    def ask(self, ticket: Ticket, questions: list[DecisionQuestion]) -> list[DecisionAnswer]:
        if len(questions) > 32:
            raise ValueError("A decision-model request carries at most 32 questions.")
        text = ticket.text.lower()
        return [self._answer(text, q) for q in questions]

    # -- internals ---------------------------------------------------------
    def _answer(self, text: str, q: DecisionQuestion) -> DecisionAnswer:
        if q.id == "category":
            scores = {
                cat: float(_count_hits(text, kws)) for cat, kws in CATEGORY_KEYWORDS.items()
            }
            scores["other"] = 0.35  # prior so unknown tickets land in "other"
            return DecisionAnswer(q.id, _softmax(scores, temperature=0.7))

        if q.id == "escalate_l2":
            hits = _count_hits(text, ESCALATION_SIGNALS)
            p_yes = 1.0 / (1.0 + math.exp(-(hits * 1.4 - 1.6)))
            return DecisionAnswer(q.id, {"yes": p_yes, "no": 1.0 - p_yes})

        if q.id == "urgency":
            hits = _count_hits(text, URGENCY_SIGNALS)
            score = min(1.0, 0.15 + hits * 0.28)
            return DecisionAnswer(q.id, {"score": score})

        if q.id == "language":
            italian_markers = (
                "il", "la", "non", "per", "che", "utente", "grazie", "buongiorno",
                "mio", "mia", "sono", "della", "del", "con", "una", "più",
                "è", "si", "ogni", "tutti", "impossibile", "bloccato", "scaduta",
            )
            it_hits = _count_hits(text, italian_markers)
            p_it = 0.85 if it_hits >= 2 else 0.15
            return DecisionAnswer(q.id, {"it": p_it, "en": 1.0 - p_it})

        # Generic fallback: uniform probabilities / mid score.
        if q.kind is QuestionKind.BOOLEAN:
            return DecisionAnswer(q.id, {"yes": 0.5, "no": 0.5})
        if q.kind is QuestionKind.CHOICE and q.options:
            p = 1.0 / len(q.options)
            return DecisionAnswer(q.id, {opt: p for opt in q.options})
        return DecisionAnswer(q.id, {"score": 0.5})


def detect_language_hint(text: str) -> str:
    """Tiny helper used by tests; the engine itself answers via questions."""
    return "it" if re.search(r"\b(il|la|non|per|che|utente)\b", text.lower()) else "en"
