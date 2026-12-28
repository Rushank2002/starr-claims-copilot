# Changelog

## [1.3.0] — 2026-12-28 — Rule changes from the workbench

**Why:** A rule change (a new co-pay, a higher sub-limit) needed a code change and a redeploy. The insurer's claims head should be able to make it from the workbench, see its effect before it goes live, and undo it, without anyone editing code.

**What changed**
- **Rule versions in the database** (`rule_versions`, `app/rules/rulebook.py`). Each version is a full set of the numbers the engine applies: room and ICU limits, cataract sub-limit, age co-pay, non-network co-pay, co-pay cap, waiting periods, day-care rules. The two contracted versions are seeded from `rules/policies.py` on every start and cannot be retired.
- **The engine takes the rule book as input** instead of reading constants. The version is still chosen by admission date: the latest one starting on or before it. For the same start date, the later publication wins.
- **Supervisor-only changes.** `require_supervisor` now guards every write: create a draft, edit, publish, retire, delete. Officers can read versions and previews.
- **Preview and publish run the same code** (`app/rules/reapply.py`). It re-adjudicates open claims from what is stored (fields, policy snapshot, classified lines, network value, blockers found before the rules), with no OCR, LLM or core call. Claims with a final decision never change. Every re-applied claim gets a `rules_reapplied` audit event with before and after, and cites the version with its changes, reason and publisher.
- **Rule versions page** in the workbench: drafts, editor, impact table, publish and retire.
- Adjudications now also store the classified lines, the blockers found before the rules and the day-care wording, so re-applying needs no re-reading.
- `scripts/check_rule_replay.py`: a read-only check that re-applying the current rules reproduces every stored claim.

**Checks:**
- 48 tests pass (5 new in `tests/test_rule_versions.py`).
- Gold-20 and M7 sets are unchanged: decision accuracy 1.0, payable exact 1.0.
- Replay is unchanged on the live database: 91 claims. Three claims processed before 1.2.0 show the per-line rounding added since then; their decision and payable are the same.

## [1.2.1] — 2026-12-27 — Hosting: always-on on free tiers

**Why:** On the free Render plan, the service sleeps after 15 minutes idle. The first visit then returned a 502 for up to a minute while it woke up. Keeping it awake with a ping would have kept Neon (serverless Postgres) awake too, because the worker polls every second. That would use about 186 compute-hours a month against Neon's free 100.

**What changed**
- **`GET /api/ping`**: a keep-alive endpoint that needs no database. It is now the Render health check (`render.yaml`), and an external free monitor calls it every 10 minutes.
- **Worker idle mode** (`app/worker.py`):
  - After `IDLE_AFTER_S` (600 s) with no requests other than the ping, the in-process worker polls the queue every `IDLE_POLL_S` (1800 s) instead of every second.
  - It pauses the core reconcile job and closes its database connections, so Neon can suspend.
  - Any other request wakes it at once.
  - A queue that still has jobs is drained without waiting.
  - A standalone worker (`python -m app.worker`) never goes idle.
- 3 new tests (`tests/test_idle.py`). No change to claims, rules or the test hook.

## [1.2.0] — 2026-12-25 — M7 change request from Starr Health

**Why:** Starr Health approved two changes for its new policy year, for claims admitted on or after 1 Jan 2027. Claims admitted before that keep the old rules.

**What changed**
- **Rule versions by admission date.** There are two rulesets in `rules/policies.py`: `2026-v1` (admitted before 1 Jan 2027) and `2027-01` (admitted from that date). The version is chosen from the admission date, never from the day a claim is processed. Every adjudication records the version it used, and the workbench shows it.
- **New claim type: day-care.** A claim is day-care when the discharge summary says "day care" / "day-care", or when admission and discharge are on the same date (2027 rules only). Room-rent capping (4.1) and its proportionate deduction (4.2) do not apply. Non-payables (5.1), waiting periods (3.1, 3.2), the cataract sub-limit (4.3) and co-pay still apply. The type is shown in the queue, the claim view and the first line of the decision reason. Cited as endorsement **E1**.
- **New co-pay: non-network hospital, 15%.** It is applied after all other deductions, on top of the age co-pay (Smart 10% at 61+, Senior 20%), and capped at 30% in total. Cited as endorsement **E2**.
- **Where network status comes from:**
  1. The claim itself (test hook `network`, upload form, or officer).
  2. Otherwise, a new hospital registry that officers fill in from the claim view.
  3. Otherwise, it is unknown. For a 2027 admission, the claim goes to query with a blocker until an officer sets it. Setting it re-adjudicates on the cached extraction (no LLM cost) and is audited.
- **Test hook:** the result now includes `"claim_type": "inpatient" | "daycare"`. Everything else is unchanged.
- **Date check:** a date is "impossible" only if it is more than `FUTURE_DATE_GRACE_DAYS` (default 366) after today, instead of any date after today. Claims for the 2027 policy year are filed and tested before 1 Jan 2027, so the old rule sent every one of them to query.
- **Extraction:** the OCR parser and the vision prompt record whether a page says "day care". Common day-care conditions (chemotherapy, dialysis, tonsillectomy, endoscopy) were added to the keyword list that needs no LLM.

**How it was rolled out without breaking claims in the queue**
- The rule version follows the admission date, so a claim in the queue, or re-run later, keeps the rules it was admitted under.
- All 60 queued claims were snapshotted, re-run on the new code and compared: **0 of 60 changed** (all adjudicated under `2026-v1`).
- The gold set re-run is unchanged (20/20 decisions, 20/20 exact amounts).
- No schema change to existing tables. One new table (`hospitals`) is created on start-up.

**Tests and evals**
- 13 new tests: 11 engine unit tests (`tests/test_m7.py`), including the 31 Dec / 1 Jan cut-off and the brief's ₹50,000 → ₹35,000 example, plus 2 end-to-end tests (officer sets network, registry reuse, hook `claim_type`).
- 8 new eval cases (`evals/m7/`): 3 day-care, 2 non-network, 2 with both, and 1 cut-off case. Before: 0/8 decisions, 2/8 exact amounts, 8 false `impossible_dates` flags. After: 8/8, 8/8, 0. See the README for the full table.

## [1.1.0] — 2026-12-23

Scale and accuracy pass, driven by the full 60-claim run and the gold-set evals.

- **OCR first:** Tesseract plus a label parser reads printed pages. A quality gate sends a page to the vision LLM only when OCR cannot be trusted, and 77% of pages now need no LLM. Groq's free tier (100 requests/day) could not carry even the 60-claim pack with LLM-only extraction.
- **LLM fallback chain:** Groq, then Gemini (gemini-3.5-flash-lite). Per-minute limits are waited out; a daily quota, an auth error or a retired model puts that provider on cooldown. Every page records which provider read it.
- **Verify before flag:** a fraud flag that rests on an OCR-only page triggers an LLM re-read of that page first.
- **Quality gate, tighter:** bill lines must equal the printed total exactly (was ±₹1). Names with stray characters are escalated. OCR specks (1–2 character tokens under 50% confidence) are ignored. l/I is repaired in names, and ICD codes are stripped from diagnoses even when OCR misreads them.
- **Rounding:** lines reduced under clause 4.1 / 4.2 are rounded to the rupee, matching the gold set (fixes ₹1 differences on CLM010 and CLM015).
- **Duplicate bills:** only earlier submissions count, so the original claim is no longer flagged alongside the resubmission (CLM004 / CLM032).
- **Duplicate pages:** a byte-identical page carries no reading of its own (it is analysed through the page it copies).
- **Degraded pages:** when no LLM quota is left, the OCR reading is kept, marked, and shown to the officer as a quality note. `scripts/retry_degraded.py` re-reads those pages later.
- **Evals (gold 20):** decisions 18 → 20 / 20, exact payable 17 → 20 / 20, field F1 0.95 → 0.99, fraud flag precision 0.5 → 1.0 (recall 1.0).

## [1.0.0] — 2026-12-21

Initial pilot build.

- Ingestion: multi-file upload and URL intake; PDF/image rendering; pHash duplicate pages; vision-LLM page classification and extraction; OCR word boxes for highlights; OCR-regex fallback; Postgres job queue with retries, backoff and progress.
- Adjudication: deterministic engine for room-rent limit (4.1), proportional deduction (4.2), cataract sub-limit (4.3), non-payables (5.1), exclusions (5.2), waiting periods (3.1, 3.2), co-pay (6.1), sum-insured cap (1.3). Every line has a payable amount, clause and reason. LLM classifies only the lines and conditions keywords cannot place, and its answers are validated against the clause catalog.
- Fraud signals: duplicate_bill, impossible_dates, total_mismatch, name_age_mismatch, each with evidence.
- Workbench: queue, claim view with source-page highlights, approve/override with reason, audit trail, metrics, policy wordings, grounded chat.
- Core adapter: SOAP client with session refresh, retries, idempotent outbox and reconciliation.
- Evals: gold-set runner (field F1, payable error, decision accuracy, fraud P/R, ₹/claim, latency per step).
- Docker Compose on-prem install.
