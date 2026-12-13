import json
import unittest
from pathlib import Path

from ticket_triage.copilot_adapter import CopilotDecisionEngine
from ticket_triage.engine import LocalMockDecisionEngine
from ticket_triage.models import Ticket
from ticket_triage.questions import triage_questions
from ticket_triage.triage import triage_all, triage_ticket

ROOT = Path(__file__).resolve().parent.parent


class TestMockEngine(unittest.TestCase):
    def setUp(self):
        self.engine = LocalMockDecisionEngine()

    def test_probabilities_sum_to_one(self):
        ticket = Ticket(id="T1", text="La VPN si disconnette, connessione instabile")
        for answer in self.engine.ask(ticket, triage_questions()):
            if answer.question_id == "urgency":
                self.assertTrue(0.0 <= answer.probabilities["score"] <= 1.0)
            else:
                self.assertAlmostEqual(sum(answer.probabilities.values()), 1.0, places=6)

    def test_max_32_questions(self):
        ticket = Ticket(id="T2", text="password scaduta")
        with self.assertRaises(ValueError):
            self.engine.ask(ticket, triage_questions() * 9)  # 36 questions

    def test_deterministic(self):
        ticket = Ticket(id="T3", text="Outlook non scarica la posta, casella piena")
        first = triage_ticket(self.engine, ticket)
        second = triage_ticket(self.engine, ticket)
        self.assertEqual(first.as_row(), second.as_row())


class TestTriage(unittest.TestCase):
    def setUp(self):
        self.engine = LocalMockDecisionEngine()

    def test_password_ticket_category(self):
        r = triage_ticket(self.engine, Ticket(id="T4", text="Password scaduta, account bloccato, login impossibile"))
        self.assertEqual(r.category, "account_password")
        self.assertEqual(r.language, "it")

    def test_english_vpn_ticket(self):
        r = triage_ticket(self.engine, Ticket(id="T5", text="VPN connection drops, network latency, urgent"))
        self.assertEqual(r.category, "network_vpn")
        self.assertEqual(r.language, "en")

    def test_production_down_escalates(self):
        r = triage_ticket(
            self.engine,
            Ticket(id="T6", text="SAP blocked, production down, line stopped, whole department, urgent"),
        )
        self.assertTrue(r.escalate_l2)
        self.assertIn(r.priority, ("P1", "P2"))

    def test_dataset_loads_and_triages(self):
        raw = json.loads((ROOT / "data" / "tickets.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(raw), 20)
        results = triage_all(self.engine, [Ticket(**row) for row in raw])
        self.assertEqual(len(results), len(raw))
        for r in results:
            self.assertIn(r.priority, ("P1", "P2", "P3", "P4"))
            self.assertTrue(r.next_action)


class TestAdapterGuardrail(unittest.TestCase):
    def test_real_adapter_is_disabled(self):
        with self.assertRaises(NotImplementedError):
            CopilotDecisionEngine().ask(Ticket(id="T7", text="test"), triage_questions())


if __name__ == "__main__":
    unittest.main()
