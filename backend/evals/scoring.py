"""Scoring for the gold set (G1). Pure functions: prediction dicts in, metrics out."""
import re
import statistics
from collections import Counter

FIELDS = ["patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed"]

FLAG_PATTERNS = {
    "total_mismatch": r"total does not match|totals? .*mismatch|line items",
    "impossible_dates": r"date.*before|impossible|invalid date|future",
    "duplicate_bill": r"duplicate",
    "name_age_mismatch": r"name|age .*mismatch|does not match the member",
}


def norm(field: str, v):
    if v is None or v == "":
        return None
    if field == "total_billed":
        try:
            return round(float(v))
        except (TypeError, ValueError):
            return None
    s = str(v).strip().lower()
    s = re.sub(r"\s*\([a-z]\d{2}(\.\d+)?\)\s*$", "", s)  # drop ICD code
    return re.sub(r"[^a-z0-9\-]+", " ", s).strip()


def field_match(field: str, pred, gold) -> bool:
    p, g = norm(field, pred), norm(field, gold)
    if p is None or g is None:
        return p == g
    if field == "total_billed":
        return abs(p - g) <= 1
    return p == g


def expected_flags(gold_row: dict) -> set[str]:
    if "fraud_flags" in gold_row:  # explicit (own cases); the given gold set encodes flags in the reason text
        return set(gold_row["fraud_flags"])
    reason = (gold_row.get("reason") or "").lower()
    if "7.4" not in reason and "7.4" not in (gold_row.get("policy_clauses") or []):
        return set()
    return {code for code, rx in FLAG_PATTERNS.items() if re.search(rx, reason)}


def score(gold: list[dict], preds: dict[str, dict]) -> dict:
    """preds: claim_id -> {decision, payable_amount, fields{}, fraud_flags[], cost_inr, timings{}}"""
    per_field = {f: Counter() for f in FIELDS}
    dec_ok, pay_err, pay_exact, pay_1pct = 0, [], 0, 0
    confusion: Counter = Counter()
    flag_tp = flag_fp = flag_fn = 0
    rows = []
    costs, step_ms = [], {}
    type_n = type_ok = 0
    for g in gold:
        cid = g["claim_id"]
        p = preds.get(cid)
        row = {"claim_id": cid, "gold_decision": g["decision"], "gold_payable": g["payable_amount"]}
        if not p:
            row["missing"] = True
            for f in FIELDS:
                per_field[f]["fn"] += 1
            confusion[(g["decision"], "missing")] += 1
            rows.append(row)
            continue
        for f in FIELDS:
            pv, gv = (p.get("fields") or {}).get(f), g.get(f)
            ok = field_match(f, pv, gv)
            if pv is not None and ok:
                per_field[f]["tp"] += 1
            elif pv is not None:
                per_field[f]["fp"] += 1
                per_field[f]["fn"] += 1
            else:
                per_field[f]["fn"] += 1
            row[f] = {"pred": pv, "gold": gv, "ok": ok}
        d_ok = p.get("decision") == g["decision"]
        dec_ok += d_ok
        confusion[(g["decision"], p.get("decision"))] += 1
        err = abs(float(p.get("payable_amount") or 0) - float(g["payable_amount"]))
        pay_err.append(err)
        pay_exact += err <= 1
        pay_1pct += err <= max(1, 0.01 * float(g["payable_amount"]))
        exp, got = expected_flags(g), set(p.get("fraud_flags") or [])
        flag_tp += len(exp & got)
        flag_fp += len(got - exp)
        flag_fn += len(exp - got)
        row.update({"decision": p.get("decision"), "decision_ok": d_ok, "payable": p.get("payable_amount"),
                    "payable_error": round(err, 2), "flags_expected": sorted(exp), "flags_got": sorted(got)})
        if "claim_type" in g:  # M7 cases: inpatient | daycare
            type_n += 1
            type_ok += p.get("claim_type") == g["claim_type"]
            row.update({"gold_claim_type": g["claim_type"], "claim_type": p.get("claim_type")})
        rows.append(row)
        if p.get("cost_inr") is not None:
            costs.append(p["cost_inr"])
        for k, v in (p.get("timings") or {}).items():
            if k.endswith("_ms"):
                step_ms.setdefault(k[:-3], []).append(v)

    def prf(c: Counter) -> dict:
        pr = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else 0.0
        rc = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        return {"precision": round(pr, 3), "recall": round(rc, 3), "f1": round(f1, 3)}

    micro = Counter()
    for c in per_field.values():
        micro.update(c)
    n = len(gold)

    def pct(xs, q):
        xs = sorted(xs)
        return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 1) if xs else None

    return {
        "n_claims": n,
        "field_f1": {f: prf(c) for f, c in per_field.items()},
        "field_f1_micro": prf(micro),
        "decision_accuracy": round(dec_ok / n, 3) if n else None,
        "decision_confusion": {f"{a}->{b}": v for (a, b), v in sorted(confusion.items())},
        "payable_mae_inr": round(statistics.mean(pay_err), 2) if pay_err else None,
        "payable_exact_rate": round(pay_exact / n, 3) if n else None,
        "payable_within_1pct_rate": round(pay_1pct / n, 3) if n else None,
        "fraud_flags": {"tp": flag_tp, "fp": flag_fp, "fn": flag_fn,
                        "precision": round(flag_tp / (flag_tp + flag_fp), 3) if flag_tp + flag_fp else None,
                        "recall": round(flag_tp / (flag_tp + flag_fn), 3) if flag_tp + flag_fn else None},
        "claim_type_accuracy": round(type_ok / type_n, 3) if type_n else None,
        "cost_inr_per_claim": {"avg": round(statistics.mean(costs), 4) if costs else None, "max": round(max(costs), 4) if costs else None},
        "latency_ms_per_step": {k: {"p50": pct(v, 0.5), "p90": pct(v, 0.9)} for k, v in sorted(step_ms.items())},
    }, rows
