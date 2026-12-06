"""Characterization tests for the current statement builder."""
from __future__ import annotations

from datetime import datetime

import pytest

from medclaim import db
from medclaim.billing.statement import build_statement
from medclaim.claims import void_claim


class FrozenDatetime(datetime):
    @classmethod
    def utcnow(cls):
        return cls(2024, 7, 1, 12)


@pytest.fixture
def patient(client, mocker):
    mocker.patch("medclaim.billing.statement.datetime", FrozenDatetime)
    conn = db.connect()
    try:
        conn.executemany(
            "insert into patients (patient_id, name, mrn, payer_id) values (?, ?, ?, ?)",
            [
                ("TEST-AETNA", "Test", "TEST-A", "AETNA-002"),
                ("TEST-BCBS", "Test", "TEST-B", "BCBS-001"),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return "TEST-AETNA"


def test_simple_claim_render_and_persistence(patient, seed):
    claim = seed.claim(patient, 10_001, service_date="2024-06-01")
    first = build_statement(patient)
    second = build_statement(patient)

    assert (first.total_charges_cents, first.total_adjustments_cents, first.balance_cents) == (
        10_001, 0, 10_001
    )
    assert [(line.claim_id, line.service_date, line.charge_cents, line.is_voided)
            for line in first.lines] == [(claim.id, "2024-06-01", 10_001, False)]
    assert "Service month 2024-06" in first.rendered_text
    assert "      you may owe (est)      2501" in first.rendered_text
    assert "Estimated to owe        2501" in first.rendered_text
    assert "Balance due            10001" in first.rendered_text
    assert "Claims on statement: 1" in first.rendered_text
    assert first.statement_id != second.statement_id

    conn = db.connect()
    try:
        rows = conn.execute(
            "select id, patient_id, total_charges_cents, total_adjustments_cents, balance_cents "
            "from statements where patient_id = ?",
            (patient,),
        ).fetchall()
    finally:
        conn.close()
    assert {row["id"] for row in rows} == {first.statement_id, second.statement_id}
    assert all(
        (row["patient_id"], row["total_charges_cents"],
         row["total_adjustments_cents"], row["balance_cents"])
        == (patient, 10_001, 0, 10_001)
        for row in rows
    )


def test_claim_months_aging_statuses_and_partial_payment(patient, seed):
    dates = ("2024-03-01", "2024-04-01", "2024-05-01", "2024-05-31", "2024-06-01")
    claims = [seed.claim(patient, 10_000, service_date=date) for date in dates]
    conn = db.connect()
    try:
        conn.execute("update claims set status = ? where id = ?", ("denied", claims[3].id))
        conn.executemany(
            "insert into remittances (id, claim_id, paid_cents, posted_date) "
            "values (?, ?, ?, ?)",
            [
                ("TEST-R1", claims[0].id, 1_000, "2024-06-01"),
                ("TEST-R2", claims[0].id, 2_500, "2024-06-02"),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    stmt = build_statement(patient)
    text = stmt.rendered_text
    assert [line.claim_id for line in stmt.lines] == [claim.id for claim in claims]
    assert (stmt.total_charges_cents, stmt.total_adjustments_cents, stmt.balance_cents) == (
        50_000, 0, 46_500
    )
    month_headers = [f"Service month 2024-{month}" for month in ("03", "04", "05", "06")]
    assert [text.index(header) for header in month_headers] == sorted(
        text.index(header) for header in month_headers
    )
    assert "  2024-05    charges    20000  adjust        0" in text
    assert f"  {claims[3].id:<14} {10_000:8d} [denied]" in text
    assert "Payments received       3500" in text
    assert "Estimated to owe       10000" in text
    assert "Aging  0-30 2500  31-60 2500  61-90 2500  90+ 2500" in text
    assert "** account past due: balance over 90 days **" in text
    assert f"  {claims[0].id:<14} paid {3_500:8d}  (35% of charge)" in text
    assert "Some claims are still with your insurer;" not in text
    assert "Claims on statement: 5" in text


@pytest.mark.parametrize(
    ("charge", "adjustment", "balance", "estimate"),
    [(10_001, 500, 9_501, 2_001), (10_000, 3_000, 7_000, 0)],
)
def test_adjustment_and_estimate_clamp(patient, seed, charge, adjustment, balance, estimate):
    seed.claim(patient, charge, adjustment, service_date="2024-06-01")
    stmt = build_statement(patient)
    assert (stmt.total_charges_cents, stmt.total_adjustments_cents, stmt.balance_cents) == (
        charge, adjustment, balance
    )
    assert f"      adjustment        -{adjustment:8d}" in stmt.rendered_text
    assert "Adjustments reflect discounts or" in stmt.rendered_text
    if estimate:
        assert f"      you may owe (est) {estimate:9d}" in stmt.rendered_text
        assert f"Estimated to owe  {estimate:10d}" in stmt.rendered_text
    else:
        assert "you may owe (est)" not in stmt.rendered_text
        assert "Estimated to owe" not in stmt.rendered_text


def test_voided_claim_and_legacy_null_flag(patient, seed):
    patient_id = "TEST-BCBS"
    active = seed.claim(patient_id, 10_000, service_date="2024-06-01")
    legacy = seed.claim(patient_id, 20_000, service_date="2024-06-02")
    voided = seed.claim(patient_id, 30_000, 1_000, service_date="2024-06-03")
    void_claim(voided.id, reason="duplicate")
    conn = db.connect()
    try:
        conn.execute("update claims set is_deleted = NULL where id = ?", (legacy.id,))
        conn.execute(
            "insert into remittances (id, claim_id, paid_cents, posted_date) "
            "values (?, ?, ?, ?)",
            ("TEST-VOID-PAYMENT", voided.id, 7_000, "2024-06-03"),
        )
        conn.commit()
    finally:
        conn.close()

    stmt = build_statement(patient_id)
    assert [(line.claim_id, line.is_voided) for line in stmt.lines] == [
        (active.id, False), (legacy.id, False)
    ]
    assert (stmt.total_charges_cents, stmt.total_adjustments_cents, stmt.balance_cents) == (
        30_000, 0, 30_000
    )
    assert "Claims on statement: 2" in stmt.rendered_text
    assert "Payments received          0" in stmt.rendered_text
    assert voided.id not in stmt.rendered_text
    conn = db.connect()
    try:
        row = conn.execute(
            "select total_charges_cents, total_adjustments_cents, balance_cents "
            "from statements where id = ?",
            (stmt.statement_id,),
        ).fetchone()
    finally:
        conn.close()
    assert tuple(row) == (30_000, 0, 30_000)


def test_old_claim_uses_latest_contract_despite_service_date(patient, seed):
    seed.claim("TEST-BCBS", 10_000, service_date="2023-12-31")
    stmt = build_statement("TEST-BCBS")
    assert "Contract as of 2023-12-31: 70% allowed" in stmt.rendered_text
    assert "      you may owe (est)      3000" in stmt.rendered_text
    assert stmt.balance_cents == 10_000


def test_crossing_contract_boundary_resolves_once_for_newest_date(patient, seed, mocker):
    older = seed.claim("TEST-BCBS", 10_000, service_date="2023-12-31")
    newer = seed.claim("TEST-BCBS", 10_000, service_date="2024-01-01")
    from medclaim.billing import statement

    resolver = mocker.spy(statement, "resolve_contract")
    stmt = build_statement("TEST-BCBS")

    resolver.assert_called_once_with("BCBS-001", "2024-01-01")
    assert [line.claim_id for line in stmt.lines] == [older.id, newer.id]
    assert (stmt.total_charges_cents, stmt.total_adjustments_cents, stmt.balance_cents) == (
        20_000, 0, 20_000
    )
    assert "Contract as of 2024-01-01: 70% allowed" in stmt.rendered_text
    assert stmt.rendered_text.count("      you may owe (est)      3000") == 2
    assert "Estimated to owe        6000" in stmt.rendered_text
    assert stmt.rendered_text.index("Service month 2023-12") < stmt.rendered_text.index(
        "Service month 2024-01"
    )
