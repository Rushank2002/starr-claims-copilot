"""Reproducible evals on the 20-claim gold set (G1).

    python -m evals.run_evals                       # ingest gold claims, run the full pipeline, score
    python -m evals.run_evals --rescore             # score the latest processed run of each gold claim (no LLM cost)
    python -m evals.run_evals --readjudicate        # re-run rules on cached extractions (after a rule change), then score
    python -m evals.run_evals --http https://api... --files-base https://host/claims   # black-box via the eval hook
    python -m evals.run_evals --set m7              # the change-request cases (evals/m7, built by evals.m7.make_cases)
    RULESET_OVERRIDE=2026-v1 FUTURE_DATE_GRACE_DAYS=0 python -m evals.run_evals --set m7 --label before
                                                    # the same cases under the pre-M7 behaviour (v1.1.0)

Writes evals/results/<timestamp>.json and .md, and stores the run in the eval_runs table (shown in the UI).
"""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.db import init_db, session_scope
from app.models import Claim, EvalRun
from evals.scoring import score

HERE = Path(__file__).resolve().parent
SETS = {  # name -> (gold file, claims index, folder holding <claim_id>/<file>)
    "gold20": (HERE / "gold_set_20.json", HERE.parent / "data" / "claims_index.json", HERE.parent / "data" / "claims"),
    "m7": (HERE / "m7" / "gold_m7.json", HERE / "m7" / "claims_index.json", HERE / "m7" / "claims"),
}
GOLD, INDEX, CLAIMS = SETS["gold20"]


def load_gold() -> list[dict]:
    return json.loads(GOLD.read_text())


def pred_of(c: Claim) -> dict:
    from app.routers.eval_hook import result_of

    r = result_of(c) or {}
    return {**r, "cost_inr": c.cost_inr, "timings": c.timings}


def wait_for(pks: list[str], timeout_s: int) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        with session_scope() as db:
            st = [db.get(Claim, pk).status for pk in pks]
        done = sum(s in ("ready", "failed") for s in st)
        print(f"\r  {done}/{len(pks)} done", end="", flush=True)
        if done == len(pks):
            print()
            return
        time.sleep(3)
    print("\n  timeout waiting for claims")


def run_local(gold: list[dict], concurrency: int, timeout_s: int) -> dict[str, dict]:
    from app import worker
    from app.pipeline.intake import create_claim

    index = {r["claim_id"]: r for r in json.loads(INDEX.read_text())}
    pks = {}
    for g in gold:
        row = index[g["claim_id"]]
        files = [(f, (CLAIMS / row["claim_id"] / f).read_bytes()) for f in row["files"]]
        with session_scope() as db:
            c = create_claim(db, claim_id=row["claim_id"], policy_number=row["policy_number"], files=files,
                             source="eval-run", actor="system:evals", network=row.get("network"))
            pks[g["claim_id"]] = c.id
    worker.start_background(concurrency)
    wait_for(list(pks.values()), timeout_s)
    worker.stop_background()
    with session_scope() as db:
        return {cid: pred_of(db.get(Claim, pk)) for cid, pk in pks.items()}


def latest_claims(gold: list[dict]) -> dict[str, str]:
    out = {}
    with session_scope() as db:
        for g in gold:
            c = db.scalar(select(Claim).where(Claim.claim_id == g["claim_id"], Claim.status == "ready")
                          .order_by(Claim.created_at.desc()).limit(1))
            if c:
                out[g["claim_id"]] = c.id
    return out


def run_readjudicate(gold: list[dict], timeout_s: int) -> dict[str, dict]:
    from app import jobqueue, worker

    pks = latest_claims(gold)
    with session_scope() as db:
        for pk in pks.values():
            c = db.get(Claim, pk)
            c.status, c.stage, c.progress = "queued", "queued", 0
            jobqueue.enqueue(db, "process_claim", {"claim_pk": pk})
    worker.start_background(3)
    wait_for(list(pks.values()), timeout_s)
    worker.stop_background()
    with session_scope() as db:
        return {cid: pred_of(db.get(Claim, pk)) for cid, pk in pks.items()}


def run_rescore(gold: list[dict]) -> dict[str, dict]:
    pks = latest_claims(gold)
    with session_scope() as db:
        return {cid: pred_of(db.get(Claim, pk)) for cid, pk in pks.items()}


def run_http(gold: list[dict], base: str, files_base: str, timeout_s: int) -> dict[str, dict]:
    import httpx

    index = {r["claim_id"]: r for r in json.loads(INDEX.read_text())}
    urls = {}
    for g in gold:
        row = index[g["claim_id"]]
        r = httpx.post(f"{base.rstrip('/')}/api/eval/claims", timeout=60, json={
            "claim_id": row["claim_id"], "policy_number": row["policy_number"], "network": row.get("network", True),
            "files": [f"{files_base.rstrip('/')}/{row['claim_id']}/{f}" for f in row["files"]]})
        r.raise_for_status()
        urls[g["claim_id"]] = (r.json()["status_url"], time.time())
    preds = {}
    t0 = time.time()
    while urls and time.time() - t0 < timeout_s:
        for cid, (u, started) in list(urls.items()):
            body = httpx.get(u, timeout=30).json()
            if body["status"] in ("ready", "failed"):
                preds[cid] = {**(body.get("result") or {}), "timings": {"end_to_end_ms": (time.time() - started) * 1000}}
                urls.pop(cid)
        time.sleep(3)
    return preds


def to_markdown(label: str, m: dict, rows: list[dict]) -> str:
    lines = [f"# Eval run: {label}", "", f"Claims: {m['n_claims']}", "",
             "| Metric | Value |", "|---|---|",
             f"| Decision accuracy | {m['decision_accuracy']} |",
             f"| Payable exact (within Rs 1) | {m['payable_exact_rate']} |",
             f"| Payable within 1% | {m['payable_within_1pct_rate']} |",
             f"| Payable MAE (Rs) | {m['payable_mae_inr']} |",
             f"| Field F1 (micro) | {m['field_f1_micro']['f1']} |",
             f"| Fraud flag precision / recall | {m['fraud_flags']['precision']} / {m['fraud_flags']['recall']} |",
             f"| Cost per claim (Rs, avg) | {m['cost_inr_per_claim']['avg']} |"]
    if m.get("claim_type_accuracy") is not None:
        lines.append(f"| Claim type accuracy | {m['claim_type_accuracy']} |")
    lines += ["",
             "## Field F1", "", "| Field | P | R | F1 |", "|---|---|---|---|"]
    for f, v in m["field_f1"].items():
        lines.append(f"| {f} | {v['precision']} | {v['recall']} | {v['f1']} |")
    lines += ["", "## Latency per step (ms)", "", "| Step | p50 | p90 |", "|---|---|---|"]
    for k, v in m["latency_ms_per_step"].items():
        lines.append(f"| {k} | {v['p50']} | {v['p90']} |")
    typed = any("gold_claim_type" in r for r in rows)
    head = "| Claim | Gold | Got | Gold Rs | Got Rs | Flags expected | Flags got |" + (" Type gold | Type got |" if typed else "")
    lines += ["", "## Per claim", "", head, "|---" * (9 if typed else 7) + "|"]
    for r in rows:
        line = (f"| {r['claim_id']} | {r['gold_decision']} | {r.get('decision')} | {r['gold_payable']} | "
                f"{r.get('payable')} | {', '.join(r.get('flags_expected', []))} | {', '.join(r.get('flags_got', []))} |")
        if typed:
            line += f" {r.get('gold_claim_type', '')} | {r.get('claim_type', '')} |"
        lines.append(line)
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--rescore", action="store_true")
    g.add_argument("--readjudicate", action="store_true")
    g.add_argument("--http")
    ap.add_argument("--files-base")
    ap.add_argument("--set", choices=sorted(SETS), default="gold20", help="which gold set to run")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--label", default="")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=1800)
    args = ap.parse_args()

    global GOLD, INDEX, CLAIMS
    GOLD, INDEX, CLAIMS = SETS[args.set]
    gold = load_gold()
    if args.only:
        gold = [x for x in gold if x["claim_id"] in args.only]
    init_db()
    if args.http:
        mode, preds = "http", run_http(gold, args.http, args.files_base, args.timeout)
    elif args.rescore:
        mode, preds = "rescore", run_rescore(gold)
    elif args.readjudicate:
        mode, preds = "readjudicate", run_readjudicate(gold, args.timeout)
    else:
        mode, preds = "full", run_local(gold, args.concurrency, args.timeout)
    metrics, rows = score(gold, preds)
    label = f"[{args.set}] " + (args.label or f"{mode} {datetime.now(timezone.utc):%Y-%m-%d %H:%M}Z")
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (out / f"{stamp}.json").write_text(json.dumps({"label": label, "metrics": metrics, "per_claim": rows}, indent=2, default=str))
    (out / f"{stamp}.md").write_text(to_markdown(label, metrics, rows))
    (out / ("latest.md" if args.set == "gold20" else f"latest_{args.set}.md")).write_text(to_markdown(label, metrics, rows))
    with session_scope() as db:
        db.add(EvalRun(label=label, metrics=metrics, per_claim=json.loads(json.dumps(rows, default=str))))
    print(json.dumps({k: metrics[k] for k in ("decision_accuracy", "payable_exact_rate", "payable_mae_inr",
                                               "field_f1_micro", "fraud_flags", "cost_inr_per_claim",
                                               "claim_type_accuracy")}, indent=2))
    print(f"wrote {out / (stamp + '.md')}")


if __name__ == "__main__":
    main()
