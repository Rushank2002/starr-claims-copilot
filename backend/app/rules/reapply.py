"""Re-apply rules to claims already read, without reading them again (no OCR, no LLM, no core call).

Used when the supervisor previews or publishes a rule version, or retires one. Everything the engine
needs was stored when the claim was processed: the consolidated fields, the policy snapshot, the
classified bill lines and condition, the network value and the blockers found before the rules ran.
The preview and the publish run exactly the same code, so what the supervisor saw is what is applied.

Only claims that are ready and have no final decision are touched: a decided claim keeps the rules
it was decided under.
"""
import re
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.config import get_settings
from app.models import Claim, Page
from app.pipeline import consolidate as cons
from app.rules import engine
from app.rules.policies import PLANS

NETWORK_BLOCKER = "Network status of the hospital is unknown"


def adjudication_record(code: str, res: engine.Result, *, flags: list, blockers: list, decision: str,
                        reasons: list, cond: dict, cond_llm, items: list, daycare_text: bool,
                        book: dict) -> dict:
    """The claim's stored adjudication (what the workbench shows). Shared by the pipeline and re-apply."""
    return {
        "plan": code,
        "plan_name": PLANS[code]["name"],
        "eligible": res.eligible,
        "reject_reasons": res.reject_reasons,
        "lines": res.lines,
        "steps": res.steps,
        "billed": float(res.billed),
        "payable": float(res.payable),
        "citations": engine.citation_texts(code, res.citations, book),
        "notes": res.notes,
        "params": res.params,
        "condition": cond,
        "condition_llm": cond_llm,
        "decision": decision,
        "reasons": reasons,
        "blockers": blockers + [b for b in res.blockers if b not in blockers],
        "input_blockers": list(blockers),  # found before the rules ran (re-apply starts from these)
        "items": items,  # the classified bill lines the engine was given
        "daycare_text": daycare_text,
        "ruleset": res.ruleset,
        "claim_type": res.claim_type,
    }


def _items_from_lines(lines: list[dict]) -> list[dict]:
    """Claims processed before the classified lines were stored: rebuild them from the result lines."""
    out = []
    for ln in lines:
        it = {k: ln.get(k) for k in ("id", "description", "amount", "category", "page_id", "seq", "box")}
        it["by"] = ln.get("classified_by", "rule")
        if ln.get("category") == "non_payable":
            m = re.match(r"Not payable: '(.+?)' is listed", ln.get("reason") or "")
            it["matched"] = m.group(1) if m else None
        elif ln.get("category") not in ("excluded", "pharmacy", "implants", "consumables", "diagnostics",
                                        "room_rent", "nursing", "doctor_visit", "surgeon", "anaesthetist", "ot"):
            it["clause"], it["reason"] = ln.get("clause"), ln.get("reason")
        out.append(it)
    return out


def _daycare_text(db: Session, claim: Claim) -> bool:
    rows = db.execute(select(Page.extraction).where(Page.claim_pk == claim.id, Page.doc_type == "discharge",
                                                    Page.duplicate_of.is_(None))).all()
    return any((r[0] or {}).get("day_care") for r in rows)


def inputs_for(db: Session, claim: Claim) -> engine.Inputs | None:
    a = claim.adjudication or {}
    code = a.get("plan")
    if not code or code not in PLANS or not a.get("lines") and not a.get("items"):
        return None
    fields, policy, params = claim.fields or {}, claim.policy or {}, a.get("params") or {}
    total = cons.value(fields, "total_billed")
    return engine.Inputs(
        plan=code,
        sum_insured=Decimal(str(policy.get("sum_insured") or cons.value(fields, "sum_insured") or 0)),
        first_policy_start=engine.to_date(policy.get("first_policy_start_date")),
        dob=engine.to_date(policy.get("date_of_birth") or cons.value(fields, "dob")),
        member_age=policy.get("age"),
        admission=engine.to_date(cons.value(fields, "admission_date")),
        discharge=engine.to_date(cons.value(fields, "discharge_date")),
        room=fields.get("room"),
        line_items=a.get("items") or _items_from_lines(a.get("lines") or []),
        condition=a.get("condition") or {},
        diagnosis=cons.value(fields, "diagnosis"),
        procedure=cons.value(fields, "procedure"),
        claim_type=claim.claim_type,
        network=params.get("network"),
        total_billed=Decimal(str(total)) if total is not None else None,
        daycare_text=a["daycare_text"] if "daycare_text" in a else _daycare_text(db, claim),
        ruleset=get_settings().ruleset_override or None,
    )


def _input_blockers(a: dict) -> list[str]:
    if "input_blockers" in a:
        return list(a["input_blockers"])
    return [b for b in a.get("blockers") or [] if not b.startswith(NETWORK_BLOCKER)]


def recompute(db: Session, claim: Claim, book: dict) -> dict | None:
    """The claim's adjudication under `book`, or None if it cannot be re-applied (nothing stored to work from)."""
    inp = inputs_for(db, claim)
    if inp is None:
        return None
    a = claim.adjudication
    res = engine.adjudicate(inp, book)
    res.params.update({k: a["params"][k] for k in ("network_source", "hospital") if k in (a.get("params") or {})})
    flags = claim.fraud_flags or []
    blockers = _input_blockers(a)
    decision, reasons = engine.decide(res, flags, blockers, get_settings().approve_tolerance_pct)
    for _ in flags:
        res.cite("7.4")
    return adjudication_record(inp.plan, res, flags=flags, blockers=blockers, decision=decision, reasons=reasons,
                               cond=a.get("condition") or {}, cond_llm=a.get("condition_llm"),
                               items=inp.line_items, daycare_text=inp.daycare_text, book=book)


def open_claims(db: Session) -> list[Claim]:
    return list(db.scalars(select(Claim).where(Claim.status == "ready", Claim.final_decision.is_(None))
                           .order_by(Claim.created_at)).all())


def impact(db: Session, book: dict) -> dict:
    """What `book` would change. Only claims whose rule version changes are recomputed."""
    from app.rules.policies import RULESET_LEGACY, ruleset_for

    changes, same, skipped = [], 0, 0
    override = get_settings().ruleset_override or None
    for c in open_claims(db):
        a = c.adjudication or {}
        if not a.get("plan"):
            skipped += 1
            continue
        adm = engine.to_date(cons.value(c.fields or {}, "admission_date"))
        target = override if override in book else ruleset_for(adm, book)
        if target == (a.get("ruleset") or RULESET_LEGACY):  # processed before versions were stored: the base rules
            same += 1
            continue
        new = recompute(db, c, book)
        if new is None:
            skipped += 1
            continue
        changes.append({
            "id": c.id, "claim_id": c.claim_id, "patient_name": cons.value(c.fields or {}, "patient_name"),
            "plan": a.get("plan"), "admission_date": adm.isoformat() if adm else None,
            "from_ruleset": a.get("ruleset"), "to_ruleset": new["ruleset"],
            "old_decision": c.auto_decision, "new_decision": new["decision"],
            "old_payable": float(c.auto_payable) if c.auto_payable is not None else None,
            "new_payable": new["payable"],
            "_record": new,
        })
    moved = [x for x in changes if x["old_payable"] != x["new_payable"] or x["old_decision"] != x["new_decision"]]
    return {"changes": changes, "moved": len(moved), "version_only": len(changes) - len(moved),
            "unchanged": same, "skipped": skipped}


def public(imp: dict) -> dict:
    return {**{k: v for k, v in imp.items() if k != "changes"},
            "changes": [{k: v for k, v in x.items() if k != "_record"} for x in imp["changes"]]}


def apply(db: Session, imp: dict, actor: str, reason: str, version: str) -> int:
    """Write the recomputed adjudications. The caller commits (together with the version change)."""
    now = datetime.now(timezone.utc)
    for x in imp["changes"]:
        c = db.get(Claim, x["id"])
        if c is None or c.final_decision or c.status != "ready":
            continue  # decided or picked up meanwhile: leave it
        rec = x["_record"]
        c.adjudication = rec
        c.auto_decision, c.auto_payable = rec["decision"], rec["payable"]
        c.ready_at = c.ready_at or now
        audit.log(db, "rules_reapplied", claim_pk=c.id, actor=actor, human=True, reason=reason, version=version,
                  from_ruleset=x["from_ruleset"], to_ruleset=x["to_ruleset"],
                  before={"decision": x["old_decision"], "payable": x["old_payable"]},
                  after={"decision": rec["decision"], "payable": rec["payable"]})
    return len(imp["changes"])
