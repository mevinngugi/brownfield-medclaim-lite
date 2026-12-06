"""Render a patient statement as CSV."""
from __future__ import annotations

import csv
from io import StringIO

from medclaim.models import Statement


def _dollars(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    dollars, remainder = divmod(abs(cents), 100)
    return f"{sign}{dollars}.{remainder:02d}"


def _csv_text(value: str) -> str:
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def render_statement_csv(statement: Statement) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "claim_id", "service_date", "charge", "is_voided",
        "total_charges", "total_adjustments", "balance",
    ])
    for line in statement.lines:
        writer.writerow([
            _csv_text(line.claim_id), _csv_text(line.service_date),
            _dollars(line.charge_cents), str(line.is_voided).lower(), "", "", "",
        ])
    writer.writerow([
        "TOTAL", "", "", "", _dollars(statement.total_charges_cents),
        _dollars(statement.total_adjustments_cents), _dollars(statement.balance_cents),
    ])
    return output.getvalue()
