"""Rule versions in the database: seeding, loading the book the engine applies, validation, diffs.

The built-in versions (2026-v1, 2027-01) mirror app/rules/policies.py and are refreshed from it on every
start, so the contracted wording stays in code review. Versions the supervisor publishes from the
workbench sit on top of them, chosen by admission date like any other version.
"""
import copy
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RuleVersion
from app.rules.policies import BUILTIN_BOOK, PLANS

RULE_KEYS = ("daycare", "non_network_copay_pct", "copay_cap_pct", "initial_waiting_days", "specific_waiting_months",
             "plans")


def _rules_of(v: dict) -> dict:
    return copy.deepcopy({k: v[k] for k in RULE_KEYS})


def to_version(row: RuleVersion) -> dict:
    """The engine's view of a stored version (same shape as policies.builtin_book())."""
    return {
        "id": row.id,
        "label": row.label,
        "effective_from": row.effective_from,
        "builtin": row.builtin,
        **copy.deepcopy(row.rules),
        "changes": list(row.changes or []),
        "note": row.note,
        "published_by": row.published_by,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }


def seed(db: Session) -> None:
    """Create (or refresh from code) the built-in versions. Idempotent."""
    for vid, v in BUILTIN_BOOK.items():
        row = db.get(RuleVersion, vid)
        if row is None:
            db.add(RuleVersion(id=vid, label=v["label"], effective_from=v["effective_from"], status="active",
                               builtin=True, rules=_rules_of(v), changes=[], created_by="system:seed",
                               published_by=None))
        else:
            row.label, row.effective_from, row.rules = v["label"], v["effective_from"], _rules_of(v)
            row.status, row.builtin = "active", True
    db.commit()


def load(db: Session) -> dict[str, dict]:
    """The versions in force. Falls back to the built-in ones if the table was never seeded."""
    rows = db.scalars(select(RuleVersion).where(RuleVersion.status == "active")).all()
    book = {r.id: to_version(r) for r in rows}
    if not any(v["effective_from"] is None for v in book.values()):
        return dict(BUILTIN_BOOK)
    return book


def book_with(db: Session, add: RuleVersion | None = None, remove: str | None = None) -> dict[str, dict]:
    """The book as it would be after publishing `add` (and retiring a same-date version) or retiring `remove`."""
    book = load(db)
    if remove:
        book.pop(remove, None)
    if add is not None:
        for vid in [k for k, v in book.items() if not v["builtin"] and v["effective_from"] == add.effective_from]:
            book.pop(vid)  # superseded
        v = to_version(add)
        v["published_at"] = v["published_at"] or datetime.now(timezone.utc).isoformat()
        book[add.id] = v
    return book


def version_in_force(db: Session, on: date) -> RuleVersion:
    from app.rules.policies import ruleset_for

    return db.get(RuleVersion, ruleset_for(on, load(db)))


def new_id(db: Session, effective_from: date) -> str:
    prefix = effective_from.strftime("%Y-%m")
    taken = set(db.scalars(select(RuleVersion.id).where(RuleVersion.id.like(prefix + "%"))).all())
    n = 2
    while f"{prefix}-v{n}" in taken:
        n += 1
    return f"{prefix}-v{n}"


# ------------------------------------------------------------------------------------------- validation

class RuleError(ValueError):
    pass


def _num(v, name: str, lo: float, hi: float, integer: bool = False):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RuleError(f"{name} must be a number")
    if not lo <= v <= hi:
        raise RuleError(f"{name} must be between {lo:g} and {hi:g}")
    if integer:
        if int(v) != v:
            raise RuleError(f"{name} must be a whole number")
        return int(v)
    return int(v) if float(v).is_integer() else float(v)


MAX_RS = 10_000_000


def normalise(incoming: dict, base: dict) -> dict:
    """Merge the editable numbers from `incoming` into a copy of `base` (a rules dict), validating each.
    The structure (plans, room-limit basis) comes from base and cannot be changed from the workbench."""
    out = copy.deepcopy(base)
    if not isinstance(incoming, dict):
        raise RuleError("rules must be an object")
    if "daycare" in incoming:
        if not isinstance(incoming["daycare"], bool):
            raise RuleError("daycare must be true or false")
        out["daycare"] = incoming["daycare"]
    if "non_network_copay_pct" in incoming:
        out["non_network_copay_pct"] = _num(incoming["non_network_copay_pct"], "Non-network co-pay", 0, 100)
    if "copay_cap_pct" in incoming:
        cap = incoming["copay_cap_pct"]
        out["copay_cap_pct"] = None if cap is None else _num(cap, "Co-pay cap", 0, 100)
    if "initial_waiting_days" in incoming:
        out["initial_waiting_days"] = _num(incoming["initial_waiting_days"], "Initial waiting period", 0, 3650, True)
    if "specific_waiting_months" in incoming:
        out["specific_waiting_months"] = _num(incoming["specific_waiting_months"], "Specific-condition waiting period",
                                              0, 240, True)
    for code, p_in in (incoming.get("plans") or {}).items():
        if code not in out["plans"]:
            raise RuleError(f"Unknown plan {code}")
        if not isinstance(p_in, dict):
            raise RuleError(f"plans.{code} must be an object")
        p = out["plans"][code]
        name = PLANS[code]["name"]
        rl_in = p_in.get("room_limit") or {}
        pct = p["room_limit"]["basis"] == "pct_of_si"
        for k in ("normal", "icu"):
            if k in rl_in:
                label = f"{name} {'ICU' if k == 'icu' else 'room'} limit"
                p["room_limit"][k] = _num(rl_in[k], label, 0.01, 100) if pct else _num(rl_in[k], label, 1, MAX_RS)
        if "cataract_sublimit" in p_in:
            p["cataract_sublimit"] = _num(p_in["cataract_sublimit"], f"{name} cataract sub-limit", 0, MAX_RS)
        if "copay" in p_in:
            c_in = p_in["copay"] or {}
            pct_v = _num(c_in.get("pct", 0), f"{name} age co-pay", 0, 100)
            age = _num(c_in.get("min_age", 0), f"{name} co-pay age", 0, 120, True)
            p["copay"] = {"pct": pct_v, "min_age": age} if pct_v else None
    return out


# ------------------------------------------------------------------------------------------- diffs

def _rs(x) -> str:
    return f"Rs {x:,.0f}" if float(x).is_integer() else f"Rs {x:,.2f}"


def _pct(x) -> str:
    return f"{x:g}%"


def diff(old: dict, new: dict) -> list[str]:
    """What changed, in words an officer understands ('Senior Care age co-pay 20% -> 25%')."""
    out = []
    for code, np in new["plans"].items():
        op = old["plans"].get(code) or np
        name = PLANS[code]["name"]
        pct = np["room_limit"]["basis"] == "pct_of_si"
        for k, label in (("normal", "room-rent limit"), ("icu", "ICU limit")):
            a, b = op["room_limit"][k], np["room_limit"][k]
            if a != b:
                out.append(f"{name} {label} {_pct(a)} -> {_pct(b)} of sum insured per day" if pct
                           else f"{name} {label} {_rs(a)} -> {_rs(b)} per day")
        if op["cataract_sublimit"] != np["cataract_sublimit"]:
            out.append(f"{name} cataract sub-limit {_rs(op['cataract_sublimit'])} -> {_rs(np['cataract_sublimit'])} per eye")
        oc, nc = op.get("copay") or {"pct": 0, "min_age": 0}, np.get("copay") or {"pct": 0, "min_age": 0}
        if oc["pct"] != nc["pct"]:
            out.append(f"{name} age co-pay {_pct(oc['pct'])} -> {_pct(nc['pct'])}")
        if nc["pct"] and oc["min_age"] != nc["min_age"]:
            out.append(f"{name} co-pay age {oc['min_age'] or 'any'} -> {nc['min_age'] or 'any'}")
    if old["non_network_copay_pct"] != new["non_network_copay_pct"]:
        out.append(f"Non-network co-pay {_pct(old['non_network_copay_pct'])} -> {_pct(new['non_network_copay_pct'])}")
    if old["copay_cap_pct"] != new["copay_cap_pct"]:
        f = lambda v: "no cap" if v is None else _pct(v)  # noqa: E731
        out.append(f"Total co-pay cap {f(old['copay_cap_pct'])} -> {f(new['copay_cap_pct'])}")
    if old["daycare"] != new["daycare"]:
        out.append("Day-care rules " + ("switched on" if new["daycare"] else "switched off"))
    if old["initial_waiting_days"] != new["initial_waiting_days"]:
        out.append(f"Initial waiting period {old['initial_waiting_days']} -> {new['initial_waiting_days']} days")
    if old["specific_waiting_months"] != new["specific_waiting_months"]:
        out.append(f"Specific-condition waiting period {old['specific_waiting_months']} -> "
                   f"{new['specific_waiting_months']} months")
    return out
