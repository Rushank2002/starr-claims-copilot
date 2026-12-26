"""The claim pipeline (one queued job per claim).

render -> OCR + quality gate (vision LLM only for pages that fail it, 3 pages in parallel) -> consolidate -> policy from core
-> classify -> adjudicate (deterministic) -> fraud signals (LLM re-read of OCR-only pages behind a flag) -> decision -> ready

Every stage is idempotent (pages already rendered/extracted are skipped), so a retried or
recovered job resumes where the last attempt stopped instead of paying for the LLM twice.
"""
import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from app import audit
from app.config import get_settings
from app.core.soap import CoreError
from app.core.tasks import fetch_policy
from app.db import session_scope
from app.fraud import signals
from app.models import Claim, Document, Page
from app.pipeline import consolidate as cons
from app.pipeline import extract, intake, llm, ocr
from app.pipeline.render import render
from app.rules import classify, engine
from app.rules import network as net
from app.rules.policies import PLANS, plan_code
from app.worker import handler

log = logging.getLogger("pipeline")
EXTRACT_PARALLEL = 3


def _set_stage(claim_pk: str, stage: str, progress: int, status: str = "processing") -> None:
    with session_scope() as db:
        c = db.get(Claim, claim_pk)
        if c:
            c.stage, c.progress, c.status = stage, progress, status


def _timing(timings: dict, key: str, t0: float) -> None:
    timings[key] = round(timings.get(key, 0) + (time.monotonic() - t0) * 1000, 1)


@handler("process_claim")
def process_claim(payload: dict, last_attempt: bool) -> None:
    claim_pk = payload["claim_pk"]
    try:
        _run(claim_pk, last_attempt, payload.get("urls") or [])
    except intake.IntakeError as exc:  # bad input (404, wrong type): retrying will not help
        with session_scope() as db:
            c = db.get(Claim, claim_pk)
            if c:
                c.status, c.stage, c.error = "failed", "failed", str(exc)[:2000]
                audit.log(db, "pipeline_failed", claim_pk=claim_pk, actor="system:pipeline", error=str(exc)[:500])
        return
    except Exception as exc:
        if last_attempt:
            with session_scope() as db:
                c = db.get(Claim, claim_pk)
                if c:
                    c.status, c.stage, c.error = "failed", "failed", f"{type(exc).__name__}: {exc}"[:2000]
                    audit.log(db, "pipeline_failed", claim_pk=claim_pk, actor="system:pipeline", error=str(exc)[:500])
        else:
            _set_stage(claim_pk, "retrying", 0, status="processing")
        raise


class _VerifyPages(Exception):
    """A fraud flag rests on pages read only by OCR: re-read them with the LLM before raising it."""

    def __init__(self, pages: list[tuple[str, bytes]], timings: dict):
        super().__init__(f"verify {len(pages)} page(s)")
        self.pages = pages
        self.timings = timings


def _run(claim_pk: str, last_attempt: bool, urls: list[str]) -> None:
    try:
        _run_once(claim_pk, last_attempt, urls, verified=False)
    except _VerifyPages as v:
        _set_stage(claim_pk, "verifying", 90)
        usage = llm.Usage()
        t0 = time.monotonic()
        for pid, jpeg in v.pages:
            try:
                ex = extract.extract_page_llm(jpeg, usage)
            except llm.LLMUnavailable:
                break  # no LLM quota: keep the OCR reading, the flag stands and the officer checks it
            ex["extractor"] = "llm:" + str(ex.pop("_model", ""))
            ex["verified_flag"] = True
            with session_scope() as db:
                pg = db.get(Page, pid)
                pg.extraction, pg.doc_type = ex, ex["doc_type"]
        v.timings["verify_ms"] = round((time.monotonic() - t0) * 1000, 1)
        with session_scope() as db:
            db.get(Claim, claim_pk).timings = v.timings
        _add_usage(claim_pk, usage)
        _run_once(claim_pk, last_attempt, [], verified=True)


def _pages_to_verify(flags: list[dict], pages: list) -> list:
    seqs = {f["evidence"].get("page_seq") for f in flags}
    if any(f["code"] == "name_age_mismatch" and not f["evidence"].get("page_seq") for f in flags):
        seqs |= {p.seq for p in pages if p.doc_type == "id"}
    return [p for p in pages if p.seq in seqs and str((p.extraction or {}).get("extractor", "")).startswith("ocr")]


def _run_once(claim_pk: str, last_attempt: bool, urls: list[str], verified: bool) -> None:
    s = get_settings()
    t_start = time.monotonic()
    timings: dict = {}
    usage = llm.Usage()

    # ------------------------------------------------------------------ 0. download (eval hook / URL intake)
    if urls:
        _set_stage(claim_pk, "downloading", 2)
        t0 = time.monotonic()
        with session_scope() as db:
            have = {d.source_url for d in db.scalars(select(Document).where(Document.claim_pk == claim_pk)).all()}
        for url in urls:
            if url in have:
                continue  # already fetched by an earlier attempt
            name, data = intake.download(url)
            with session_scope() as db:
                intake.add_document(db, db.get(Claim, claim_pk), name, data, source_url=url)
        with session_scope() as db:
            c = db.get(Claim, claim_pk)
            c.timings = {**(c.timings or {}), "download_ms": round((time.monotonic() - t0) * 1000, 1)}

    _set_stage(claim_pk, "rendering", 5)

    # ------------------------------------------------------------------ 1. render pages
    t0 = time.monotonic()
    with session_scope() as db:
        claim = db.get(Claim, claim_pk)
        if claim is None:
            return
        timings = dict(claim.timings or {})
        docs = db.scalars(select(Document).where(Document.claim_pk == claim_pk).order_by(Document.filename)).all()
        existing = {p.document_id for p in claim.pages}
        seq = len(claim.pages)
        for doc in docs:
            if doc.id in existing:
                continue
            for rp in render(doc.data, doc.content_type):
                seq += 1
                db.add(Page(claim_pk=claim_pk, document_id=doc.id, seq=seq, page_no=rp.page_no, image=rp.jpeg,
                            width=rp.width, height=rp.height, phash=rp.phash))
        db.flush()
        # the exact same image twice in one claim (same file uploaded twice) -> analyse once.
        # Near-identical images are NOT merged: same-template documents look alike to image hashes;
        # repeated bills are merged later by bill number (consolidate.py).
        seen: dict[str, str] = {}
        for p in sorted(claim.pages, key=lambda p: p.seq):
            digest = hashlib.sha256(p.image).hexdigest()
            if digest in seen and not p.duplicate_of:
                p.duplicate_of = seen[digest]
            if p.duplicate_of:  # analysed once, through the page it copies: no reading of its own
                p.extraction, p.status = None, "done"
            seen.setdefault(digest, p.id)
    _timing(timings, "render_ms", t0)

    # ------------------------------------------------------------------ 2+3. OCR + extraction
    _set_stage(claim_pk, "extracting", 15)
    with session_scope() as db:
        todo = [(p.id, p.image, p.ocr_words) for p in db.scalars(
            select(Page).where(Page.claim_pk == claim_pk, Page.status != "done", Page.duplicate_of.is_(None))
            .order_by(Page.seq)).all()]
        total_pages = db.query(Page).filter(Page.claim_pk == claim_pk, Page.duplicate_of.is_(None)).count()

    use_llm = llm.configured()
    t_ocr = [0.0]
    t_llm = [0.0]

    ocr_first = s.extraction_mode == "ocr_first"

    def llm_read(jpeg: bytes) -> dict:
        ex = extract.extract_page_llm(jpeg, usage)
        ex["extractor"] = "llm:" + str(ex.pop("_model", s.vision_model))
        return ex

    def work(item):
        """OCR first; the vision LLM only for pages that fail the quality gate (or in llm_only mode)."""
        pid, jpeg, words = item
        if words is None and ocr.available():
            a = time.monotonic()
            words = ocr.words(jpeg)
            t_ocr[0] += time.monotonic() - a
        a = time.monotonic()
        ex, err = None, None
        try:
            if ocr_first and words is not None:
                ocr_ex = extract.extract_page_text(ocr.lines_text(words))
                ok, why = extract.ocr_quality_gate(ocr_ex, words)
                if ok:
                    ex = {**ocr_ex, "gate": why}
                elif use_llm:
                    try:
                        ex = {**llm_read(jpeg), "escalated": why}
                    except llm.LLMUnavailable:
                        ex = {**ocr_ex, "gate_failed": why, "degraded": "LLM quota exhausted; OCR reading kept"}
                else:
                    ex = {**ocr_ex, "gate_failed": why, "degraded": "no LLM configured; OCR reading kept"}
            elif use_llm:
                ex = llm_read(jpeg)
            elif words is not None:
                ex = extract.extract_page_text(ocr.lines_text(words))
            else:
                raise RuntimeError("No extractor available: set GROQ_API_KEY / GEMINI_API_KEY or install tesseract")
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            if words is not None:  # degrade to OCR rather than fail the page
                ex = extract.extract_page_text(ocr.lines_text(words))
                ex["degraded"] = err
                err = None
        t_llm[0] += time.monotonic() - a
        return pid, ex, words, err

    done = total_pages - len(todo)
    failures = []
    with ThreadPoolExecutor(max_workers=EXTRACT_PARALLEL) as pool:
        for pid, ex, words, err in pool.map(work, todo):
            done += 1
            with session_scope() as db:
                p = db.get(Page, pid)
                if words is not None:
                    p.ocr_words = words
                if ex is not None:
                    p.extraction, p.doc_type, p.status, p.error = ex, ex["doc_type"], "done", None
                else:
                    p.status, p.error = "failed", err
                    failures.append(err)
                c = db.get(Claim, claim_pk)
                c.progress = 15 + int(55 * done / max(total_pages, 1))
    timings["ocr_ms"] = round(timings.get("ocr_ms", 0) + t_ocr[0] * 1000, 1)
    timings["extract_ms"] = round(timings.get("extract_ms", 0) + t_llm[0] * 1000, 1)
    _add_usage(claim_pk, usage)
    if failures and not last_attempt:
        raise RuntimeError(f"{len(failures)} page(s) failed extraction: {failures[0]}")

    # ------------------------------------------------------------------ 4. consolidate
    _set_stage(claim_pk, "consolidating", 72)
    t0 = time.monotonic()
    with session_scope() as db:
        claim = db.get(Claim, claim_pk)
        page_dicts = [
            {"id": p.id, "seq": p.seq, "doc_type": p.doc_type, "extraction": p.extraction,
             "ocr_words": p.ocr_words, "duplicate_of": p.duplicate_of}
            for p in claim.pages
        ]
        fields = cons.consolidate(page_dicts)
        claim.fields = fields
        for p in claim.pages:  # duplicates inherit the type of the page they copy
            if p.duplicate_of and not p.doc_type:
                orig = next((q for q in claim.pages if q.id == p.duplicate_of), None)
                p.doc_type = orig.doc_type if orig else None
        policy_number = claim.policy_number
    _timing(timings, "consolidate_ms", t0)

    # ------------------------------------------------------------------ 5. policy from core
    _set_stage(claim_pk, "core_lookup", 78)
    t0 = time.monotonic()
    blockers: list[str] = []
    policy = None
    with session_scope() as db:
        try:
            policy = fetch_policy(db, policy_number)
            if policy is None:
                blockers.append(f"Policy {policy_number} not found in the core system.")
        except CoreError as e:
            if not last_attempt:
                raise
            blockers.append(f"Core system unavailable ({e.code}); policy details taken from the ID card, verify.")
            policy = _policy_from_id_card(fields, policy_number)
    _timing(timings, "core_policy_ms", t0)

    # ------------------------------------------------------------------ 6. classify (rules first, LLM for the rest)
    _set_stage(claim_pk, "adjudicating", 85)
    t0 = time.monotonic()
    usage2 = llm.Usage()
    code = plan_code((policy or {}).get("plan")) or plan_code(cons.value(fields, "plan"))
    items = []
    for it in fields["line_items"]:
        c = classify.classify_item_keywords(it["description"])
        items.append({**it, **(c or {"category": None, "by": "none"})})
    unknown = sorted({i["description"] for i in items if not i["category"]})
    if unknown and code and use_llm:
        try:
            got = classify.classify_items_llm(unknown, code, usage2)
            for i in items:
                if not i["category"] and i["description"] in got:
                    i.update(got[i["description"]])
        except Exception as e:  # noqa: BLE001
            log.warning("LLM item classification failed: %s", e)
    for i in items:
        if not i["category"]:
            i["category"], i["by"] = "other_payable", "none"

    dx, proc = cons.value(fields, "diagnosis"), cons.value(fields, "procedure")
    cond = classify.classify_condition_keywords(dx, proc)
    cond_llm = None
    if use_llm and code and dx and not (cond["accident"] or cond["specific_condition"] or cond["excluded"]
                                        or cond["known_general"]):
        try:
            cond_llm = classify.classify_condition_llm(dx, proc, code, usage2)
            # rules found nothing; accept the LLM's reading only for the waiting-period questions
            for k in ("accident", "specific_condition", "excluded"):
                if cond_llm.get(k):
                    cond[k] = cond_llm[k]
                    cond["by"] = "llm"
        except Exception as e:  # noqa: BLE001
            log.warning("LLM condition classification failed: %s", e)
    _timing(timings, "classify_ms", t0)
    _add_usage(claim_pk, usage2)

    # ------------------------------------------------------------------ 7. adjudicate + fraud + decide
    t0 = time.monotonic()
    with session_scope() as db:
        claim = db.get(Claim, claim_pk)
        if not fields.get("bills"):
            blockers.append("No hospital bill found among the documents.")
        doc_pol = cons.value(fields, "policy_number")
        if doc_pol and policy_number and doc_pol.upper() != policy_number.upper():
            blockers.append(f"Documents show policy {doc_pol} but the claim was filed under {policy_number}.")
        if not code:
            blockers.append("Plan could not be determined; cannot apply policy limits.")

        adjud = None
        res = None
        hospital = cons.value(fields, "hospital_name")
        network, network_source = net.resolve(db, claim.network, hospital)
        daycare_text = any((p.extraction or {}).get("day_care") for p in claim.pages
                           if p.doc_type == "discharge" and not p.duplicate_of)
        if code:
            si = Decimal(str((policy or {}).get("sum_insured") or cons.value(fields, "sum_insured") or 0))
            inp = engine.Inputs(
                plan=code,
                sum_insured=si,
                first_policy_start=engine.to_date((policy or {}).get("first_policy_start_date")),
                dob=engine.to_date((policy or {}).get("date_of_birth") or cons.value(fields, "dob")),
                member_age=(policy or {}).get("age"),
                admission=engine.to_date(cons.value(fields, "admission_date")),
                discharge=engine.to_date(cons.value(fields, "discharge_date")),
                room=fields.get("room"),
                line_items=items,
                condition=cond,
                diagnosis=dx,
                procedure=proc,
                claim_type=claim.claim_type,
                network=network,
                total_billed=Decimal(str(cons.value(fields, "total_billed"))) if cons.value(fields, "total_billed") is not None else None,
                daycare_text=daycare_text,
                ruleset=s.ruleset_override or None,
            )
            res = engine.adjudicate(inp)
            res.params.update({"network_source": network_source, "hospital": hospital})
            claim.claim_type = res.claim_type
        _timing(timings, "adjudicate_ms", t0)

        t1 = time.monotonic()
        pages = list(claim.pages)
        flags = signals.detect(db, claim, fields, policy, pages)
        _timing(timings, "fraud_ms", t1)
        if flags and not verified and llm.configured():
            suspects = _pages_to_verify(flags, pages)
            if suspects:
                raise _VerifyPages([(p.id, p.image) for p in suspects], timings)

        if res is not None:
            decision, reasons = engine.decide(res, flags, blockers, s.approve_tolerance_pct)
            for f in flags:
                res.cite("7.4")
            adjud = {
                "plan": code,
                "plan_name": PLANS[code]["name"],
                "eligible": res.eligible,
                "reject_reasons": res.reject_reasons,
                "lines": res.lines,
                "steps": res.steps,
                "billed": float(res.billed),
                "payable": float(res.payable),
                "citations": engine.citation_texts(code, res.citations),
                "notes": res.notes,
                "params": res.params,
                "condition": cond,
                "condition_llm": cond_llm,
                "decision": decision,
                "reasons": reasons,
                "blockers": blockers + [b for b in res.blockers if b not in blockers],
                "ruleset": res.ruleset,
                "claim_type": res.claim_type,
            }
            payable = float(res.payable)
        else:
            decision, payable = "query", 0.0
            adjud = {"decision": "query", "reasons": blockers, "blockers": blockers, "lines": [], "steps": [],
                     "citations": [], "payable": 0.0, "billed": cons.value(fields, "total_billed")}

        claim.policy = policy
        claim.adjudication = adjud
        claim.fraud_flags = flags
        claim.quality_notes = _quality_notes(fields, claim.pages)
        claim.auto_decision = decision
        claim.auto_payable = payable
        claim.status, claim.stage, claim.progress, claim.error = "ready", "ready", 100, None
        claim.ready_at = datetime.now(timezone.utc)
        kinds = [str((p.extraction or {}).get("extractor", "")) for p in claim.pages if not p.duplicate_of]
        timings["pages_ocr"] = sum(k.startswith("ocr") for k in kinds)
        timings["pages_llm"] = sum(k.startswith("llm") for k in kinds)
        timings["total_ms"] = round(timings.get("total_ms", 0) + (time.monotonic() - t_start) * 1000, 1)
        claim.timings = timings
        audit.log(db, "auto_decision", claim_pk=claim.id, actor="system:engine", decision=decision, payable=payable,
                  fraud_flags=signals.codes(flags), blockers=adjud.get("blockers"), plan=code,
                  claim_type=claim.claim_type, ruleset=adjud.get("ruleset"),
                  llm_cost_inr=round(claim.cost_inr, 4))


def _add_usage(claim_pk: str, usage: llm.Usage) -> None:
    if not usage.calls:
        return
    with session_scope() as db:
        c = db.get(Claim, claim_pk)
        c.llm_tokens_in += usage.tokens_in
        c.llm_tokens_out += usage.tokens_out
        c.cost_inr = round((c.cost_inr or 0) + usage.cost_inr, 4)
        t = dict(c.timings or {})
        t.setdefault("llm_calls", 0)
        t["llm_calls"] += usage.calls
        c.timings = t


def _policy_from_id_card(fields: dict, policy_number: str) -> dict | None:
    plan = cons.value(fields, "plan")
    if not plan:
        return None
    return {"policy_number": policy_number, "plan": plan_code(plan), "member_name": cons.value(fields, "patient_name"),
            "date_of_birth": cons.value(fields, "dob"), "sum_insured": cons.value(fields, "sum_insured"),
            "first_policy_start_date": None, "source": "id_card"}


def _quality_notes(fields: dict, pages) -> list[str]:
    notes = []
    dups = [p for p in pages if p.duplicate_of]
    for p in dups:
        orig = next((q for q in pages if q.id == p.duplicate_of), None)
        notes.append(f"Page {p.seq} is a duplicate of page {orig.seq if orig else '?'} (counted once).")
    for bn, seqs in (fields.get("repeated_bills") or {}).items():
        notes.append(f"Bill {bn} appears on pages {', '.join(map(str, seqs))} (counted once).")
    for f in ("patient_name", "admission_date", "discharge_date", "diagnosis"):
        if (fields.get(f) or {}).get("conflict"):
            vals = sorted({str(r["value"]) for r in fields[f]["sources"]})
            notes.append(f"Documents disagree on {f.replace('_', ' ')}: {' / '.join(vals)}.")
    failed = [p.seq for p in pages if p.status == "failed"]
    if failed:
        notes.append(f"Pages {failed} could not be read; review manually.")
    for p in pages:
        e = p.extraction or {}
        if e.get("degraded") and not p.duplicate_of:
            notes.append(f"Page {p.seq} was read by OCR only ({e.get('gate_failed') or 'LLM unavailable'}); "
                         "check its values against the image.")
    for a in fields.get("anomalies") or []:
        notes.append(f"Page {a['seq']}: {a['text']}")
    return notes
