"""Focused tests for the extracted statement collaborators."""
from __future__ import annotations

from datetime import datetime

from medclaim.billing import statement
from medclaim.models import Contract


class FrozenDatetime(datetime):
    @classmethod
    def utcnow(cls):
        return cls(2024, 7, 1, 12)


def test_aggregate_charges_includes_adjustments_payments_and_newest_date():
    claims = [
        ({"id": "C-1", "service_date": "2024-06-01", "amount_cents": 10_001,
          "adjustment_cents": 500, "status": "submitted"}, {"paid": 2_000}),
        ({"id": "C-2", "service_date": "2024-05-01", "amount_cents": 5_000,
          "adjustment_cents": 0, "status": "denied"}, {"paid": 0}),
    ]

    charges, adjustments, payments, newest, working = statement._aggregate_charges(claims)

    assert (charges, adjustments, payments, newest) == (15_001, 500, 2_000, "2024-06-01")
    assert working == [
        {"id": "C-1", "service_date": "2024-06-01", "month": "2024-06",
         "charge": 10_001, "adjustment": 500, "paid": 2_000, "status": "submitted"},
        {"id": "C-2", "service_date": "2024-05-01", "month": "2024-05",
         "charge": 5_000, "adjustment": 0, "paid": 0, "status": "denied"},
    ]
    assert statement._aggregate_charges([]) == (0, 0, 0, None, [])


def test_statement_contract_uses_newest_date_or_today_and_zero_for_missing(mocker):
    mocker.patch.object(statement, "datetime", FrozenDatetime)
    resolver = mocker.patch.object(statement, "resolve_contract")
    contract = Contract(rate_pct=70, effective_date="2024-01-01")
    resolver.return_value = contract

    assert statement._statement_contract("BCBS-001", "2023-12-31") == (
        "2023-12-31", contract, 70
    )
    resolver.assert_called_once_with("BCBS-001", "2023-12-31")
    resolver.reset_mock()
    resolver.return_value = None
    assert statement._statement_contract("BCBS-001", None) == ("2024-07-01", None, 0)
    resolver.assert_called_once_with("BCBS-001", "2024-07-01")


def test_render_statement_preserves_estimate_and_aging(mocker):
    mocker.patch.object(statement, "datetime", FrozenDatetime)
    working = [
        {"id": "C-1", "service_date": "2024-04-01", "month": "2024-04",
         "charge": 10_001, "adjustment": 500, "paid": 0, "status": "submitted"},
    ]
    contract = Contract(rate_pct=75, effective_date="2023-01-01")

    lines, text = statement._render_statement(
        "TEST", "AETNA-002", working, contract, "2024-04-01", 75, (10_001, 500, 0, 9_501)
    )

    assert [(line.claim_id, line.charge_cents, line.is_voided) for line in lines] == [
        ("C-1", 10_001, False)
    ]
    assert "Contract as of 2024-04-01: 75% allowed" in text
    assert "      adjustment        -     500" in text
    assert "      you may owe (est)      2001" in text
    assert "Balance due             9501" in text
    assert "Aging  0-30 0  31-60 0  61-90 0  90+ 2001" in text
    assert "** account past due: balance over 90 days **" in text


def test_render_empty_statement_without_contract(mocker):
    mocker.patch.object(statement, "datetime", FrozenDatetime)

    lines, text = statement._render_statement(
        "TEST", "AETNA-002", [], None, "2024-07-01", 0, (0, 0, 0, 0)
    )

    assert lines == []
    assert text == "\n".join([
        "=" * 44,
        "PATIENT STATEMENT",
        "Account: TEST",
        "Payer:   AETNA-002",
        "=" * 44,
        "",
        "=" * 44,
        "Total charges              0",
        "Total adjustments          0",
        "Payments received          0",
        "Balance due                0",
        "Claims on statement: 0",
        "=" * 44,
        "",
        "Summary by service month",
        "-" * 44,
        "",
        "Messages",
        "-" * 44,
        "  Your account is paid in full. Thank you.",
        "",
        "=" * 44,
    ])
