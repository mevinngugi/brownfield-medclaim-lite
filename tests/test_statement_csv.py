"""Tests for the patient statement CSV export."""
from __future__ import annotations

import csv
from io import StringIO

from fastapi.testclient import TestClient

from medclaim import db
from medclaim.api import app
from medclaim.claims import void_claim
from medclaim.models import Statement, StatementLine


def test_statement_csv_endpoint_returns_200_with_csv_content(client, seed):
    conn = db.connect()
    try:
        conn.execute(
            "insert into patients (patient_id, name, mrn, payer_id) values (?, ?, ?, ?)",
            ("CSV-ENDPOINT", "Test", "TEST-ENDPOINT", "AETNA-002"),
        )
        conn.commit()
    finally:
        conn.close()
    claim = seed.claim(
        "CSV-ENDPOINT",
        12_345,
        adjustment_cents=50,
        service_date="2024-01-15",
    )

    response = TestClient(app).get("/patients/CSV-ENDPOINT/statement.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(StringIO(response.text)))
    assert rows == [
        ["claim_id", "service_date", "charge", "is_voided",
         "total_charges", "total_adjustments", "balance"],
        [claim.id, "2024-01-15", "123.45", "false", "", "", ""],
        ["TOTAL", "", "", "", "123.45", "0.50", "122.95"],
    ]


def test_statement_csv_includes_current_lines_and_totals(client, seed):
    patient_id = "CSV-PATIENT"
    conn = db.connect()
    try:
        conn.execute(
            "insert into patients (patient_id, name, mrn, payer_id) values (?, ?, ?, ?)",
            (patient_id, "Test", "TEST-CSV", "BCBS-001"),
        )
        conn.commit()
    finally:
        conn.close()
    active = seed.claim(patient_id, 10_001, 501, service_date="2023-12-31")
    legacy = seed.claim(patient_id, 205, 5, service_date="2024-01-01")
    voided = seed.claim(patient_id, 30_000, 1_000, service_date="2024-01-02")
    void_claim(voided.id)
    conn = db.connect()
    try:
        conn.execute("update claims set is_deleted = NULL where id = ?", (legacy.id,))
        conn.executemany(
            "insert into remittances (id, claim_id, paid_cents, posted_date) "
            "values (?, ?, ?, ?)",
            [("CSV-PAY", active.id, 1234, "2024-01-03"),
             ("CSV-VOID-PAY", voided.id, 5000, "2024-01-03")],
        )
        conn.commit()
    finally:
        conn.close()

    response = TestClient(app).get(f"/patients/{patient_id}/statement.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="statement.csv"'
    assert response.headers["cache-control"] == "no-store"
    assert list(csv.reader(StringIO(response.text))) == [
        ["claim_id", "service_date", "charge", "is_voided",
         "total_charges", "total_adjustments", "balance"],
        [active.id, "2023-12-31", "100.01", "false", "", "", ""],
        [legacy.id, "2024-01-01", "2.05", "false", "", "", ""],
        ["TOTAL", "", "", "", "102.06", "5.06", "84.66"],
    ]
    conn = db.connect()
    try:
        count = conn.execute(
            "select count(*) from statements where patient_id = ?", (patient_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_statement_csv_empty_patient_matches_statement_behavior(client):
    response = TestClient(app).get("/patients/UNKNOWN/statement.csv")

    assert response.status_code == 200
    assert list(csv.reader(StringIO(response.text))) == [
        ["claim_id", "service_date", "charge", "is_voided",
         "total_charges", "total_adjustments", "balance"],
        ["TOTAL", "", "", "", "0.00", "0.00", "0.00"],
    ]


def test_statement_csv_quotes_and_protects_text_and_formats_negative_cents(client, mocker):
    mocker.patch(
        "medclaim.api.build_statement",
        return_value=Statement(
            patient_id="test",
            total_charges_cents=1234567890123456789,
            total_adjustments_cents=1,
            balance_cents=-5,
            lines=[
                StatementLine("claim,\"quoted\"", "2024-01-01", 5),
                StatementLine("=1+1", " \t@formula", -5, True),
            ],
        ),
    )

    response = TestClient(app).get("/patients/test/statement.csv")

    assert list(csv.reader(StringIO(response.text))) == [
        ["claim_id", "service_date", "charge", "is_voided",
         "total_charges", "total_adjustments", "balance"],
        ['claim,"quoted"', "2024-01-01", "0.05", "false", "", "", ""],
        ["'=1+1", "' \t@formula", "-0.05", "true", "", "", ""],
        ["TOTAL", "", "", "", "12345678901234567.89", "0.01", "-0.05"],
    ]
