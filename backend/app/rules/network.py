"""Network status of the treating hospital (M7, endorsement E2).

Order: the claim's own value (sent by the test hook, chosen at upload, or set by an officer), then the
hospital registry, else unknown. Unknown only matters for admissions under the 2027 rules, where the
claim is sent to query until an officer sets it.
"""
import re

from sqlalchemy.orm import Session

from app.models import Hospital


def name_key(name: str | None) -> str | None:
    if not name:
        return None
    k = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    return k[:200] or None


def resolve(db: Session, claim_network: bool | None, hospital_name: str | None) -> tuple[bool | None, str]:
    """-> (network, source) with source one of claim | registry | unknown."""
    if claim_network is not None:
        return claim_network, "claim"
    key = name_key(hospital_name)
    h = db.get(Hospital, key) if key else None
    if h is not None:
        return h.network, "registry"
    return None, "unknown"


def remember(db: Session, hospital_name: str, network: bool, actor: str) -> Hospital:
    key = name_key(hospital_name)
    h = db.get(Hospital, key)
    if h is None:
        h = Hospital(name_key=key, name=hospital_name.strip()[:200], network=network, updated_by=actor)
        db.add(h)
    else:
        h.network, h.updated_by = network, actor
    return h
