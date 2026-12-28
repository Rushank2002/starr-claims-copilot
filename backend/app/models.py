"""Data model. See ARCHITECTURE.md for the diagram.

Files and page images are stored in Postgres (bytea) so the deployment is stateless and all
claim data sits in one India-region database (data residency: one place to secure and back up).
"""
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    full_name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(32), default="officer")  # officer | supervisor
    password_hash: Mapped[str] = mapped_column(String(256))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Claim(Base):
    __tablename__ = "claims"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    claim_id: Mapped[str] = mapped_column(String(64), index=True)  # insurer's claim number (not unique: resubmissions)
    policy_number: Mapped[str] = mapped_column(String(64), index=True)
    claim_type: Mapped[str] = mapped_column(String(48), default="inpatient")
    network: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="upload")  # upload | eval | seed

    # pipeline state
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|processing|ready|failed
    stage: Mapped[str] = mapped_column(String(32), default="queued")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # outputs (all JSON keeps the shape flexible while the client's scope changes)
    fields: Mapped[dict | None] = mapped_column(JSONType, nullable=True)  # consolidated fields + source refs
    policy: Mapped[dict | None] = mapped_column(JSONType, nullable=True)  # snapshot from core GetPolicy
    adjudication: Mapped[dict | None] = mapped_column(JSONType, nullable=True)  # line items, steps, citations
    fraud_flags: Mapped[list | None] = mapped_column(JSONType, nullable=True)  # [{code, detail, evidence}]
    quality_notes: Mapped[list | None] = mapped_column(JSONType, nullable=True)

    auto_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    auto_payable: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)

    # human decision
    final_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    final_payable: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    final_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    final_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # core system sync
    core_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    core_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # metrics
    llm_tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    llm_tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0)
    timings: Mapped[dict | None] = mapped_column(JSONType, nullable=True)  # step -> ms

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    documents: Mapped[list["Document"]] = relationship(back_populates="claim", cascade="all, delete-orphan")
    pages: Mapped[list["Page"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan", order_by="Page.seq"
    )


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    claim_pk: Mapped[str] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(256))
    content_type: Mapped[str] = mapped_column(String(64))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    claim: Mapped[Claim] = relationship(back_populates="documents")


class Page(Base):
    __tablename__ = "pages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    claim_pk: Mapped[str] = mapped_column(ForeignKey("claims.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)  # 1-based page number within the claim
    page_no: Mapped[int] = mapped_column(Integer)  # page number within its document
    image: Mapped[bytes] = mapped_column(LargeBinary)  # normalised JPEG
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    phash: Mapped[str] = mapped_column(String(32), index=True)
    doc_type: Mapped[str | None] = mapped_column(String(24), nullable=True)  # bill|discharge|prescription|id|lab|other
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|done|failed
    extraction: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    ocr_words: Mapped[list | None] = mapped_column(JSONType, nullable=True)  # [[text,x0,y0,x1,y1],...] 0..1 coords
    duplicate_of: Mapped[str | None] = mapped_column(String(32), nullable=True)  # page id in same claim
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    claim: Mapped[Claim] = relationship(back_populates="pages")


class Job(Base):
    """Durable queue row. Workers take jobs with SELECT ... FOR UPDATE SKIP LOCKED."""

    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|done|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_jobs_pick", "status", "run_at"),)


class AuditEvent(Base):
    """Append-only log of every automated and human decision (G2)."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    claim_pk: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    actor: Mapped[str] = mapped_column(String(64))  # "system:<component>" or username
    actor_type: Mapped[str] = mapped_column(String(16))  # system | human
    action: Mapped[str] = mapped_column(String(48))
    details: Mapped[dict | None] = mapped_column(JSONType, nullable=True)


class CoreSubmission(Base):
    """Outbox for decisions pushed to the SOAP core. request_id makes the push idempotent."""

    __tablename__ = "core_submissions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    claim_pk: Mapped[str] = mapped_column(String(32), index=True)
    claim_id: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[str] = mapped_column(String(64), unique=True)
    decision: Mapped[str] = mapped_column(String(16))
    payable_amount: Mapped[float] = mapped_column(Numeric(14, 2))
    remarks: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|sent|failed|superseded
    reference_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    core_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PolicyCache(Base):
    """Member/policy records fetched from the core (slow, 2-6s) cached for a short time."""

    __tablename__ = "policy_cache"
    policy_number: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict] = mapped_column(JSONType)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RuleVersion(Base):
    """A version of the numbers the engine applies (room limits, sub-limits, co-pays, waiting periods).

    Chosen per claim by ADMISSION date: the active version with the latest start date on or before it.
    Built-in versions are seeded from app/rules/policies.py. The supervisor creates drafts, previews their
    effect on open claims and publishes them; a published version is never edited, only retired."""

    __tablename__ = "rule_versions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # 2026-v1, 2027-01, 2027-01-v2 ...
    label: Mapped[str] = mapped_column(String(200))
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)  # None = base version
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)  # draft | active | retired
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    rules: Mapped[dict] = mapped_column(JSONType)  # the numbers, see policies.builtin_book()
    based_on: Mapped[str | None] = mapped_column(String(32), nullable=True)
    changes: Mapped[list | None] = mapped_column(JSONType, nullable=True)  # human-readable diff vs based_on
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Hospital(Base):
    """Hospital registry: is a hospital in Starr's network? (M7: non-network claims carry a co-pay.)
    Filled by officers from the workbench; a claim's own network value (test hook / upload) wins over it."""

    __tablename__ = "hospitals"
    name_key: Mapped[str] = mapped_column(String(200), primary_key=True)  # normalised name
    name: Mapped[str] = mapped_column(String(200))
    network: Mapped[bool] = mapped_column(Boolean)
    updated_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class EvalRun(Base):
    __tablename__ = "eval_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    label: Mapped[str] = mapped_column(String(128))
    metrics: Mapped[dict] = mapped_column(JSONType)
    per_claim: Mapped[list] = mapped_column(JSONType)
