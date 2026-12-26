"""Automated-test hook, kept exactly as specified in the brief. Enabled only when EVAL_HOOK_ENABLED=true.

POST /api/eval/claims {"claim_id", "policy_number", "files": [url...], "network": bool}
  -> {"status_url"}
GET  <status_url>
  -> {"status": "queued|processing|ready|failed", "result": {decision, payable_amount, fields{...}, fraud_flags[...],
                                                               claim_type: "inpatient"|"daycare"}}
claim_type was added by the M7 change request; everything else is unchanged.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.fraud.signals import codes
from app.models import Claim
from app.pipeline import consolidate as cons
from app.pipeline.intake import create_claim

router = APIRouter(prefix="/api/eval", tags=["eval-hook"])


def _enabled() -> None:
    if not get_settings().eval_hook_enabled:
        raise HTTPException(404, "Not found")


class EvalClaimIn(BaseModel):
    claim_id: str = Field(min_length=1, max_length=64)
    policy_number: str = Field(min_length=1, max_length=64)
    files: list[str] = Field(min_length=1, max_length=60)
    network: bool | None = None


@router.post("/claims", dependencies=[Depends(_enabled)], status_code=202)
def submit(body: EvalClaimIn, request: Request, db: Session = Depends(get_db)):
    claim = create_claim(db, claim_id=body.claim_id, policy_number=body.policy_number, urls=body.files,
                         source="eval", network=body.network,
                         actor="system:eval-hook")
    db.commit()
    base = get_settings().public_base_url.rstrip("/") or str(request.base_url).rstrip("/")
    return {"status_url": f"{base}/api/eval/claims/{claim.id}", "id": claim.id}


def result_of(c: Claim) -> dict | None:
    if c.status != "ready":
        return None
    f = c.fields or {}
    return {
        "decision": c.auto_decision,
        "payable_amount": float(c.auto_payable or 0),
        "fields": {
            "patient_name": cons.value(f, "patient_name"),
            "admission_date": cons.value(f, "admission_date"),
            "discharge_date": cons.value(f, "discharge_date"),
            "diagnosis": cons.value(f, "diagnosis"),
            "total_billed": cons.value(f, "total_billed"),
        },
        "fraud_flags": codes(c.fraud_flags or []),
        "claim_type": c.claim_type if c.claim_type in ("inpatient", "daycare") else "inpatient",
    }


@router.get("/claims/{pk}", dependencies=[Depends(_enabled)])
def status(pk: str, db: Session = Depends(get_db)):
    c = db.get(Claim, pk)
    if not c:
        raise HTTPException(404, "Unknown claim")
    status_ = c.status if c.status in ("queued", "processing", "ready", "failed") else "processing"
    out = {"status": status_, "result": result_of(c)}
    if status_ == "failed":
        out["error"] = c.error
    else:
        out["progress"] = c.progress
        out["stage"] = c.stage
    return out
