"""Re-run pages that kept a degraded OCR reading because no LLM was available (quota/outage).

    python -m scripts.retry_degraded            # all claims
    python -m scripts.retry_degraded --dry-run

Only the degraded pages are re-read; every other page keeps its extraction (no extra LLM cost).
"""
import argparse

from sqlalchemy import select

from app import audit, jobqueue
from app.db import init_db, session_scope
from app.models import Claim, Page


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    init_db()
    with session_scope() as db:
        pages = [p for p in db.scalars(select(Page).where(Page.status == "done", Page.duplicate_of.is_(None))).all()
                 if (p.extraction or {}).get("degraded")]
        claims = sorted({p.claim_pk for p in pages})
        print(f"{len(pages)} degraded page(s) in {len(claims)} claim(s)")
        if args.dry_run:
            return
        for p in pages:
            p.status = "pending"
        for pk in claims:
            c = db.get(Claim, pk)
            c.status, c.stage, c.progress = "queued", "queued", 0
            jobqueue.enqueue(db, "process_claim", {"claim_pk": pk})
            audit.log(db, "reprocess", claim_pk=pk, actor="system:ops", reason="degraded pages re-read with LLM")


if __name__ == "__main__":
    main()
