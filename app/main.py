import uuid
import os
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import AuditLog, FlushStatus, InstallmentState, Invoice, InvoiceStatus, RedFlushRequest, ReissueLink

app = FastAPI(title="Invoice red flush service")
CROSS_MONTH_OWNER_APPROVAL_REQUIRED = os.getenv("CROSS_MONTH_OWNER_APPROVAL_REQUIRED", "true").lower() == "true"


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class Actor(BaseModel):
    user_id: str
    role: str


def get_actor(
    user_id: Annotated[str, Header()], role: Annotated[str, Header()]
) -> Actor:
    # Replace this request identity stub with the S2-IAM dependency in integration.
    return Actor(user_id=user_id, role=role)


class Reason(str, Enum):
    incorrect_invoice_info = "incorrect_invoice_info"
    contract_change = "contract_change"
    lease_termination = "lease_termination"
    other = "other"


class FlushBody(BaseModel):
    reason: Reason
    explanation: str | None = None
    partial: bool = False


class ReissueBody(BaseModel):
    installment_id: uuid.UUID


def audit(db: Session, actor: Actor, invoice: Invoice, action: str, detail: str):
    db.add(AuditLog(
        org_id=invoice.org_id, site_id=invoice.site_id, actor=actor.user_id,
        action=action, entity_id=invoice.id, detail=detail,
    ))


def red_flush_provider(invoice: Invoice, request: RedFlushRequest) -> str:
    """Provider adapter stub. Replace with the invoicing-provider integration."""
    return f"mock-red-invoice-{request.id}"


def is_prior_month(issued_at: datetime, now: datetime) -> bool:
    return (issued_at.year, issued_at.month) < (now.year, now.month)


@app.post("/invoices/{invoice_id}/red-flush", status_code=201)
def request_red_flush(
    invoice_id: uuid.UUID, body: FlushBody, db: Session = Depends(get_db),
    actor: Actor = Depends(get_actor),
):
    if body.partial:
        raise HTTPException(422, "部分红冲不在本期范围")
    if body.reason == Reason.other and not (body.explanation or "").strip():
        raise HTTPException(422, "原因选择其他时必填说明")
    invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.deleted_at.is_(None)))
    if not invoice:
        raise HTTPException(404, "发票不存在")
    if invoice.invoice_status != InvoiceStatus.issued:
        raise HTTPException(409, "仅已开具发票可申请红冲")
    request = RedFlushRequest(
        org_id=invoice.org_id, site_id=invoice.site_id, invoice_id=invoice.id,
        reason=body.reason.value, explanation=body.explanation,
        status=FlushStatus.pending_finance, created_by=actor.user_id,
    )
    db.add(request)
    audit(db, actor, invoice, "red_flush.requested", f"request={request.id};reason={body.reason.value}")
    db.commit()
    return {"request_id": str(request.id), "status": request.status.value}


def finish_flush(db: Session, actor: Actor, invoice: Invoice, request: RedFlushRequest):
    installment_status = db.scalar(
        select(InstallmentState.invoice_status).where(InstallmentState.installment_id == invoice.installment_id)
    )
    if installment_status is None:
        raise HTTPException(404, "分期不存在")
    red_invoice_id = red_flush_provider(invoice, request)
    new_status = InvoiceStatus.red_flushed if installment_status == "cancelled" else InvoiceStatus.not_invoiced
    db.execute(
        InstallmentState.__table__.update()
        .where(InstallmentState.installment_id == invoice.installment_id)
        .values(invoice_status=new_status.value)
    )
    request.status = FlushStatus.completed
    invoice.invoice_status = InvoiceStatus.red_flushed
    audit(db, actor, invoice, "red_flush.completed", f"red_invoice_id={red_invoice_id};installment_status={new_status.value}")
    db.commit()
    return {"request_id": str(request.id), "status": request.status.value, "red_invoice_id": red_invoice_id,
            "installment_invoice_status": new_status.value}


@app.post("/red-flush-requests/{request_id}/finance-approve")
def finance_approve(
    request_id: uuid.UUID, db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    if actor.role != "finance":
        raise HTTPException(403, "需要财务审核角色")
    request = db.get(RedFlushRequest, request_id)
    if not request or request.status != FlushStatus.pending_finance:
        raise HTTPException(404, "待审核红冲申请不存在")
    invoice = db.get(Invoice, request.invoice_id)
    if CROSS_MONTH_OWNER_APPROVAL_REQUIRED and is_prior_month(invoice.issued_at, datetime.now(timezone.utc)):
        request.status = FlushStatus.pending_owner
        audit(db, actor, invoice, "red_flush.finance_approved", "waiting for owner approval")
        db.commit()
        return {"request_id": str(request.id), "status": request.status.value}
    audit(db, actor, invoice, "red_flush.finance_approved", "")
    return finish_flush(db, actor, invoice, request)


@app.post("/red-flush-requests/{request_id}/owner-approve")
def owner_approve(
    request_id: uuid.UUID, db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    if actor.role != "venue_owner":
        raise HTTPException(403, "需要会所负责人角色")
    request = db.get(RedFlushRequest, request_id)
    if not request or request.status != FlushStatus.pending_owner:
        raise HTTPException(404, "待负责人审批红冲申请不存在")
    invoice = db.get(Invoice, request.invoice_id)
    audit(db, actor, invoice, "red_flush.owner_approved", "")
    # This approval endpoint is the final gate before provider submission.
    result = finish_flush(db, actor, invoice, request)
    return result


@app.post("/invoices/{invoice_id}/reissue", status_code=201)
def reissue(
    invoice_id: uuid.UUID, body: ReissueBody, db: Session = Depends(get_db),
    actor: Actor = Depends(get_actor),
):
    original = db.get(Invoice, invoice_id)
    if not original or original.invoice_status != InvoiceStatus.red_flushed:
        raise HTTPException(409, "原发票需红冲完成后才能重开")
    state = db.scalar(select(InstallmentState.invoice_status).where(
        InstallmentState.installment_id == body.installment_id
    ))
    if state != InvoiceStatus.not_invoiced.value:
        raise HTTPException(409, "分期当前不可开票")
    replacement = Invoice(
        org_id=original.org_id, site_id=original.site_id, installment_id=body.installment_id,
        invoice_status=InvoiceStatus.issued, issued_at=datetime.now(timezone.utc),
        created_by=actor.user_id,
    )
    db.add(replacement)
    db.flush()
    db.add(ReissueLink(new_invoice_id=replacement.id, reissue_of=original.id))
    audit(db, actor, original, "invoice.reissued", f"new_invoice_id={replacement.id}")
    db.commit()
    return {"invoice_id": str(replacement.id), "reissue_of": str(original.id)}


