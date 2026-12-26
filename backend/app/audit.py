from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditEvent


def log(
    db: Session,
    action: str,
    *,
    claim_pk: str | None = None,
    actor: str = "system",
    human: bool = False,
    **details: Any,
) -> None:
    """Append an audit event. Caller commits (so the event lands atomically with the change it describes)."""
    db.add(
        AuditEvent(
            claim_pk=claim_pk,
            actor=actor if (human or actor.startswith("system")) else f"system:{actor}",
            actor_type="human" if human else "system",
            action=action,
            details=details or None,
        )
    )
