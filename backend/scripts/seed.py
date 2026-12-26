"""Load the claims pack into the database and queue it, as if the claims had just arrived.

    python -m scripts.seed                 # all 60 claims
    python -m scripts.seed --only CLM001 CLM016
    python -m scripts.seed --skip-existing # do not re-add claims already loaded

Seeding the 60 claims also builds the duplicate-bill registry that hidden claims are checked against.
"""
import argparse
import json
from pathlib import Path

from sqlalchemy import select

from app.db import init_db, session_scope
from app.models import Claim
from app.pipeline.intake import create_claim

DATA = Path(__file__).resolve().parents[1] / "data"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(DATA))
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--source", default="seed")
    args = ap.parse_args()
    data = Path(args.data)
    index = json.loads((data / "claims_index.json").read_text())
    init_db()
    n = 0
    for row in index:
        if args.only and row["claim_id"] not in args.only:
            continue
        with session_scope() as db:
            if args.skip_existing and db.scalar(select(Claim.id).where(Claim.claim_id == row["claim_id"])):
                continue
            files = [(f, (data / "claims" / row["claim_id"] / f).read_bytes()) for f in row["files"]]
            create_claim(db, claim_id=row["claim_id"], policy_number=row["policy_number"], files=files,
                         source=args.source, actor="system:seed")
            n += 1
    print(f"queued {n} claims")


if __name__ == "__main__":
    main()
