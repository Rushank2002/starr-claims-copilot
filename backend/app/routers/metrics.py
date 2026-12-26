"""Turnaround and operations metrics for the workbench (M5) and the eval results (G1)."""
import statistics
from datetime import datetime
from collections import Counter, defaultdict

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user
from app.core.soap import client
from app.db import get_db
from app.pipeline import llm
from app.models import AuditEvent, Claim, CoreSubmission, EvalRun, Job
from app.rules.policies import ENDORSEMENTS, PLANS, all_wordings

router = APIRouter(prefix="/api", tags=["metrics"], dependencies=[Depends(current_user)])


def _stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    xs = sorted(xs)
    pick = lambda q: xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))]  # noqa: E731
    return {"n": len(xs), "avg": round(statistics.mean(xs), 2), "p50": round(pick(0.5), 2), "p90": round(pick(0.9), 2),
            "max": round(xs[-1], 2)}


@router.get("/metrics")
def metrics(db: Session = Depends(get_db)):
    claims = db.scalars(select(Claim)).all()
    to_ready, to_decision, officer_time = [], [], []
    per_officer: dict[str, dict] = defaultdict(lambda: {"decided": 0, "overrides": 0, "mins": []})
    step_ms: dict[str, list] = defaultdict(list)
    # received -> ready is measured from the latest time the claim was queued (upload, or a reprocess),
    # so re-running a claim after a rule change does not show up as hours of pipeline time.
    queued_at: dict[str, datetime] = {}
    for j in db.scalars(select(Job).where(Job.kind == "process_claim")).all():
        pk = (j.payload or {}).get("claim_pk")
        if pk and (pk not in queued_at or j.created_at > queued_at[pk]):
            queued_at[pk] = j.created_at
    for c in claims:
        if c.ready_at:
            start = queued_at.get(c.id, c.created_at)
            if start > c.ready_at:
                start = c.created_at
            to_ready.append((c.ready_at - start).total_seconds())
        if c.decided_at:
            to_decision.append((c.decided_at - c.created_at).total_seconds() / 3600)
            if c.ready_at:
                officer_time.append((c.decided_at - c.ready_at).total_seconds() / 60)
        for k, v in (c.timings or {}).items():
            if k.endswith("_ms"):
                step_ms[k[:-3]].append(v)
    overrides = db.scalars(select(AuditEvent).where(AuditEvent.action == "officer_override")).all()
    approves = db.scalars(select(AuditEvent).where(AuditEvent.action == "officer_approve")).all()
    for e in approves + overrides:
        per_officer[e.actor]["decided"] += 1
        if e.action == "officer_override":
            per_officer[e.actor]["overrides"] += 1
    human = len(overrides) + len(approves)
    costs = [c.cost_inr or 0.0 for c in claims if c.status == "ready"]  # OCR-only claims cost 0 and count
    pages_ocr = sum((c.timings or {}).get("pages_ocr", 0) for c in claims)
    pages_llm = sum((c.timings or {}).get("pages_llm", 0) for c in claims)
    subs = db.scalars(select(CoreSubmission)).all()
    jobs = Counter(j.status for j in db.scalars(select(Job).where(Job.kind == "process_claim")).all())
    cs = client().stats
    return {
        "claims": {
            "total": len(claims),
            "by_status": Counter(c.status for c in claims),
            "by_auto_decision": Counter(c.auto_decision for c in claims if c.auto_decision),
            "by_final_decision": Counter(c.final_decision for c in claims if c.final_decision),
            "awaiting_decision": sum(1 for c in claims if c.status == "ready" and not c.final_decision),
            "flagged": sum(1 for c in claims if c.fraud_flags),
        },
        "turnaround": {
            "received_to_ready_seconds": _stats(to_ready),
            "ready_to_decision_minutes": _stats(officer_time),
            "received_to_decision_hours": _stats(to_decision),
            "baseline_days": 4,
        },
        "officers": {
            "decisions": human,
            "overrides": len(overrides),
            "override_rate": round(len(overrides) / human, 3) if human else None,
            "per_officer": {k: {"decided": v["decided"], "overrides": v["overrides"]} for k, v in per_officer.items()},
        },
        "pipeline": {
            "step_latency_ms": {k: _stats(v) for k, v in sorted(step_ms.items())},
            "cost_inr_per_claim": _stats(costs),
            "pages_by_extractor": {"ocr": pages_ocr, "llm": pages_llm,
                                   "ocr_share": round(pages_ocr / (pages_ocr + pages_llm), 3) if pages_ocr + pages_llm else None},
            "llm_providers": llm.provider_status(),
            "jobs": jobs,
        },
        "core": {
            "submissions": Counter(s.status for s in subs),
            "client": {"calls": cs.calls, "logins": cs.logins, "retries": cs.retries,
                       "session_refreshes": cs.session_refreshes, "last_ms": round(cs.last_ms)},
        },
    }


@router.get("/evals")
def evals(db: Session = Depends(get_db)):
    runs = db.scalars(select(EvalRun).order_by(EvalRun.id.desc()).limit(20)).all()
    return [{"id": r.id, "created_at": r.created_at, "label": r.label, "metrics": r.metrics} for r in runs]


@router.get("/evals/{run_id}")
def eval_run(run_id: int, db: Session = Depends(get_db)):
    r = db.get(EvalRun, run_id)
    return {"id": r.id, "created_at": r.created_at, "label": r.label, "metrics": r.metrics, "per_claim": r.per_claim} if r else {}


@router.get("/policies")
def policies():
    w = all_wordings()
    return [{"code": code, **{k: v for k, v in p.items() if k != "wording"}, "clauses": w[code],
             "endorsements": ENDORSEMENTS} for code, p in PLANS.items()]


@router.get("/audit")
def audit_feed(limit: int = 200, db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 1000))).all()
    return [{"id": r.id, "at": r.at, "claim_pk": r.claim_pk, "actor": r.actor, "actor_type": r.actor_type,
             "action": r.action, "details": r.details} for r in rows]
