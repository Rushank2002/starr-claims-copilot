"""Officer chat grounded on ONE claim's documents (bonus).

The model sees only this claim's page extractions, the computed adjudication and the plan's clauses.
It must cite [page N] or [clause X.Y]; answers without a valid citation are marked ungrounded.
It can explain numbers but never changes them: decisions stay with the engine and the officer.
"""
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import audit
from app.auth import current_user
from app.db import get_db
from app.models import Claim, User
from app.pipeline import llm
from app.rules.policies import PLANS, clauses

router = APIRouter(prefix="/api/claims", tags=["chat"])


class ChatIn(BaseModel):
    question: str
    history: list[dict] = []


def _context(c: Claim) -> tuple[str, set[str], set[str]]:
    parts, pages, cl = [], set(), set()
    for p in c.pages:
        if p.extraction and not p.duplicate_of:
            ex = {k: v for k, v in p.extraction.items() if v not in (None, [], "") and k not in ("extractor",)}
            parts.append(f"[page {p.seq}] ({p.doc_type}) " + json.dumps(ex, ensure_ascii=False))
            pages.add(str(p.seq))
    adj = c.adjudication or {}
    if adj.get("lines"):
        parts.append("ADJUDICATION lines: " + json.dumps(
            [{k: l[k] for k in ("description", "amount", "payable", "clause", "reason")} for l in adj["lines"]]))
        parts.append("ADJUDICATION steps: " + json.dumps(adj.get("steps")))
        parts.append(f"Decision {adj.get('decision')}, payable {adj.get('payable')}, reasons {adj.get('reasons')}")
    if c.fraud_flags:
        parts.append("FRAUD FLAGS: " + json.dumps([f["detail"] for f in c.fraud_flags]))
    plan = adj.get("plan")
    if plan in PLANS:
        for k, v in clauses(PLANS[plan]["wording"]).items():
            parts.append(f"[clause {k}] {v}")
            cl.add(k)
    if c.policy:
        parts.append("POLICY RECORD (core system): " + json.dumps(c.policy))
    return "\n".join(parts), pages, cl


@router.post("/{pk}/chat")
def chat(pk: str, body: ChatIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = db.get(Claim, pk)
    if not c:
        raise HTTPException(404, "Claim not found")
    if not llm.available():
        raise HTTPException(503, "Chat needs the LLM (GROQ_API_KEY) to be configured")
    ctx, pages, cls = _context(c)
    system = (
        "You help an insurance claims officer understand ONE claim. Use ONLY the context below. "
        "Cite every fact as [page N] or [clause X.Y]. If the context does not contain the answer, say so. "
        "Do not invent amounts; quote the computed numbers. Answer in the language of the question (English or Hindi). "
        'Return JSON {"answer": str}.\n\nCONTEXT:\n' + ctx
    )
    msgs = [{"role": "system", "content": system}]
    for h in body.history[-6:]:
        if h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str):
            msgs.append({"role": h["role"], "content": h["content"][:2000]})
    msgs.append({"role": "user", "content": body.question[:2000]})
    usage = llm.Usage()
    out = llm.chat_json(msgs, vision=False, step="chat", usage=usage, max_tokens=800)
    answer = str(out.get("answer") or "")
    cited_pages = set(re.findall(r"\[page (\d+)\]", answer))
    cited_clauses = set(re.findall(r"\[clause (\d+\.\d+)\]", answer))
    grounded = bool(cited_pages or cited_clauses) and cited_pages <= pages and cited_clauses <= cls
    audit.log(db, "officer_chat", claim_pk=c.id, actor=user.username, human=True,
              question=body.question[:300], grounded=grounded, cost_inr=round(usage.cost_inr, 4))
    db.commit()
    return {"answer": answer, "grounded": grounded, "cited_pages": sorted(cited_pages, key=int),
            "cited_clauses": sorted(cited_clauses), "cost_inr": round(usage.cost_inr, 4)}
