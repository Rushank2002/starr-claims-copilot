"""Core-system jobs: policy lookup (cached), decision push (outbox), status reconciliation."""
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, jobqueue
from app.core.soap import CoreError, PolicyNotFound, client
from app.db import session_scope
from app.models import Claim, CoreSubmission, PolicyCache
from app.worker import handler

log = logging.getLogger("core.tasks")
POLICY_TTL = timedelta(hours=6)


def fetch_policy(db: Session, policy_number: str) -> dict | None:
    """Policy record from cache or core. Returns None if the core says it does not exist."""
    cached = db.get(PolicyCache, policy_number)
    if cached and cached.fetched_at and datetime.now(timezone.utc) - _aware(cached.fetched_at) < POLICY_TTL:
        return cached.data
    try:
        data = client().get_policy(policy_number)
    except PolicyNotFound:
        return None
    if cached:
        cached.data, cached.fetched_at = data, datetime.now(timezone.utc)
    else:
        db.add(PolicyCache(policy_number=policy_number, data=data))
    db.flush()
    return data


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def request_id_for(claim: Claim, decision: str, amount: float, version: int) -> str:
    """Stable id per (claim, decision content, version): a retry re-sends the same id, so the core
    returns the first result instead of creating a second submission."""
    raw = f"{claim.id}|{decision}|{amount:.2f}|{version}"
    return "STARR-" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def queue_decision(db: Session, claim: Claim, decision: str, amount: float, remarks: str, actor: str) -> CoreSubmission:
    prior = db.scalars(select(CoreSubmission).where(CoreSubmission.claim_pk == claim.id)).all()
    for p in prior:
        if p.status == "pending":
            p.status = "superseded"
    sub = CoreSubmission(
        claim_pk=claim.id, claim_id=claim.claim_id, decision=decision, payable_amount=amount, remarks=remarks,
        request_id=request_id_for(claim, decision, amount, len(prior) + 1),
    )
    db.add(sub)
    db.flush()
    claim.core_status = "PUSH_QUEUED"
    jobqueue.enqueue(db, "core_push", {"submission_id": sub.id}, max_attempts=6)
    audit.log(db, "core_push_queued", claim_pk=claim.id, actor=actor, human=not actor.startswith("system"),
              request_id=sub.request_id, decision=decision, amount=amount)
    return sub


@handler("core_push")
def push_decision(payload: dict, last_attempt: bool) -> None:
    with session_scope() as db:
        sub = db.get(CoreSubmission, payload["submission_id"])
        if sub is None or sub.status in ("sent", "superseded"):
            return  # idempotent: nothing to do
        sub.attempts += 1
        claim = db.get(Claim, sub.claim_pk)
        try:
            res = client().submit_decision(sub.claim_id, sub.decision, float(sub.payable_amount), sub.remarks, sub.request_id)
        except CoreError as e:
            sub.last_error = str(e)
            if last_attempt:
                sub.status = "failed"
                if claim:
                    claim.core_status = "PUSH_FAILED"
                audit.log(db, "core_push_failed", claim_pk=sub.claim_pk, actor="system:core", error=str(e))
                db.commit()
                return
            db.commit()
            raise
        sub.status = "sent"
        sub.reference_number = res.get("reference_number")
        sub.core_status = res.get("status")
        if claim:
            claim.core_status = res.get("status") or "SUBMITTED"
            claim.core_reference = res.get("reference_number")
        audit.log(db, "core_push_ok", claim_pk=sub.claim_pk, actor="system:core", request_id=sub.request_id,
                  reference=sub.reference_number, core_status=sub.core_status)


@handler("core_reconcile")
def reconcile(payload: dict, last_attempt: bool) -> None:
    """Compare what we sent with what the core reports; heal drift."""
    with session_scope() as db:
        q = select(CoreSubmission).where(CoreSubmission.status == "sent")
        if payload.get("claim_pk"):
            q = q.where(CoreSubmission.claim_pk == payload["claim_pk"])
        subs = db.scalars(q.order_by(CoreSubmission.updated_at).limit(payload.get("limit", 15))).all()
        for sub in subs:
            try:
                st = client().get_claim_status(sub.claim_id)
            except CoreError as e:
                log.info("reconcile %s failed: %s", sub.claim_id, e)
                continue
            claim = db.get(Claim, sub.claim_pk)
            sub.reconciled_at = datetime.now(timezone.utc)
            drift = None
            if st["status"] in (None, "", "PENDING", "NOT_FOUND") and sub.status == "sent":
                drift = "core has no decision for a submission we recorded as sent; re-pushing (same RequestId)"
                jobqueue.enqueue(db, "core_push", {"submission_id": sub.id}, max_attempts=6)
                sub.status = "pending"
            elif st.get("payable_amount") is not None and abs(st["payable_amount"] - float(sub.payable_amount)) > 0.5:
                drift = f"core shows payable {st['payable_amount']} but we sent {float(sub.payable_amount)}"
            sub.core_status = st["status"]
            if claim:
                claim.core_status = st["status"]
                claim.core_reference = st.get("reference_number") or claim.core_reference
            audit.log(db, "core_reconciled", claim_pk=sub.claim_pk, actor="system:core",
                      core_status=st["status"], drift=drift)
