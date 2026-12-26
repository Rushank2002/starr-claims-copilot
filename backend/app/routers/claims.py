"""Officer workbench API (M5): queue, claim view, page images, decisions/overrides, audit."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import audit, jobqueue
from app.auth import current_user
from app.core.tasks import queue_decision
from app.db import get_db
from app.fraud.signals import codes
from app.models import AuditEvent, Claim, CoreSubmission, Document, Page, User
from app.pipeline import consolidate as cons
from app.pipeline.intake import IntakeError, create_claim
from app.rules import network as net

router = APIRouter(prefix="/api/claims", tags=["claims"])

DECISIONS = {"approve", "partial", "reject", "query"}
MAX_UPLOAD = 25 * 1024 * 1024


def _f(v):
    return float(v) if v is not None else None


def summary(c: Claim) -> dict:
    f = c.fields or {}
    return {
        "id": c.id,
        "claim_id": c.claim_id,
        "policy_number": c.policy_number,
        "claim_type": c.claim_type,
        "source": c.source,
        "status": c.status,
        "stage": c.stage,
        "progress": c.progress,
        "error": c.error,
        "patient_name": cons.value(f, "patient_name"),
        "diagnosis": cons.value(f, "diagnosis"),
        "hospital_name": cons.value(f, "hospital_name"),
        "total_billed": cons.value(f, "total_billed"),
        "auto_decision": c.auto_decision,
        "auto_payable": _f(c.auto_payable),
        "final_decision": c.final_decision,
        "final_payable": _f(c.final_payable),
        "final_by": c.final_by,
        "assigned_to": c.assigned_to,
        "fraud_flags": codes(c.fraud_flags or []),
        "core_status": c.core_status,
        "created_at": c.created_at,
        "ready_at": c.ready_at,
        "decided_at": c.decided_at,
        "cost_inr": c.cost_inr,
    }


@router.get("")
def list_claims(
    view: str = Query("queue", pattern="^(queue|decided|all|processing|flagged)$"),
    q: str | None = None,
    mine: bool = False,
    limit: int = Query(200, le=1000),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    stmt = select(Claim)
    if view == "queue":
        stmt = stmt.where(Claim.status == "ready", Claim.final_decision.is_(None))
    elif view == "decided":
        stmt = stmt.where(Claim.final_decision.is_not(None))
    elif view == "processing":
        stmt = stmt.where(Claim.status.in_(["queued", "processing", "failed"]))
    elif view == "flagged":
        stmt = stmt.where(Claim.auto_decision == "query", Claim.final_decision.is_(None))
    if mine:
        stmt = stmt.where(Claim.assigned_to == user.username)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Claim.claim_id.ilike(like), Claim.policy_number.ilike(like)))
    # Queue order: flagged first (they take longest), then oldest first (turnaround SLA)
    stmt = stmt.order_by((Claim.auto_decision == "query").desc(), Claim.created_at).limit(limit)
    rows = db.scalars(stmt).all()
    counts = dict(
        db.execute(select(Claim.status, func.count()).group_by(Claim.status)).all()
    )
    pending = db.scalar(select(func.count()).where(Claim.status == "ready", Claim.final_decision.is_(None)))
    return {"items": [summary(c) for c in rows], "counts": {**counts, "awaiting_decision": pending}}


@router.post("")
async def upload_claim(
    claim_id: str = Form(...),
    policy_number: str = Form(...),
    network: bool | None = Form(None),  # omitted = unknown: taken from the hospital registry, else asked
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if not files:
        raise HTTPException(400, "Attach at least one file")
    payload = []
    for f in files:
        data = await f.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, f"{f.filename} is larger than 25 MB")
        payload.append((f.filename or "file", data))
    try:
        claim = create_claim(db, claim_id=claim_id, policy_number=policy_number, files=payload, source="upload",
                             network=network, actor=user.username)
    except IntakeError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from e
    db.commit()
    return summary(claim)


def _claim(db: Session, pk: str) -> Claim:
    c = db.get(Claim, pk)
    if not c:
        raise HTTPException(404, "Claim not found")
    return c


@router.get("/{pk}")
def get_claim(pk: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = _claim(db, pk)
    pages = [
        {"id": p.id, "seq": p.seq, "document_id": p.document_id, "page_no": p.page_no, "doc_type": p.doc_type,
         "status": p.status, "width": p.width, "height": p.height, "duplicate_of": p.duplicate_of,
         "error": p.error, "extraction": p.extraction, "has_ocr": bool(p.ocr_words)}
        for p in c.pages
    ]
    docs = [{"id": d.id, "filename": d.filename, "content_type": d.content_type, "sha256": d.sha256}
            for d in db.scalars(select(Document).where(Document.claim_pk == pk)).all()]
    subs = db.scalars(select(CoreSubmission).where(CoreSubmission.claim_pk == pk).order_by(CoreSubmission.id)).all()
    return {
        **summary(c),
        "network": c.network,
        "fields": c.fields,
        "policy": c.policy,
        "adjudication": c.adjudication,
        "fraud_flag_details": c.fraud_flags or [],
        "quality_notes": c.quality_notes or [],
        "final_reason": c.final_reason,
        "timings": c.timings,
        "llm_tokens": {"in": c.llm_tokens_in, "out": c.llm_tokens_out},
        "pages": pages,
        "documents": docs,
        "core_reference": c.core_reference,
        "core_submissions": [
            {"id": s.id, "request_id": s.request_id, "decision": s.decision, "payable_amount": _f(s.payable_amount),
             "status": s.status, "core_status": s.core_status, "reference_number": s.reference_number,
             "attempts": s.attempts, "last_error": s.last_error, "created_at": s.created_at,
             "reconciled_at": s.reconciled_at}
            for s in subs
        ],
    }


@router.get("/{pk}/pages/{page_id}/image")
def page_image(pk: str, page_id: str, db: Session = Depends(get_db)):
    # Unauthenticated so <img src> works; ids are unguessable 128-bit tokens.
    p = db.get(Page, page_id)
    if not p or p.claim_pk != pk:
        raise HTTPException(404)
    return Response(p.image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/{pk}/pages/{page_id}/words")
def page_words(pk: str, page_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = db.get(Page, page_id)
    if not p or p.claim_pk != pk:
        raise HTTPException(404)
    return {"words": p.ocr_words or []}


@router.get("/{pk}/documents/{doc_id}")
def document_file(pk: str, doc_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    d = db.get(Document, doc_id)
    if not d or d.claim_pk != pk:
        raise HTTPException(404)
    return Response(d.data, media_type=d.content_type,
                    headers={"Content-Disposition": f'inline; filename="{d.filename}"'})


class DecisionIn(BaseModel):
    decision: str
    payable_amount: float = Field(ge=0)
    reason: str = ""
    push_to_core: bool = True


@router.post("/{pk}/decision")
def decide(pk: str, body: DecisionIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = _claim(db, pk)
    if c.status != "ready":
        raise HTTPException(409, "Claim is not ready for a decision")
    if body.decision not in DECISIONS:
        raise HTTPException(400, f"decision must be one of {sorted(DECISIONS)}")
    billed = cons.value(c.fields, "total_billed") or 0
    if body.decision == "reject" and body.payable_amount > 0:
        raise HTTPException(400, "A rejected claim has payable 0")
    if billed and body.payable_amount > float(billed) + 0.5:
        raise HTTPException(400, "Payable cannot exceed the amount billed")
    auto_d, auto_p = c.auto_decision, _f(c.auto_payable) or 0.0
    is_override = body.decision != auto_d or abs(body.payable_amount - auto_p) > 0.5
    if is_override and len(body.reason.strip()) < 10:
        raise HTTPException(400, "An override needs a reason (at least 10 characters)")
    previous = {"decision": c.final_decision, "payable": _f(c.final_payable)} if c.final_decision else None
    c.final_decision, c.final_payable = body.decision, round(body.payable_amount, 2)
    c.final_by, c.final_reason = user.username, body.reason.strip() or None
    c.decided_at = datetime.now(timezone.utc)
    audit.log(
        db, "officer_override" if is_override else "officer_approve", claim_pk=c.id, actor=user.username, human=True,
        auto_decision=auto_d, auto_payable=auto_p, decision=body.decision, payable=body.payable_amount,
        reason=body.reason.strip(), previous_final=previous,
    )
    if body.push_to_core:
        remarks = (body.reason.strip() or "; ".join((c.adjudication or {}).get("reasons") or []))[:900]
        queue_decision(db, c, body.decision, round(body.payable_amount, 2), remarks, user.username)
    db.commit()
    return summary(c)


@router.post("/{pk}/assign")
def assign(pk: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = _claim(db, pk)
    c.assigned_to = user.username
    audit.log(db, "assigned", claim_pk=c.id, actor=user.username, human=True)
    db.commit()
    return summary(c)


@router.post("/{pk}/reprocess")
def reprocess(pk: str, full: bool = False, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Re-run the pipeline. full=false keeps page extractions (re-adjudicate only: used after a rule change)."""
    c = _claim(db, pk)
    if full:
        for p in list(c.pages):
            db.delete(p)
    c.status, c.stage, c.progress, c.error = "queued", "queued", 0, None
    jobqueue.enqueue(db, "process_claim", {"claim_pk": c.id})
    audit.log(db, "reprocess", claim_pk=c.id, actor=user.username, human=True, full=full)
    db.commit()
    return summary(c)


class NetworkIn(BaseModel):
    network: bool
    remember: bool = True  # also record it for the hospital, so its next claims need no input


@router.post("/{pk}/network")
def set_network(pk: str, body: NetworkIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """M7: the officer sets whether the treating hospital is in Starr's network; the claim is re-adjudicated
    on its cached extraction (no LLM cost). Not allowed once a final decision is recorded."""
    c = _claim(db, pk)
    if c.final_decision:
        raise HTTPException(409, "A final decision is already recorded for this claim")
    hospital = cons.value(c.fields or {}, "hospital_name")
    before = c.network
    c.network = body.network
    if body.remember and hospital:
        net.remember(db, hospital, body.network, user.username)
    c.status, c.stage, c.progress, c.error = "queued", "queued", 0, None
    jobqueue.enqueue(db, "process_claim", {"claim_pk": c.id})
    audit.log(db, "network_set", claim_pk=c.id, actor=user.username, human=True, network=body.network,
              before=before, hospital=hospital, remembered=bool(body.remember and hospital))
    db.commit()
    return summary(c)


@router.post("/{pk}/core/reconcile")
def reconcile_claim(pk: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    _claim(db, pk)
    jobqueue.enqueue(db, "core_reconcile", {"claim_pk": pk}, max_attempts=1)
    db.commit()
    return {"queued": True}


@router.get("/{pk}/audit")
def claim_audit(pk: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(select(AuditEvent).where(AuditEvent.claim_pk == pk).order_by(AuditEvent.id)).all()
    return [{"id": r.id, "at": r.at, "actor": r.actor, "actor_type": r.actor_type, "action": r.action,
             "details": r.details} for r in rows]
