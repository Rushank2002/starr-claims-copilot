"""Deterministic adjudication. No LLM in this file.

Input: consolidated claim fields, the member's policy record (from the core system), item and
condition classifications. Output: per-line payable with a reason and clause, a waterfall of
claim-level steps (billed -> payable), and the eligibility verdict.

Money is Decimal throughout. A proportionally reduced line (4.1/4.2) is rounded to the rupee (half up),
line by line (this matches all 20 gold claims); other amounts keep paise until the final rupee rounding.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import re

from app.rules.policies import BUILTIN_BOOK, COMMON, clause_text, ruleset_for

D0 = Decimal("0")
PAISE = Decimal("0.01")


def money(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(PAISE, ROUND_HALF_UP)


def rupees(x: Decimal) -> Decimal:
    return x.quantize(Decimal("1"), ROUND_HALF_UP)


def fmt(x) -> str:
    d = Decimal(str(x)).quantize(PAISE, ROUND_HALF_UP)
    s = f"{d:,.2f}"
    return "Rs " + (s[:-3] if s.endswith(".00") else s)


def to_date(s) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y += d.year
    m += 1
    import calendar

    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def age_on(dob: date | None, on: date | None) -> int | None:
    if not dob or not on:
        return None
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


@dataclass
class Inputs:
    plan: str  # SMART | FAMILY | SENIOR
    sum_insured: Decimal
    first_policy_start: date | None
    dob: date | None
    member_age: int | None
    admission: date | None
    discharge: date | None
    room: dict | None  # {type, rate_per_day, days}
    line_items: list[dict]  # [{id, description, amount, category, clause, by, matched}]
    condition: dict  # {accident, specific_condition, excluded}
    diagnosis: str | None = None
    procedure: str | None = None
    claim_type: str = "inpatient"  # declared at intake; the engine decides the type it adjudicates under
    network: bool | None = None  # None = not known
    total_billed: Decimal | None = None
    daycare_text: bool = False  # the discharge summary says "day care" / "day-care"
    ruleset: str | None = None  # None = chosen by admission date (the normal case)


@dataclass
class Result:
    eligible: bool = True
    reject_reasons: list[dict] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    billed: Decimal = D0
    payable: Decimal = D0
    citations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    claim_type: str = "inpatient"  # inpatient | daycare
    ruleset: str = ""
    blockers: list[str] = field(default_factory=list)  # facts the rules need and do not have

    def cite(self, clause: str) -> None:
        if clause and clause not in self.citations:
            self.citations.append(clause)


def room_limit_per_day(plan: str, room_type: str, si: Decimal, numbers: dict | None = None) -> Decimal:
    rl = (numbers or BUILTIN_BOOK[next(iter(BUILTIN_BOOK))]["plans"][plan])["room_limit"]
    key = "icu" if room_type == "icu" else "normal"
    if rl["basis"] == "pct_of_si":
        return money(si * Decimal(str(rl[key])) / 100)
    return money(rl[key])


CLAIM_TYPE_LABEL = {"inpatient": "Inpatient", "daycare": "Day-care"}


def adjudicate(inp: Inputs, book: dict[str, dict] | None = None) -> Result:
    """book: the rule versions in force (app/rules/rulebook.py); None = the built-in versions."""
    book = book or BUILTIN_BOOK
    r = Result()
    r.billed = money(inp.total_billed if inp.total_billed is not None else sum(money(i["amount"]) for i in inp.line_items))
    adm = inp.admission

    # ---------------------------------------------------------------- rule version + claim type (M7)
    r.ruleset = inp.ruleset if inp.ruleset in book else ruleset_for(adm, book)
    rules = book[r.ruleset]
    plan = rules["plans"][inp.plan]  # this version's numbers for the member's plan
    if not rules.get("builtin"):
        r.cite(r.ruleset)  # a version published from the workbench is cited like an endorsement
    same_day = bool(adm and inp.discharge and adm == inp.discharge)
    if rules["daycare"] and (inp.daycare_text or same_day):
        r.claim_type = "daycare"
        r.cite("E1")
        why = "the discharge summary says day care" if inp.daycare_text else "admission and discharge are on the same date"
        r.notes.append(f"Day-care claim: {why} (endorsement E1). Room-rent limit 4.1 and proportion 4.2 do not apply.")
    elif same_day or inp.daycare_text:
        r.notes.append("Same-day / day-care treatment admitted before 1 Jan 2027: the day-care rules are not in force "
                       "for this admission, so the inpatient rules apply.")
    r.params.update({"ruleset": r.ruleset, "claim_type": r.claim_type})

    # ---------------------------------------------------------------- eligibility (clauses 3.x, 5.2)
    if inp.condition.get("excluded"):
        r.eligible = False
        r.reject_reasons.append({"clause": "5.2", "reason": "Treatment falls under a permanent exclusion (clause 5.2)."})
    if inp.first_policy_start and adm:
        initial_end = inp.first_policy_start.toordinal() + rules["initial_waiting_days"]
        if adm.toordinal() < initial_end and not inp.condition.get("accident"):
            r.eligible = False
            r.reject_reasons.append({
                "clause": "3.1",
                "reason": f"Admission on {adm} is within {rules['initial_waiting_days']} days of the first policy "
                          f"start date {inp.first_policy_start} and the illness is not an accident (clause 3.1).",
            })
        sc = inp.condition.get("specific_condition")
        if sc:
            eligible_from = add_months(inp.first_policy_start, rules["specific_waiting_months"])
            if adm < eligible_from:
                r.eligible = False
                r.reject_reasons.append({
                    "clause": "3.2",
                    "reason": f"{sc.title()} is payable only after {rules['specific_waiting_months']} months of "
                              f"continuous cover (eligible from {eligible_from}); admission was {adm} (clause 3.2).",
                })
    elif not inp.first_policy_start:
        r.notes.append("First policy start date unknown: waiting periods (3.1, 3.2) not checked.")
    for rr in r.reject_reasons:
        r.cite(rr["clause"])

    # ---------------------------------------------------------------- room rent proportion (4.1 / 4.2)
    ratio = Decimal("1")
    limit = None
    room = inp.room or {}
    rate = money(room.get("rate_per_day")) if room.get("rate_per_day") else None
    days = room.get("days")
    if rate is None and r.claim_type != "daycare":
        rr_amt = sum((money(i["amount"]) for i in inp.line_items if i.get("category") == "room_rent"), D0)
        if rr_amt > 0:
            if not days and adm and inp.discharge and inp.discharge > adm:
                days = (inp.discharge - adm).days
            days = days or 1
            rate = money(rr_amt / days)
            r.notes.append(f"Room rate not printed; derived {fmt(rate)}/day from room rent over {days} day(s).")
    room_type = room.get("type") or "normal"
    if r.claim_type == "daycare":
        rate = None  # no room stay to cap (E1)
    if rate and rate > 0:
        limit = room_limit_per_day(inp.plan, room_type, inp.sum_insured, plan)
        r.params.update({"room_type": room_type, "room_rate": float(rate), "room_limit": float(limit), "room_days": days})
        if rate > limit:
            ratio = limit / rate
            r.params["proportion"] = float(round(ratio, 6))

    # ---------------------------------------------------------------- line items
    prop_cats = set(COMMON["proportional_categories"])
    for it in inp.line_items:
        amt = money(it["amount"])
        cat = it.get("category") or "other_payable"
        line = {
            "id": it.get("id"), "description": it["description"], "amount": float(amt), "category": cat,
            "classified_by": it.get("by", "rule"), "page_id": it.get("page_id"), "seq": it.get("seq"),
            "box": it.get("box"),
        }
        if cat == "non_payable":
            pay, clause = D0, "5.1"
            reason = f"Not payable: '{it.get('matched') or it['description']}' is listed under non-payable items (clause 5.1)."
        elif cat == "excluded":
            pay, clause = D0, "5.2"
            reason = "Excluded treatment (clause 5.2)."
        elif r.claim_type == "daycare" and cat in prop_cats:
            pay, clause = amt, "E1"
            reason = ("Day-care claim: no room-rent limit or proportionate deduction, payable in full (endorsement E1)."
                      if cat == "room_rent" else "Payable in full: day-care claims are not reduced in the room-rent proportion (endorsement E1).")
        elif cat == "room_rent" and ratio < 1:
            pay, clause = rupees(amt * ratio), "4.1"
            reason = (f"Room rent capped at {fmt(limit)}/day ({room_type.upper() if room_type == 'icu' else 'normal room'}) "
                      f"against {fmt(rate)}/day charged (clause 4.1).")
        elif cat in prop_cats and ratio < 1:
            pay, clause = rupees(amt * ratio), "4.2"
            reason = (f"Paid in the room-rent proportion {limit:,.0f}/{rate:,.0f} = {float(ratio):.4f} "
                      f"because the room exceeded its limit (clause 4.2).")
        elif cat in prop_cats:
            pay, clause = amt, ("4.1" if cat == "room_rent" else "2.1")
            reason = ("Room rent within the limit of " + fmt(limit) + "/day (clause 4.1)." if cat == "room_rent" and limit
                      else "Payable in full (clause 2.1).")
        elif cat in ("pharmacy", "implants", "consumables", "diagnostics"):
            pay, clause = amt, "4.2" if ratio < 1 else "2.1"
            reason = ("Payable in full: pharmacy, implants, consumables and diagnostics are not reduced (clause 4.2)."
                      if ratio < 1 else "Payable in full (clause 2.1).")
        else:
            pay, clause = amt, it.get("clause") or "2.1"
            reason = it.get("reason") or "Payable in full (clause 2.1)."
            if it.get("by") == "none":
                reason = "Unrecognised item paid in full pending officer review (no rule matched)."
                r.notes.append(f"Unrecognised bill line '{it['description']}' needs officer review.")
        line.update({"payable": float(pay), "deduction": float(amt - pay), "clause": clause, "reason": reason})
        r.lines.append(line)
        r.cite(clause)

    items_total = sum((money(l["amount"]) for l in r.lines), D0)
    payable = sum((money(l["payable"]) for l in r.lines), D0)
    r.steps.append({"step": "billed", "label": "Total billed (bill)", "amount": float(r.billed), "clause": None})
    if items_total != r.billed:
        r.steps.append({"step": "items_total", "label": "Sum of bill line items", "amount": float(items_total), "clause": None})
    r.steps.append({"step": "after_lines",
                    "label": ("After line-item rules (5.1; day-care, so no 4.1/4.2)" if r.claim_type == "daycare"
                              else "After line-item rules (5.1, 4.1, 4.2)"),
                    "amount": float(payable), "clause": None})

    # ---------------------------------------------------------------- sub-limits (4.3)
    if inp.condition.get("specific_condition") == "cataract":
        text = f"{inp.diagnosis or ''} {inp.procedure or ''}".lower()
        eyes = 2 if ("bilateral" in text or "both eyes" in text) else 1
        cap = money(Decimal(plan["cataract_sublimit"]) * eyes)
        if payable > cap:
            payable = cap
        r.steps.append({"step": "sublimit", "label": f"Cataract sub-limit {fmt(cap)} ({eyes} eye)", "amount": float(payable), "clause": "4.3"})
        r.cite("4.3")

    # ---------------------------------------------------------------- co-pay (6.1 age, E2 non-network), after all deductions
    age = age_on(inp.dob, adm) if inp.dob else inp.member_age
    r.params["age_at_admission"] = age
    cp = plan.get("copay")
    age_pct = 0
    if cp and (cp.get("min_age", 0) == 0 or (age is not None and age >= cp["min_age"])):
        age_pct = cp["pct"]
    nn_pct = 0
    if rules["non_network_copay_pct"]:
        if inp.network is False:
            nn_pct = rules["non_network_copay_pct"]
        elif inp.network is None:
            r.blockers.append("Network status of the hospital is unknown: set it on the claim (a non-network hospital "
                              f"carries a {rules['non_network_copay_pct']}% co-pay, endorsement E2).")
    total_pct = age_pct + nn_pct
    cap = rules["copay_cap_pct"]
    capped = bool(cap and total_pct > cap)
    if capped:
        total_pct = cap
    if total_pct:
        parts = []
        if age_pct:
            parts.append(f"age {age_pct}%" + (f" (age {age} at admission)" if age is not None else ""))
            r.cite("6.1")
        if nn_pct:
            parts.append(f"non-network hospital {nn_pct}%")
            r.cite("E2")
        label = f"Co-pay {total_pct}%: " + " + ".join(parts)
        if capped:
            label += f" = {age_pct + nn_pct}%, capped at {cap}%"
        payable = money(payable * (Decimal(100) - Decimal(total_pct)) / 100)
        r.steps.append({"step": "copay", "label": label, "amount": float(payable),
                        "clause": ", ".join(c for c, on in (("6.1", age_pct), ("E2", nn_pct)) if on)})
    r.params.update({"copay_pct": total_pct, "copay_age_pct": age_pct, "copay_non_network_pct": nn_pct,
                     "network": inp.network})

    # ---------------------------------------------------------------- sum insured (1.3)
    if inp.sum_insured and payable > inp.sum_insured:
        payable = money(inp.sum_insured)
        r.steps.append({"step": "si_cap", "label": "Capped at sum insured", "amount": float(payable), "clause": "1.3"})
        r.cite("1.3")

    if not r.eligible:
        payable = D0
        r.steps.append({"step": "ineligible", "label": "Not admissible: " + "; ".join(x["clause"] for x in r.reject_reasons),
                        "amount": 0.0, "clause": r.reject_reasons[0]["clause"]})

    r.payable = rupees(payable)
    r.steps.append({"step": "payable", "label": "Payable (rounded to rupee)", "amount": float(r.payable), "clause": None})
    r.params.update({"plan": inp.plan, "sum_insured": float(inp.sum_insured)})
    return r


def decide(res: Result, fraud_flags: list[dict], blockers: list[str], tolerance_pct: float) -> tuple[str, list[str]]:
    """Decision is a pure function of the computed numbers and flags (kept out of the LLM)."""
    reasons: list[str] = [f"{CLAIM_TYPE_LABEL.get(res.claim_type, res.claim_type)} claim, rules {res.ruleset}"]
    blockers = list(blockers) + [b for b in res.blockers if b not in blockers]
    if fraud_flags or blockers:
        reasons += [f["detail"] for f in fraud_flags] + blockers
        return "query", reasons
    if not res.eligible or res.payable <= 0:
        reasons += [r["reason"] for r in res.reject_reasons] or ["Nothing payable after policy rules."]
        return "reject", reasons
    deducted = res.billed - res.payable
    share = (deducted / res.billed * 100) if res.billed else Decimal(0)
    if deducted <= 0 or share <= Decimal(str(tolerance_pct)):
        reasons.append("Payable as per policy" + (f"; routine deductions of {fmt(deducted)}" if deducted > 0 else ""))
        return "approve", reasons
    reasons.append(f"Payable {fmt(res.payable)} of {fmt(res.billed)} billed after policy deductions")
    return "partial", reasons


def citation_texts(plan: str, clauses_: list[str], book: dict[str, dict] | None = None) -> list[dict]:
    def key(c: str):  # numbered clauses first, then E1, E2 and published rule versions
        return (0, "", tuple(int(x) for x in c.split("."))) if re.fullmatch(r"\d+(\.\d+)*", c) else (1, c, ())
    return [{"clause": c, "text": clause_text(plan, c, book)} for c in sorted(set(clauses_), key=key)]
