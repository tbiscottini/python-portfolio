"""CLI demo: triage the synthetic tickets, print a table, write a CSV.

Usage:
    python -m ticket_triage.cli
    python -m ticket_triage.cli --input data/tickets.json --output results.csv
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from .engine import LocalMockDecisionEngine
from .models import Ticket
from .triage import triage_all

ROOT = Path(__file__).resolve().parent.parent


def load_tickets(path: Path) -> list[Ticket]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [Ticket(**row) for row in raw]


def print_table(results) -> None:
    header = f"{'ID':<9} {'Lang':<5} {'Category':<18} {'Conf':>5} {'Pri':<4} {'L2?':<4} {'P(L2)':>6} {'Urg':>5}  Next action"
    print(header)
    print("-" * len(header))
    for r in results:
        print(
            f"{r.ticket_id:<9} {r.language:<5} {r.category:<18} "
            f"{r.category_confidence:>5.2f} {r.priority:<4} "
            f"{'YES' if r.escalate_l2 else 'no':<4} {r.escalate_probability:>6.2f} "
            f"{r.urgency_score:>5.2f}  {r.next_action}"
        )


def write_csv(results, path: Path) -> None:
    rows = [r.as_row() for r in results]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic IT ticket triage demo")
    parser.add_argument("--input", type=Path, default=ROOT / "data" / "tickets.json")
    parser.add_argument("--output", type=Path, default=ROOT / "results.csv")
    args = parser.parse_args(argv)

    tickets = load_tickets(args.input)
    engine = LocalMockDecisionEngine()  # swap for CopilotDecisionEngine when approved
    results = triage_all(engine, tickets)

    print(f"Triaged {len(results)} synthetic tickets (local mock decision engine)\n")
    print_table(results)
    write_csv(results, args.output)
    print(f"\nCSV written to {args.output}  (import it in Power BI: Get Data > Text/CSV)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
