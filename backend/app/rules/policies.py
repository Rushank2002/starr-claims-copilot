"""Policy wording as data.

The numbers below are transcribed from the three policy wordings (app/rules/policy_texts/*.txt);
the clause catalog is parsed from the same text so every citation quotes the real clause. When the
insurer changes a rule (see CHANGELOG.md), it changes HERE and in the wording file, not in the engine.
"""
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

TEXT_DIR = Path(__file__).parent / "policy_texts"

COMMON = {
    "initial_waiting_days": 30,  # clause 3.1 (not for accidents)
    "specific_waiting_months": 24,  # clause 3.2
    "specific_conditions": ["cataract", "inguinal hernia", "knee replacement", "hysterectomy", "kidney stones"],
    # clause 4.2: these follow the room-rent proportion; pharmacy/implants/consumables/diagnostics do not
    "proportional_categories": ["room_rent", "nursing", "doctor_visit", "surgeon", "anaesthetist", "ot"],
    # clause 5.1 list, verbatim
    "non_payables": [
        "admission kit", "toiletries", "attendant charges", "documentation charges", "gloves",
        "diet charges for attendant", "telephone charges", "cosmetic charges",
    ],
}

PLANS: dict[str, dict] = {
    "SMART": {
        "name": "Starr Smart Health",
        "wording": "smart",
        "room_limit": {"basis": "pct_of_si", "normal": 1.0, "icu": 2.0},  # 4.1
        "cataract_sublimit": 40000,  # 4.3
        "copay": {"pct": 10, "min_age": 61},  # 6.1
    },
    "FAMILY": {
        "name": "Starr Family Floater",
        "wording": "family",
        "room_limit": {"basis": "fixed", "normal": 6000, "icu": 12000},
        "cataract_sublimit": 35000,
        "copay": None,
    },
    "SENIOR": {
        "name": "Starr Senior Care",
        "wording": "senior",
        "room_limit": {"basis": "fixed", "normal": 5000, "icu": 10000},
        "cataract_sublimit": 30000,
        "copay": {"pct": 20, "min_age": 0},
    },
}

# ---------------------------------------------------------------------------------------------
# Rule versions (M7 change request, approved by Starr Health for the 2027 policy year).
# The version is chosen by the claim's ADMISSION date, never by the day it is processed, so a
# claim already in the queue (or re-run later) keeps the rules it was admitted under.
RULESET_LEGACY = "2026-v1"
RULESET_2027 = "2027-01"
RULESETS: dict[str, dict] = {
    RULESET_LEGACY: {
        "label": "Rules for admissions before 1 Jan 2027",
        "effective_from": None,
        "daycare": False,  # no day-care claim type: every claim is inpatient
        "non_network_copay_pct": 0,
        "copay_cap_pct": None,
    },
    RULESET_2027: {
        "label": "Rules for admissions from 1 Jan 2027 (change request M7)",
        "effective_from": date(2027, 1, 1),
        "daycare": True,  # room-rent limit (4.1) and its proportion (4.2) do not apply to day-care claims
        "non_network_copay_pct": 15,  # on top of any age co-pay (6.1)
        "copay_cap_pct": 30,  # total co-pay never above this
    },
}

# Endorsements: the client's approved wording for the change request, cited like policy clauses.
ENDORSEMENTS = {
    "E1": ("Day-care procedures (admissions from 1 Jan 2027). A treatment finished in under 24 hours, such as "
           "cataract surgery, dialysis, chemotherapy, lithotripsy, tonsillectomy or an endoscopic procedure, is "
           "payable without the 24-hour hospitalisation rule. A claim is day-care when the discharge summary says "
           "'day care' or the admission and discharge are on the same date. Room-rent capping and its "
           "proportionate deduction do not apply; non-payables, waiting periods, the cataract sub-limit and "
           "co-pay still apply."),
    "E2": ("Non-network co-pay (admissions from 1 Jan 2027). A claim from a hospital outside Starr's network "
           "carries a 15% co-pay, applied after all other deductions and on top of any age co-pay, with total "
           "co-pay never above 30%."),
}


# ---------------------------------------------------------------------------------------------
# Rule book: every number the engine applies, one full snapshot per version. The two versions above
# are built in (the contracted wording and the M7 endorsements). The claims supervisor can publish
# further versions from the workbench (app/rules/rulebook.py stores them in the database); the
# engine takes the book as input, so it never reads constants for these numbers directly.

def _plan_numbers(p: dict) -> dict:
    return {
        "room_limit": dict(p["room_limit"]),
        "cataract_sublimit": p["cataract_sublimit"],
        "copay": dict(p["copay"]) if p["copay"] else None,
    }


def builtin_book() -> dict[str, dict]:
    return {
        vid: {
            "id": vid,
            "label": rs["label"],
            "effective_from": rs["effective_from"],
            "builtin": True,
            "daycare": rs["daycare"],
            "non_network_copay_pct": rs["non_network_copay_pct"],
            "copay_cap_pct": rs["copay_cap_pct"],
            "initial_waiting_days": COMMON["initial_waiting_days"],
            "specific_waiting_months": COMMON["specific_waiting_months"],
            "plans": {code: _plan_numbers(p) for code, p in PLANS.items()},
            "changes": [],
            "note": None,
        }
        for vid, rs in RULESETS.items()
    }


BUILTIN_BOOK = builtin_book()


def ruleset_for(admission: date | None, book: dict[str, dict] | None = None) -> str:
    """Pick the rule version by admission date: the version with the latest start date on or before the
    admission. Unknown admission -> the base version (the claim is already blocked for the missing date,
    and the officer sees which version was applied)."""
    book = book or BUILTIN_BOOK
    base = next((vid for vid, v in book.items() if v["effective_from"] is None), RULESET_LEGACY)
    best, best_key = base, None
    if admission:
        for vid, v in book.items():
            ef = v["effective_from"]
            if ef is None or ef > admission:
                continue
            key = (ef, v.get("published_at") or "")  # same start date: the later publication wins
            if best_key is None or key > best_key:
                best, best_key = vid, key
    return best


PLAN_ALIASES = {
    "STARR SMART HEALTH": "SMART",
    "SMART HEALTH": "SMART",
    "STARR FAMILY FLOATER": "FAMILY",
    "FAMILY FLOATER": "FAMILY",
    "STARR SENIOR CARE": "SENIOR",
    "SENIOR CARE": "SENIOR",
}


def plan_code(plan: str | None) -> str | None:
    if not plan:
        return None
    p = plan.strip().upper()
    if p in PLANS:
        return p
    for alias, code in PLAN_ALIASES.items():
        if alias in p:
            return code
    for code in PLANS:
        if code in p:
            return code
    return None


@lru_cache
def clauses(wording: str) -> dict[str, str]:
    """Parse '4.1 Room rent limit. ...' style clauses into {'4.1': 'Room rent limit. ...'}."""
    text = (TEXT_DIR / f"{wording}.txt").read_text(encoding="utf-8")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n(?!\s*\d+\.\d+\s|\s*\d+\.\s[A-Z])", " ", text)  # join wrapped lines
    out: dict[str, str] = {}
    for m in re.finditer(r"(?:(?<=^)|(?<=\s))(\d+\.\d+)\s+(.+?)(?=\s\d+\.\d+\s+[A-Z]|\n\s*\d+\.\s[A-Z]|\Z)", text, re.S):
        out.setdefault(m.group(1), " ".join(m.group(2).split()))
    return out


def version_text(v: dict) -> str:
    """A published rule version cited like a clause: what changed, from when, and who approved it."""
    start = v["effective_from"].isoformat() if v.get("effective_from") else "the start of cover"
    who = f" Published by {v['published_by']}" + (f" on {v['published_at'][:10]}" if v.get("published_at") else "") + "." \
        if v.get("published_by") else ""
    changes = "; ".join(v.get("changes") or []) or "no change to the numbers"
    note = f" Reason: {v['note']}" if v.get("note") else ""
    return f"Rule version {v['id']} for admissions from {start}: {changes}.{who}{note}"


def clause_text(plan: str, clause: str, book: dict[str, dict] | None = None) -> str | None:
    if clause in ENDORSEMENTS:
        return ENDORSEMENTS[clause]
    if book and clause in book:
        return version_text(book[clause])
    p = PLANS.get(plan)
    return clauses(p["wording"]).get(clause) if p else None


def all_wordings() -> dict[str, dict[str, str]]:
    return {code: clauses(p["wording"]) for code, p in PLANS.items()}
