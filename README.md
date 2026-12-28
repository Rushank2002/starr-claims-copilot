# Starr Health Claims Copilot

The copilot reads a health claim's documents (scanned PDFs, phone photos, handwriting), applies the policy wording with a deterministic rules engine and clause citations, and raises fraud signals. It gives an officer a recommendation they can check line by line against the source pages. The officer's decision is pushed to Starr's legacy SOAP core with session handling, retries and idempotency.

**Live:** https://starr-claims-copilot-949x.onrender.com (log in as `officer1` / `starr-demo`). It runs on free tiers: Render (one Docker service) and Neon (Postgres). A free external monitor pings `/api/ping` every 10 minutes so the service does not sleep. If the monitor ever misses, the first request can take about a minute to wake the service. On the free 0.1 CPU, a new claim takes about 2–3 minutes to process (OCR is CPU-bound); locally it takes about 20–40 s. Health: [/api/health](https://starr-claims-copilot-949x.onrender.com/api/health).

- **Architecture, data model and trade-offs:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Discovery, pilot plan, metrics, risks, data residency (M1):** [docs/DISCOVERY_AND_ROLLOUT.md](docs/DISCOVERY_AND_ROLLOUT.md)
- **Changes, including the mid-week change request (M7):** [CHANGELOG.md](CHANGELOG.md)
- **Latest eval results:** [backend/evals/results/latest.md](backend/evals/results/latest.md)

Stack: **FastAPI + PostgreSQL** (backend/), **React + Vite + TypeScript** (Frontend/), **Tesseract OCR** first, then **Groq** (Qwen 3.8 27B vision, gpt-oss-120b text) with **Gemini** (gemini-3.5-flash-lite) as fallback, Docker Compose.

## Results

Gold set of 20 claims, full pipeline (OCR → LLM on escalation → rules → fraud signals). Reproduce with `python -m evals.run_evals`; latest report in [backend/evals/results/latest.md](backend/evals/results/latest.md).

| Metric | Result |
|---|---|
| Decision accuracy (approve / partial / reject / query) | **20 / 20** |
| Payable amount exact to the rupee | **20 / 20** (mean absolute error ₹0) |
| Field F1 (name, admission, discharge, diagnosis, total billed) | **0.99** (99 of 100 fields) |
| Fraud flags | **2 / 2 found, 0 false** (precision 1.0, recall 1.0) |
| LLM cost per claim | about ₹0.01 (estimated from the per-token prices in `backend/app/config.py`; Gemini free tier counted as ₹0) |

The one field miss is CLM016's discharge date: both documents print 2026-10-14 (before the 10-16 admission, which is the fraud the claim was built to show), and the gold value 10-17 is not on any page. The claim is correctly flagged `impossible_dates` and sent to query.

### Change request (M7): before and after

8 cases of our own in [backend/evals/m7/](backend/evals/m7/) (built by `python -m evals.m7.make_cases`), on real members from the core with fictional hospitals:
- **Day-care:** C01, C02, C08
- **Non-network:** C03, C05
- **Both together:** C04, C06
- **Cut-off:** C07, a same-day, non-network claim admitted 31 Dec 2026, which must keep the old rules

The expected amounts are worked by hand in `make_cases.py`. "Before" is the v1.1.0 behaviour, replayed with `RULESET_OVERRIDE=2026-v1 FUTURE_DATE_GRACE_DAYS=0`.

| Metric | Before (v1.1.0) | After (v1.2.0) |
|---|---|---|
| Decision accuracy, 8 M7 cases | 0 / 8 | **8 / 8** |
| Payable exact to the rupee | 2 / 8 (mean error ₹5,080) | **8 / 8** (₹0) |
| Claim type (`inpatient` / `daycare`) | 3 / 8 (no day-care type) | **8 / 8** |
| False fraud flags | 8 (`impossible_dates`: 2027 dates looked "in the future") | **0** |
| Gold set, 20 claims (all admitted before 2027) | 20/20 decisions, 20/20 exact | **unchanged**: 20/20, 20/20 |
| 60 claims already in the queue | — | **0 of 60 changed** after re-running on the new code |

Reports: [latest_m7.md](backend/evals/results/latest_m7.md) (after), and the "before" run in `backend/evals/results/` (label "before: v1.1.0 behaviour").

All 60 claims in the pack: 274 distinct pages, **77% read by Tesseract alone** (210), 64 escalated to an LLM (52 Gemini, 12 Groq, after Groq's free daily quota ran out), 0 left degraded. Outcomes: 27 partial, 17 approve, 9 reject, 7 query. The 7 queries are 2 tampered totals, 1 impossible dates, 2 documents belonging to a different person than the policy holder, and 2 bills resubmitted from an earlier claim.

## Test logins

| Username | Password | Role |
|---|---|---|
| `officer1` … `officer5` | `starr-demo` | Claims officer (pilot group of 5) |
| `supervisor` | `starr-demo` | Claims head: the only login that can create, publish and retire rule versions |

## Feature status

| # | Requirement | Status | Where |
|---|---|---|---|
| M1 | Discovery, architecture, rollout plan, residency | Done | docs/, ARCHITECTURE.md |
| M2 | Multi-file upload, page classification, structured extraction, async with retries and progress | Done (OCR first, vision LLM only for pages that fail the quality gate) | `pipeline/`, Upload page |
| M3 | Room-rent proportion, co-pay, sub-limits, waiting periods, non-payables; LLM clause reasoning with citations; reason on every line | Done | `rules/engine.py`, `rules/classify.py`, Adjudication tab |
| M4 | Duplicate bills across claims, impossible dates, total mismatch, name/age mismatch | Done | `fraud/signals.py`, Signals tab |
| M5 | Queue, claim view with field → source page highlights, approve/override with reason (logged), turnaround metrics | Done | Frontend |
| M6 | SOAP adapter: sessions, retries, idempotency, push + reconcile | Done | `core/` |
| M7 | Change request: day-care claim type, 15% non-network co-pay (cap 30%), rules versioned by admission date (cut-off 1 Jan 2027) | Done (v1.2.0, 25 Dec) | `rules/policies.py` (rulesets), `rules/engine.py`, `rules/network.py`, `tests/test_m7.py`, `evals/m7/`, CHANGELOG.md |
| Extra | Rule changes from the workbench: the supervisor edits the numbers as a new version from a start date, previews which open claims change, publishes; officers read only | Done (v1.3.0, 28 Dec) | `rules/rulebook.py`, `rules/reapply.py`, `routers/rules.py`, Rule versions page, `tests/test_rule_versions.py` |
| G1 | Reproducible evals: field F1, payable error, decision accuracy, ₹/claim, latency/step | Done | `evals/` |
| G2 | Audit trail of every automated and human decision | Done | `audit_log`, Audit page |
| Bonus | Handwritten Hindi documents | Any page with Devanagari text is always sent to the vision LLM (prompted for Hindi and handwriting); Tesseract `hin` is installed in the Docker image | `pipeline/extract.py` |
| Bonus | Officer chat grounded on one claim | Done (cites pages and clauses; flags ungrounded answers) | `routers/chat.py`, Chat tab |
| Bonus | Docker Compose on-prem install | Done | `docker-compose.yml` |

## Changing the rules (supervisor)

Sign in as `supervisor` and open **Rule versions**.

1. **Create draft**: pick the first admission date it applies to and give a reason. The draft is a copy of the version in force on that date.
2. **Edit** the numbers: room-rent and ICU limits, cataract sub-limit, age co-pay and its age, non-network co-pay, total co-pay cap, waiting periods, day-care rules. Saving lists what changed, in words (`Starr Senior Care age co-pay 20% -> 25%`).
3. **Preview impact**: every open claim whose version would change, with its decision and payable before and after. Nothing is written.
4. **Publish**: those claims are re-adjudicated at once from what was already read (no OCR, no LLM, no core call). Each claim cites the version and its reason, and each change is in the audit trail. Claims with a final decision never change. New claims pick the version by admission date.
5. **Retire** to undo: its claims go back to the version before it. A published version is never edited.

The two contracted versions (`2026-v1`, `2027-01`) stay in `rules/policies.py`, under code review, and cannot be retired. Officers see every version but cannot change one; the API enforces it (`403`).

Example: a draft from 1 Jan 2027 with the Senior co-pay at 25% and the cap at 40% moves M7C05 (Senior, non-network) from ₹35,000 (20% + 15%, capped at 30%) to ₹30,000 (25% + 15% = 40%). Retiring it puts it back to ₹35,000.

`python -m scripts.check_rule_replay` re-applies the current rules to every stored claim, read-only, and reports any claim that would move. Run it before deploying an engine change.

## Test hook (automated tests)

Enabled with `EVAL_HOOK_ENABLED=true`. The contract is kept exactly as in the brief:

```
POST /api/eval/claims   {"claim_id", "policy_number", "files": ["<url>", ...], "network": true}
  -> 202 {"status_url": "https://<host>/api/eval/claims/<id>"}
GET  <status_url>
  -> {"status": "queued|processing|ready|failed",
      "result": {"decision": "approve|partial|reject|query", "payable_amount",
                 "fields": {"patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed"},
                 "fraud_flags": ["duplicate_bill|impossible_dates|total_mismatch|name_age_mismatch", ...],
                 "claim_type": "inpatient|daycare"}}
```

`claim_type` was added by the M7 change request. `network` from the request decides the 15% non-network co-pay for admissions from 1 Jan 2027.

## Run locally

Prerequisites: Python 3.12, Node 20+, PostgreSQL 14+ (or Docker), Tesseract 5 (included in the Docker image). Without Tesseract every page goes to the LLM, and the source highlight links to the page instead of the exact word box. At least one of `GROQ_API_KEY` / `GEMINI_API_KEY` is needed for pages that OCR cannot read reliably.

```bash
# 1. database (any Postgres works; this one matches the default DATABASE_URL)
docker run -d --name starr-pg -e POSTGRES_USER=starr -e POSTGRES_PASSWORD=starr -e POSTGRES_DB=starr -p 5433:5432 postgres:16-alpine

# 2. backend
cd backend
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                               # set GROQ_API_KEY and/or GEMINI_API_KEY, CORE_PASSWORD=starr-sandbox
uvicorn app.main:app --reload --port 8000          # API + worker; creates tables and demo logins

# 3. frontend (new terminal)
cd Frontend
npm install
npm run dev                                        # http://localhost:5173 (proxies /api to :8000)
```

Load the claims pack and run the evals:

```bash
cd backend
python -m scripts.fetch_dataset          # downloads the claims pack into backend/data/ (git-ignored)
python -m scripts.seed                   # queues all 60 claims (fills the workbench and the duplicate registry)
python -m evals.run_evals                # gold set, full pipeline, writes evals/results/*.md
python -m evals.run_evals --readjudicate # after a rule change: re-run rules on cached extractions (no LLM cost)
python -m evals.run_evals --rescore      # score the claims already processed (e.g. after scripts.seed)
python -m evals.m7.make_cases            # build the 8 change-request cases (already committed under evals/m7/)
python -m evals.run_evals --set m7       # run them through the full pipeline
python -m scripts.retry_degraded         # re-read pages that kept an OCR reading because no LLM quota was left
pytest                                   # unit + end-to-end tests (SQLite, fake LLM and core; no network)
```

### Docker Compose (on-prem install)

```bash
cp backend/.env.example backend/.env     # fill GROQ_API_KEY / GEMINI_API_KEY and CORE_PASSWORD
docker compose up -d --build             # http://localhost:8080
docker compose exec api python -m scripts.fetch_dataset && docker compose exec api python -m scripts.seed
```

### Hosted deployment (Render + Neon)

The root [Dockerfile](Dockerfile) builds the React app and serves it from the API, so there is one container and one URL. [render.yaml](render.yaml) is the Render Blueprint: free web service in Singapore, health check on `/api/ping`, `WORKER_CONCURRENCY=1` for the 512 MB plan. Measured under a 512 MB limit, it uses 96 MB idle and 174 MB at peak while processing a claim. Secrets (`DATABASE_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `CORE_PASSWORD`) are entered in the Render dashboard, never committed. Postgres is on Neon, because Render's free Postgres expires after 30 days. The processed local database was copied over with `pg_dump` / `pg_restore`, so the demo queue did not cost LLM quota to rebuild.

**Staying awake on free tiers.** Render's free service sleeps after 15 minutes without traffic, so a free cron monitor calls `/api/ping` every 10 minutes. If the worker kept polling the jobs table every second, Neon would never suspend, and that would use about 186 of its 100 free compute-hours a month. So the in-process worker has an **idle mode**:
- After `IDLE_AFTER_S` (600 s) with no requests other than `/api/ping`, it polls every `IDLE_POLL_S` (1800 s), pauses the core reconcile job and closes its database connections.
- Any real request (the workbench, an upload, the test hook) wakes it at once.
- `/api/ping` touches neither the database nor the idle timer. It is also Render's health check.

## Configuration

All settings are environment variables; see [backend/.env.example](backend/.env.example) and [Frontend/.env.example](Frontend/.env.example). Secrets (LLM keys, core password, `SECRET_KEY`) are never committed.

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection (`postgresql+psycopg://…`) |
| `GROQ_API_KEY`, `VISION_MODEL`, `TEXT_MODEL` | Primary LLM provider (Groq) and models |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Fallback LLM provider, used when Groq is rate-limited or out of quota |
| `EXTRACTION_MODE` | `ocr_first` (default) or `llm_only` |
| `TESSERACT_CMD` | Path to tesseract if it is not on `PATH` (Windows) |
| `CORE_URL`, `CORE_USERNAME`, `CORE_PASSWORD` | SOAP core |
| `EVAL_HOOK_ENABLED` | Turns on `/api/eval/claims` |
| `RUN_WORKER`, `WORKER_CONCURRENCY` | In-process queue workers |
| `APPROVE_TOLERANCE_PCT` | Max share of the bill deducted (routine non-payables) that is still "approve" |
| `FUTURE_DATE_GRACE_DAYS` | A date more than this many days after today is flagged `impossible_dates` (default 366) |
| `RULESET_OVERRIDE` | Eval replays only: force one rule version (`2026-v1` or `2027-01`); leave empty in production |
| `PUBLIC_BASE_URL` | Absolute base for `status_url` behind a proxy |
| `VITE_API_URL` (frontend) | API base URL when the frontend is hosted separately |

## AI usage log

I built this with Claude Code (Anthropic) as a pair programmer. What it did and what I checked:

| Area | AI assistance | Verification |
|---|---|---|
| Dataset analysis | Rendered sample scans, read the three policy wordings, probed the SOAP sandbox | Recomputed CLM003 (room-rent proportion) and CLM002 by hand against the gold set |
| Rules engine | Drafted `engine.py` from the wording | Unit tests built from gold claims (CLM002, CLM003, CLM013 reproduce exactly); reviewed every clause mapping |
| M7 change request | Drafted the rule versions, engine changes, hospital registry, tests and the 8 eval cases from the client's text | Worked each eval amount by hand (in `make_cases.py`); checked the brief's ₹50,000 → ₹35,000 example in a unit test; snapshotted all 60 queued claims before the change and confirmed none changed |
| OCR-first extraction | Wrote the Tesseract label parser and quality gate after Groq's free quota (100 requests/day) proved too small | Measured on all 60 claims: share of pages OCR can read, and every eval miss traced to its page (see ARCHITECTURE.md, "Eval error analysis") |
| Pipeline, queue, SOAP adapter | Drafted code | Tests against a fake SOAP core for session expiry, `SYSTEM_BUSY` and idempotency; live calls to the sandbox |
| Frontend | Drafted pages and components | TypeScript build; manual walkthrough of each screen against live data |
| Docs | Drafted structure and text | Reviewed against the code |

Runtime AI in the product: a vision LLM (Groq, falling back to Gemini) reads only the pages Tesseract cannot read reliably, and re-reads any OCR-only page before a fraud flag is raised on it; a text LLM classifies only the bill lines or diagnoses that keywords cannot place (validated against the clause list); grounded chat. No amount, deduction, flag or decision is produced by an LLM.
