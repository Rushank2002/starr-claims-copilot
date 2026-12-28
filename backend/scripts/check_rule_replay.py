"""Read-only check: re-applying the current rules to stored claims must reproduce what is stored.

    python -m scripts.check_rule_replay

Rebuilds each processed claim's engine inputs from the database (the same code the supervisor's
preview and publish use) and compares decision, payable, every line and every waterfall step with the
stored adjudication. Writes nothing. Any difference means re-applying rules would move a claim that
no rule change touched.
"""
import sys

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Claim
from app.rules import reapply
from app.rules.policies import BUILTIN_BOOK


def main() -> int:
    db = SessionLocal()
    try:
        claims = db.scalars(select(Claim).where(Claim.status == "ready")).all()
        checked = bad = skipped = 0
        for c in claims:
            a = c.adjudication or {}
            if not a.get("plan"):
                skipped += 1
                continue
            new = reapply.recompute(db, c, BUILTIN_BOOK)
            if new is None:
                skipped += 1
                continue
            checked += 1
            diffs = []
            for k in ("decision", "payable", "billed", "ruleset", "claim_type", "eligible"):
                if new[k] != a.get(k):
                    diffs.append(f"{k}: {a.get(k)!r} -> {new[k]!r}")
            if [(s["step"], s["amount"]) for s in new["steps"]] != [(s["step"], s["amount"]) for s in a.get("steps", [])]:
                diffs.append("steps differ")
            if [(ln["payable"], ln["clause"], ln["reason"]) for ln in new["lines"]] != \
                    [(ln["payable"], ln["clause"], ln["reason"]) for ln in a.get("lines", [])]:
                diffs.append("lines differ")
            if sorted(new["blockers"]) != sorted(a.get("blockers") or []):
                diffs.append(f"blockers: {a.get('blockers')} -> {new['blockers']}")
            if diffs:
                bad += 1
                print(f"{c.claim_id} ({c.id}): " + "; ".join(diffs))
        print(f"checked {checked}, different {bad}, skipped {skipped} (not adjudicated)")
        return 1 if bad else 0
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
