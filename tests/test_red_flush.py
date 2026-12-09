import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import main
from app.database import SessionLocal
from app.main import app, get_db
from app.models import AuditLog, InstallmentState, Invoice, InvoiceStatus, ReissueLink


@pytest.fixture()
def client():
    with SessionLocal() as db:
        version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "0001_red_flush", f"unexpected migration version: {version}"
        db.execute(text("TRUNCATE reissue_links, audit_logs, red_flush_requests, installment_states, invoices CASCADE"))
        db.commit()

    def override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def seed_invoice(status="active", issued_at=None):
    invoice_id, installment_id = uuid.uuid4(), uuid.uuid4()
    with SessionLocal.begin() as db:
        invoice = Invoice(
            id=invoice_id, org_id=uuid.uuid4(), site_id=uuid.uuid4(), installment_id=installment_id,
            invoice_status=InvoiceStatus.issued, issued_at=issued_at or datetime.now(timezone.utc),
            created_by="fixture",
        )
        db.add(invoice)
        db.add(InstallmentState(installment_id=installment_id, invoice_status=status))
    return invoice_id, installment_id


def headers(role="finance"):
    return {"user-id": "tester", "role": role}


def test_red_flush_allows_reissue_linked_to_original(client):
    invoice_id, installment_id = seed_invoice()
    request = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(), json={"reason": "contract_change"})
    assert request.status_code == 201
    result = client.post(f"/red-flush-requests/{request.json()['request_id']}/finance-approve", headers=headers())
    assert result.status_code == 200
    assert result.json()["installment_invoice_status"] == "not_invoiced"
    new_invoice = client.post(f"/invoices/{invoice_id}/reissue", headers=headers(), json={"installment_id": str(installment_id)})
    assert new_invoice.status_code == 201
    assert new_invoice.json()["reissue_of"] == str(invoice_id)
    with SessionLocal() as db:
        assert db.get(ReissueLink, uuid.UUID(new_invoice.json()["invoice_id"])).reissue_of == invoice_id


def test_cancelled_installment_becomes_red_flushed(client):
    invoice_id, _ = seed_invoice(status="cancelled")
    request = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(), json={"reason": "lease_termination"})
    result = client.post(f"/red-flush-requests/{request.json()['request_id']}/finance-approve", headers=headers())
    assert result.status_code == 200
    assert result.json()["installment_invoice_status"] == "red_flushed"


def test_prior_month_requires_owner_approval_before_provider(client, monkeypatch):
    invoice_id, _ = seed_invoice(issued_at=datetime(2020, 1, 15, tzinfo=timezone.utc))
    calls = []
    monkeypatch.setattr(main, "red_flush_provider", lambda invoice, request: calls.append(request.id) or "mock-red")
    request = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(), json={"reason": "other", "explanation": "test"})
    approval = client.post(f"/red-flush-requests/{request.json()['request_id']}/finance-approve", headers=headers())
    assert approval.status_code == 200
    assert approval.json()["status"] == "pending_owner"
    assert calls == []
    owner = client.post(f"/red-flush-requests/{request.json()['request_id']}/owner-approve", headers=headers("venue_owner"))
    assert owner.status_code == 200
    assert calls == [uuid.UUID(request.json()["request_id"])]


def test_partial_red_flush_returns_422(client):
    invoice_id, _ = seed_invoice()
    response = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(),
                           json={"reason": "contract_change", "partial": True})
    assert response.status_code == 422
    assert response.json()["detail"] == "部分红冲不在本期范围"


def test_cross_month_owner_approval_can_be_configured_off(client, monkeypatch):
    invoice_id, _ = seed_invoice(issued_at=datetime(2020, 1, 15, tzinfo=timezone.utc))
    monkeypatch.setattr(main, "CROSS_MONTH_OWNER_APPROVAL_REQUIRED", False)
    calls = []
    monkeypatch.setattr(main, "red_flush_provider", lambda invoice, request: calls.append(request.id) or "mock-red")
    request = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(), json={"reason": "contract_change"})
    result = client.post(f"/red-flush-requests/{request.json()['request_id']}/finance-approve", headers=headers())
    assert result.status_code == 200
    assert result.json()["status"] == "completed"
    assert len(calls) == 1


def test_other_reason_requires_explanation_and_role_checks(client):
    invoice_id, _ = seed_invoice()
    missing = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(), json={"reason": "other"})
    assert missing.status_code == 422
    request = client.post(f"/invoices/{invoice_id}/red-flush", headers=headers(),
                          json={"reason": "other", "explanation": "test reason"})
    denied = client.post(f"/red-flush-requests/{request.json()['request_id']}/finance-approve", headers=headers("member"))
    assert denied.status_code == 403
    with SessionLocal() as db:
        assert db.query(AuditLog).count() == 1
