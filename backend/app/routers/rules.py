"""Rule versions from the workbench: anyone signed in can read them; only the supervisor changes them.

Flow: create a draft (a copy of the version in force on its start date) -> edit the numbers -> preview
its effect on open claims -> publish. Publishing re-applies the rules to every open claim whose rule
version changes (decided claims never change) and is recorded in the audit trail. A published version
is never edited: to undo it, retire it, and its claims go back to the version before it.
"""
import copy
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.auth import current_user, require_supervisor
from app.db import get_db
from app.models import RuleVersion, User
from app.rules import reapply, rulebook
from app.rules.policies import PLANS

router = APIRouter(prefix="/api/rules", tags=["rules"])

MIN_DATE, MAX_DATE = date(2000, 1, 1), date(2100, 12, 31)


def out(r: RuleVersion) -> dict:
    return {
        "id": r.id, "label": r.label, "status": r.status, "builtin": r.builtin,
        "effective_from": r.effective_from.isoformat() if r.effective_from else None,
        "rules": r.rules, "based_on": r.based_on, "changes": r.changes or [], "note": r.note,
        "created_by": r.created_by, "created_at": r.created_at,
        "published_by": r.published_by, "published_at": r.published_at,
        "retired_by": r.retired_by, "retired_at": r.retired_at,
    }


@router.get("")
def list_versions(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(select(RuleVersion)).all()
    order = {"draft": 0, "active": 1, "retired": 2}
    rows = sorted(rows, key=lambda r: (order.get(r.status, 3), -(r.effective_from or date.min).toordinal(),
                                       -(r.created_at.timestamp() if r.created_at else 0)))
    return {
        "can_edit": user.role == "supervisor",
        "plans": {code: {"name": p["name"], "room_basis": p["room_limit"]["basis"]} for code, p in PLANS.items()},
        "versions": [out(r) for r in rows],
    }


class DraftIn(BaseModel):
    effective_from: date
    note: str | None = Field(default=None, max_length=500)


class DraftEdit(BaseModel):
    effective_from: date | None = None
    note: str | None = Field(default=None, max_length=500)
    label: str | None = Field(default=None, max_length=200)
    rules: dict | None = None


def _check_date(d: date) -> None:
    if not MIN_DATE <= d <= MAX_DATE:
        raise HTTPException(422, "Start date out of range")


def _get(db: Session, vid: str) -> RuleVersion:
    r = db.get(RuleVersion, vid)
    if not r:
        raise HTTPException(404, "No such rule version")
    return r


def _draft(db: Session, vid: str) -> RuleVersion:
    r = _get(db, vid)
    if r.status != "draft":
        raise HTTPException(409, "Only a draft can be changed; a published version can only be retired")
    return r


def _base(db: Session, r: RuleVersion) -> RuleVersion | None:
    return db.get(RuleVersion, r.based_on) if r.based_on else None


@router.post("/drafts", status_code=201)
def create_draft(body: DraftIn, db: Session = Depends(get_db), user: User = Depends(require_supervisor)):
    _check_date(body.effective_from)
    base = rulebook.version_in_force(db, body.effective_from)
    if base is None:
        raise HTTPException(503, "Rule versions are not set up yet")
    vid = rulebook.new_id(db, body.effective_from)
    r = RuleVersion(id=vid, label=f"Rules for admissions from {body.effective_from:%d %b %Y}",
                    effective_from=body.effective_from, status="draft", builtin=False, rules=copy.deepcopy(base.rules),
                    based_on=base.id, changes=[], note=body.note, created_by=user.username)
    db.add(r)
    audit.log(db, "rules_draft_created", actor=user.username, human=True, version=vid, based_on=base.id,
              effective_from=body.effective_from.isoformat())
    db.commit()
    return out(r)


@router.put("/{vid}")
def edit_draft(vid: str, body: DraftEdit, db: Session = Depends(get_db), user: User = Depends(require_supervisor)):
    r = _draft(db, vid)
    if body.effective_from and body.effective_from != r.effective_from:
        _check_date(body.effective_from)
        r.effective_from = body.effective_from
        r.label = f"Rules for admissions from {body.effective_from:%d %b %Y}"
        base_now = rulebook.version_in_force(db, body.effective_from)
        r.based_on = base_now.id if base_now else r.based_on  # compare with what is in force on the new date
    base = _base(db, r)
    if body.rules is not None:
        try:
            r.rules = rulebook.normalise(body.rules, r.rules)
        except rulebook.RuleError as e:
            raise HTTPException(422, str(e)) from e
    if body.note is not None:
        r.note = body.note.strip() or None
    if body.label is not None and body.label.strip():
        r.label = body.label.strip()
    r.changes = rulebook.diff(base.rules, r.rules) if base else []
    db.commit()
    return out(r)


@router.delete("/{vid}")
def delete_draft(vid: str, db: Session = Depends(get_db), user: User = Depends(require_supervisor)):
    r = _draft(db, vid)
    db.delete(r)
    audit.log(db, "rules_draft_deleted", actor=user.username, human=True, version=vid)
    db.commit()
    return {"deleted": vid}


@router.get("/{vid}/preview")
def preview(vid: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """What publishing this draft (or retiring this version) would do to the open claims. Changes nothing."""
    r = _get(db, vid)
    if r.status == "draft":
        book = rulebook.book_with(db, add=r)
    elif r.status == "active" and not r.builtin:
        book = rulebook.book_with(db, remove=r.id)
    else:
        raise HTTPException(409, "Nothing to preview for this version")
    return reapply.public(reapply.impact(db, book))


@router.post("/{vid}/publish")
def publish(vid: str, db: Session = Depends(get_db), user: User = Depends(require_supervisor)):
    r = _draft(db, vid)
    if not r.changes:
        raise HTTPException(409, "This draft changes no numbers; edit it before publishing")
    now = datetime.now(timezone.utc)
    r.published_by, r.published_at = user.username, now  # before the book is built: claims cite who published it
    book = rulebook.book_with(db, add=r)
    imp = reapply.impact(db, book)
    superseded = db.scalars(select(RuleVersion).where(RuleVersion.status == "active", RuleVersion.builtin.is_(False),
                                                      RuleVersion.effective_from == r.effective_from)).all()
    for s in superseded:
        s.status, s.retired_by, s.retired_at = "retired", user.username, now
    r.status = "active"
    n = reapply.apply(db, imp, user.username, "rules_published", r.id)
    audit.log(db, "rules_published", actor=user.username, human=True, version=r.id,
              effective_from=r.effective_from.isoformat(), changes=r.changes, note=r.note,
              superseded=[s.id for s in superseded], claims_reapplied=n, claims_moved=imp["moved"])
    db.commit()
    return {"version": out(r), "impact": reapply.public(imp)}


@router.post("/{vid}/retire")
def retire(vid: str, db: Session = Depends(get_db), user: User = Depends(require_supervisor)):
    r = _get(db, vid)
    if r.builtin:
        raise HTTPException(409, "The contracted rule versions cannot be retired")
    if r.status != "active":
        raise HTTPException(409, "Only an active version can be retired")
    book = rulebook.book_with(db, remove=r.id)
    imp = reapply.impact(db, book)
    r.status, r.retired_by, r.retired_at = "retired", user.username, datetime.now(timezone.utc)
    n = reapply.apply(db, imp, user.username, "rules_retired", r.id)
    audit.log(db, "rules_retired", actor=user.username, human=True, version=r.id, claims_reapplied=n,
              claims_moved=imp["moved"])
    db.commit()
    return {"version": out(r), "impact": reapply.public(imp)}
