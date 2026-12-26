"""Fraud and quality signals (M4). Deterministic: each flag carries the evidence an officer needs.

Flag codes (fixed by the test hook): duplicate_bill | impossible_dates | total_mismatch | name_age_mismatch
"""
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Claim, Page
from app.rules.engine import age_on, to_date

# Note: no image-similarity rule. Measured on this dataset, two DIFFERENT bills on the same hospital
# template are closer in pHash (distance 2) than a re-photo of the SAME bill (6), so image hashes
# raise false duplicates on templated text documents. Duplicates are matched on content instead.


def _norm_name(s: str | None) -> str:
    s = re.sub(r"^(mr|mrs|ms|miss|shri|smt|dr|master|baby)\.?\s+", "", (s or "").lower().strip())
    return " ".join(sorted(re.sub(r"[^a-z ]", " ", s).split()))


def name_similarity(a: str | None, b: str | None) -> float:
    na, nb = _norm_name(a), _norm_name(b)
    if not na or not nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def _norm_bill_no(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _flag(code: str, detail: str, **evidence) -> dict:
    return {"code": code, "detail": detail, "evidence": evidence}


def check_dates(fields: dict) -> list[dict]:
    flags = []
    latest_ok = datetime.now(timezone.utc).date() + timedelta(days=get_settings().future_date_grace_days)
    adm_sources = {r["seq"]: r for r in fields.get("admission_date", {}).get("sources", [])}
    dis_sources = {r["seq"]: r for r in fields.get("discharge_date", {}).get("sources", [])}
    for seq in sorted(set(adm_sources) & set(dis_sources)):
        a, d = to_date(adm_sources[seq]["value"]), to_date(dis_sources[seq]["value"])
        if a and d and d < a:
            flags.append(_flag("impossible_dates",
                               f"Discharge date {d} is before admission date {a} on page {seq} ({adm_sources[seq]['doc_type']}).",
                               page_seq=seq, admission=str(a), discharge=str(d)))
    for key in ("admission_date", "discharge_date", "bill_date"):
        for r in fields.get(key, {}).get("sources", []):
            v = r["value"]
            dv = to_date(v)
            if v and dv is None and re.match(r"\d{4}-\d{2}-\d{2}", str(v)):
                flags.append(_flag("impossible_dates", f"{key.replace('_', ' ').title()} '{v}' on page {r['seq']} is not a real calendar date.",
                                   page_seq=r["seq"], value=v))
            elif dv and dv > latest_ok:
                flags.append(_flag("impossible_dates", f"{key.replace('_', ' ').title()} {dv} on page {r['seq']} is too far in the future.",
                                   page_seq=r["seq"], value=str(dv)))
    adm = to_date(fields.get("admission_date", {}).get("value"))
    for b in fields.get("bills", []):
        bd = to_date(b.get("bill_date")) if b.get("bill_date") else None
        if bd and adm and bd < adm:
            flags.append(_flag("impossible_dates", f"Bill dated {bd} is before admission {adm} (page {b['seq']}).", page_seq=b["seq"]))
    return _dedupe(flags)


def check_totals(fields: dict) -> list[dict]:
    flags = []
    for b in fields.get("bills", []):
        total, s = b.get("total"), b.get("items_sum")
        if total is not None and s and abs(total - s) > 1:
            flags.append(_flag("total_mismatch",
                               f"Bill {b.get('bill_number') or ''} on page {b['seq']} prints total Rs {total:,.0f} but its "
                               f"line items add up to Rs {s:,.0f} (difference Rs {total - s:,.0f}).",
                               page_seq=b["seq"], printed_total=total, items_sum=s))
    return flags


def check_identity(fields: dict, policy: dict | None) -> list[dict]:
    flags = []
    thr = get_settings().name_match_threshold
    names = fields.get("patient_name", {}).get("sources", [])
    ref_name = (policy or {}).get("member_name") or (names[0]["value"] if names else None)
    ref_label = "policy record" if (policy or {}).get("member_name") else f"page {names[0]['seq']}" if names else ""
    for r in names:
        sim = name_similarity(ref_name, r["value"])
        if sim < thr:
            flags.append(_flag("name_age_mismatch",
                               f"Name '{r['value']}' on page {r['seq']} ({r['doc_type']}) does not match '{ref_name}' on the {ref_label}.",
                               page_seq=r["seq"], found=r["value"], expected=ref_name, similarity=round(sim, 2)))
    adm = to_date(fields.get("admission_date", {}).get("value"))
    dob = to_date((policy or {}).get("date_of_birth"))
    expected_age = age_on(dob, adm) if dob and adm else (policy or {}).get("age")
    for r in fields.get("age", {}).get("sources", []):
        try:
            a = int(r["value"])
        except (TypeError, ValueError):
            continue
        if expected_age is not None and abs(a - int(expected_age)) > 1:
            flags.append(_flag("name_age_mismatch",
                               f"Age {a} on page {r['seq']} ({r['doc_type']}) does not match the member's age {expected_age} "
                               f"from the policy date of birth.",
                               page_seq=r["seq"], found=a, expected=expected_age))
    id_dob = fields.get("dob", {}).get("value")
    if dob and id_dob and to_date(id_dob) and to_date(id_dob) != dob:
        flags.append(_flag("name_age_mismatch", f"Date of birth {id_dob} on the ID card differs from the policy record ({dob}).",
                           found=id_dob, expected=str(dob)))
    return _dedupe(flags)


def check_duplicates(db: Session, claim: Claim, fields: dict, pages: list[Page]) -> list[dict]:
    flags = []
    # 1) same bill (number) already claimed under another claim. Only EARLIER submissions count:
    #    the original claim stays clean, the resubmission is the one flagged.
    others = db.scalars(
        select(Claim).where(Claim.id != claim.id, Claim.claim_id != claim.claim_id, Claim.fields.is_not(None),
                            Claim.created_at < claim.created_at)
    ).all()
    for b in fields.get("bills", []):
        bn = _norm_bill_no(b.get("bill_number"))
        for o in others:
            for ob in (o.fields or {}).get("bills", []):
                same_no = bn and bn == _norm_bill_no(ob.get("bill_number"))
                same_stay = (
                    b.get("total") and b.get("total") == ob.get("total")
                    and name_similarity(b.get("patient_name"), ob.get("patient_name")) >= 0.9
                    and b.get("admission_date") and b.get("admission_date") == ob.get("admission_date")
                )
                if same_no or same_stay:
                    why = f"bill number {b.get('bill_number')}" if same_no else "same patient, admission date and total"
                    flags.append(_flag("duplicate_bill",
                                       f"Bill on page {b['seq']} matches a bill already submitted in claim {o.claim_id} ({why}).",
                                       page_seq=b["seq"], other_claim=o.claim_id, other_claim_pk=o.id))
    # 2) two different bill numbers inside this claim with identical lines (re-numbered copy)
    bills = fields.get("bills", [])
    for i in range(len(bills)):
        for j in range(i + 1, len(bills)):
            a, b = bills[i], bills[j]
            if a.get("total") and a.get("total") == b.get("total") and a.get("items_sum") == b.get("items_sum"):
                flags.append(_flag("duplicate_bill",
                                   f"Bills on pages {a['seq']} and {b['seq']} have different numbers but identical amounts.",
                                   page_seq=b["seq"]))
    return _dedupe(flags, key=lambda f: (f["code"], f["evidence"].get("other_claim"), f["evidence"].get("page_seq")))


def _dedupe(flags: list[dict], key=lambda f: f["detail"]) -> list[dict]:
    seen, out = set(), []
    for f in flags:
        k = key(f)
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def detect(db: Session, claim: Claim, fields: dict, policy: dict | None, pages: list[Page]) -> list[dict]:
    return check_dates(fields) + check_totals(fields) + check_identity(fields, policy) + check_duplicates(db, claim, fields, pages)


def codes(flags: list[dict]) -> list[str]:
    out = []
    for f in flags:
        if f["code"] not in out:
            out.append(f["code"])
    return out

