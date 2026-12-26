"""A durable job queue on Postgres.

Why not Redis/Celery: one less system to deploy inside the insurer's network; jobs live in the same
transactional store as claims, so "claim created + job enqueued" is atomic. Postgres row locks
(FOR UPDATE SKIP LOCKED) let several workers pull jobs without double-processing.

Retry policy: exponential backoff (5s, 20s, 80s ...) up to max_attempts, then status=failed.
A job whose worker died (locked longer than job_lock_timeout_s) is picked up again.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import is_postgres
from app.models import Job


def enqueue(db: Session, kind: str, payload: dict, *, delay_s: float = 0, max_attempts: int | None = None) -> Job:
    job = Job(
        kind=kind,
        payload=payload,
        run_at=datetime.now(timezone.utc) + timedelta(seconds=delay_s),
        max_attempts=max_attempts or get_settings().job_max_attempts,
    )
    db.add(job)
    db.flush()
    return job


def take_next(db: Session, worker_id: str) -> Job | None:
    """Atomically claim the next runnable job (or an abandoned one)."""
    now = datetime.now(timezone.utc)
    stale = now - timedelta(seconds=get_settings().job_lock_timeout_s)
    q = (
        select(Job)
        .where(
            or_(
                (Job.status == "queued") & (Job.run_at <= now),
                (Job.status == "running") & (Job.locked_at < stale),
            )
        )
        .order_by(Job.run_at, Job.id)
        .limit(1)
    )
    if is_postgres():
        q = q.with_for_update(skip_locked=True)
    job = db.scalar(q)
    if job is None:
        db.rollback()
        return None
    job.status = "running"
    job.locked_at = now
    job.locked_by = worker_id
    job.attempts += 1
    db.commit()
    return job


def mark_done(db: Session, job_id: int) -> None:
    db.execute(update(Job).where(Job.id == job_id).values(status="done", locked_at=None, last_error=None))
    db.commit()


def mark_failed(db: Session, job_id: int, error: str) -> bool:
    """Record a failure. Returns True if the job will be retried."""
    job = db.get(Job, job_id)
    if job is None:
        return False
    job.last_error = error[:4000]
    job.locked_at = None
    if job.attempts >= job.max_attempts:
        job.status = "failed"
        retry = False
    else:
        job.status = "queued"
        job.run_at = datetime.now(timezone.utc) + timedelta(seconds=5 * (4 ** (job.attempts - 1)))
        retry = True
    db.commit()
    return retry


def pending_count(db: Session, kind: str) -> int:
    return len(
        db.scalars(select(Job.id).where(Job.kind == kind, Job.status.in_(["queued", "running"]))).all()
    )
