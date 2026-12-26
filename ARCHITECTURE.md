# Architecture

Starr Claims Copilot reads a claim's documents, applies the policy, flags fraud signals and hands an officer a recommendation they can verify line by line. The officer decides, and the decision is pushed to the legacy SOAP core.

## System diagram

```mermaid
flowchart LR
    subgraph Intake
        U[Officer upload<br/>multi-file] --> API
        T[Test hook<br/>POST /api/eval/claims] --> API
    end
    API[FastAPI<br/>backend/app/main.py] -->|claim + job rows<br/>one transaction| PG[(PostgreSQL<br/>claims, pages, jobs,<br/>audit, outbox)]
    PG -->|SELECT ... FOR UPDATE<br/>SKIP LOCKED| W[Worker threads<br/>retries + backoff]

    subgraph Pipeline [process_claim job]
        direction TB
        D[download] --> R[render pages<br/>PyMuPDF / Pillow]
        R --> O[OCR word boxes<br/>Tesseract, optional]
        O --> X[classify + extract<br/>OCR parser + quality gate<br/>vision LLM only on escalation]
        X --> C[consolidate<br/>fields + source pages]
        C --> P[policy lookup<br/>SOAP GetPolicy, cached]
        P --> K[classify lines + condition<br/>keywords first, LLM for unknowns]
        K --> E[rules engine<br/>Decimal, no LLM]
        E --> F[fraud signals<br/>deterministic]
        F --> DEC[decision function]
    end
    W --> Pipeline
    DEC --> PG
    PG --> WB[React workbench<br/>queue, claim view,<br/>overrides, metrics]
    WB -->|approve / override| API
    API -->|outbox row + core_push job| PG
    W -->|SubmitClaimDecision<br/>RequestId idempotent| CORE[[Starr core<br/>SOAP/XML]]
    W -->|GetClaimStatus<br/>reconcile every 2 min| CORE
    X -.->|HTTPS, only escalated pages| LLM[(Groq, then Gemini fallback<br/>Qwen 3.8 27B vision,<br/>gpt-oss-120b text)]
```

Two deployable units:
- **backend/**: FastAPI and the worker, in one image (`RUN_WORKER=true`); `python -m app.worker` scales the worker separately.
- **Frontend/**: a static React build (nginx in Compose, or any static host).

PostgreSQL is the only stateful component. It holds the uploaded files and page images too (bytea), so the app is stateless and all claim data lives in one database that can be pinned to an India region.

## Where the LLM is used, and where it is not

| Step | Who decides | Why |
|---|---|---|
| Page type and field reading | **Tesseract OCR + label parser first**; vision LLM only for pages that fail the quality gate | Printed templates do not need an LLM. The gate escalates a page to the LLM if: confidence is low, the page has Hindi or handwriting, a required field is missing, a date or policy number looks misread, the patient name has stray characters, or the bill lines don't add up **exactly** to the printed total. The LLM is told to copy, never to fix, so tampering stays visible. **Before any fraud flag is raised on an OCR-only page, the LLM re-reads that page.** |
| Which LLM answers | Provider chain: Groq (Qwen 3.8 27B vision, gpt-oss-120b text), then Gemini | A per-minute limit is waited out; a daily quota, an auth error or a wait over 20 s puts the provider on cooldown and the call moves on. Every page records which extractor and provider read it. |
| Mapping a bill line to a policy category | Keywords first; LLM only for lines no keyword matches | "Diet charges for attendant" must never hit a payable rule by accident. LLM answers are accepted only with a category from a closed list **and** a clause that exists in the wording, with a quote that matches the clause text. |
| Waiting-period condition (accident? cataract? hernia?) | Keywords first; LLM only when keywords find nothing | Same validation as above. |
| Room-rent cap, proportional deduction, sub-limits, co-pay, sum-insured cap, waiting periods | **Rules engine only** ([engine.py](backend/app/rules/engine.py)) | Money must be reproducible and explainable. Decimal maths; a proportionally reduced line is rounded to the rupee (half up), as the gold set does; the claim total is rounded to the rupee at the end. |
| Claim type (inpatient / day-care) and network co-pay (M7) | **Rules engine only** | Day-care is decided by two facts the rules can check: the discharge summary says "day care", or admission and discharge share a date. Network status comes from the claim, the hospital registry or the officer, never from a model. |
| Fraud signals | **Deterministic code only** ([signals.py](backend/app/fraud/signals.py)) | Each flag carries evidence (page, values, other claim). |
| approve / partial / reject / query | **Pure function** `decide()` | Thresholds are business settings (`APPROVE_TOLERANCE_PCT`), not prompts. |
| Explaining a claim to an officer | Chat (bonus), grounded on one claim | Must cite `[page N]` / `[clause X.Y]`. It cannot change any number. |

## Rule versions and the change request (M7)

Starr's change applies to admissions on or after 1 Jan 2027. The engine therefore holds **two rulesets** ([policies.py](backend/app/rules/policies.py)) and picks one from the claim's **admission date**:

| | `2026-v1` (admitted before 1 Jan 2027) | `2027-01` (admitted from 1 Jan 2027) |
|---|---|---|
| Claim types | inpatient only | inpatient, **day-care** (summary says "day care", or same-day admission and discharge) |
| Room-rent cap 4.1 / proportion 4.2 | always | not for day-care (endorsement E1) |
| Co-pay | age co-pay 6.1 | age co-pay + **15% non-network** (E2), total capped at **30%** |
| Network unknown | irrelevant | blocker → query until an officer sets it |

The ruleset also limits which claims the new rules can affect:
- **A claim keeps the rules it was admitted under.** The version follows the admission date, not the processing date. So a claim in the queue, a retry, a re-adjudication after an officer edit, or a re-run of the evals all give the same answer as before. All 60 queued claims were snapshotted, re-run on the new code and compared: 0 changed.
- **Every result records its version.** `adjudication.ruleset` is stored with the result, shown in the claim header, and written to the audit log. An officer or auditor can always tell which rules produced a number.
- **No migration risk.** Existing tables are unchanged. The one new table (`hospitals`) is created on start-up.
- **Endorsements are cited like clauses.** E1 and E2 quote the client's approved text, so a day-care line or a non-network co-pay step carries its source like any other line.
- **Network status:** the claim's own value comes first (test hook / upload / officer), then the hospital registry, otherwise unknown. When an officer sets it, the claim is re-adjudicated on its cached extraction (no LLM call). The change is audited and can be remembered for the hospital, so its next claims need no input.

## How an officer can trust a number

1. **Every bill line** has a payable amount, a clause, a one-sentence reason and a link to the page it came from (highlighted when OCR found the word box).
2. **A waterfall** shows the claim from billed to payable: line rules → sub-limit 4.3 → co-pay 6.1 → sum-insured cap. Each step names its clause.
3. **Every cited clause is quoted** from the policy wording the officer can open.
4. **Every claim field** shows which documents it was read from, and flags documents that disagree.
5. The same inputs always give the same output, and the evals check it against the gold set.

## Data model

```mermaid
erDiagram
    CLAIMS ||--o{ DOCUMENTS : has
    CLAIMS ||--o{ PAGES : has
    DOCUMENTS ||--o{ PAGES : rendered_into
    CLAIMS ||--o{ CORE_SUBMISSIONS : pushes
    CLAIMS ||--o{ AUDIT_LOG : records
    JOBS }o--|| CLAIMS : "payload.claim_pk"

    CLAIMS {
        string id PK "uuid hex"
        string claim_id "insurer number, not unique"
        string policy_number
        string claim_type "inpatient|daycare (set by the rules)"
        bool network
        string status "queued|processing|ready|failed"
        string stage
        int progress
        json fields "value + sources per field, line items, bills"
        json policy "GetPolicy snapshot"
        json adjudication "lines, steps, citations, reasons"
        json fraud_flags "code, detail, evidence"
        string auto_decision
        numeric auto_payable
        string final_decision
        numeric final_payable
        string final_by
        float cost_inr
        json timings "ms per step"
    }
    DOCUMENTS { string id PK
        bytes data
        string sha256
        string source_url }
    PAGES { string id PK
        int seq
        bytes image "normalised JPEG"
        string phash
        string doc_type
        json extraction
        json ocr_words
        string duplicate_of }
    JOBS { int id PK
        string kind "process_claim|core_push|core_reconcile"
        string status
        int attempts
        datetime run_at
        datetime locked_at }
    CORE_SUBMISSIONS { int id PK
        string request_id UK "idempotency key"
        string decision
        numeric payable_amount
        string status "pending|sent|failed|superseded"
        string reference_number }
    AUDIT_LOG { int id PK
        datetime at
        string actor
        string actor_type "system|human"
        string action
        json details }
    POLICY_CACHE { string policy_number PK
        json data }
    HOSPITALS { string name_key PK
        string name
        bool network "M7: in Starr's network?"
        string updated_by }
    EVAL_RUNS { int id PK
        json metrics
        json per_claim }
```

JSON columns hold the extraction and adjudication outputs. Their shape changed several times during the week (and the client changes scope mid-week), and these are read whole by the claim view, never queried field by field. Columns that the queue filters or sorts on are real columns.

## Async pipeline and robustness

- **Queue**: a `jobs` table, polled by worker threads with `FOR UPDATE SKIP LOCKED`. Creating the claim and enqueuing its job happen in one transaction, so a claim is never accepted without being queued.
- **Retries**: up to 4 attempts with backoff (5 s, 20 s, 80 s). A job locked for longer than 5 minutes (worker died) is picked up again.
- **Idempotent stages**: pages already rendered or extracted are skipped on retry, so a retry does not pay for the LLM twice. URLs already downloaded are not fetched again.
- **Graceful degradation**:
  - If the LLM fails on a page and OCR is available, the page falls back to OCR-regex extraction.
  - If every LLM provider is out of quota, an escalated page keeps its OCR reading, marked `degraded` and shown to the officer as a quality note. `python -m scripts.retry_degraded` re-reads only those pages once quota is back.
  - If the core is down on the last attempt, the ID-card plan and sum insured are used and the claim is forced to `query` with a blocker.
- **Progress**: `stage` and `progress` on the claim, polled by the UI and returned by the status URL.
- **Parallelism**: the pages of one claim are extracted 3 at a time. Claims run in parallel across worker threads.
- **Bad input**: a non-retryable download error (404, wrong file type) fails the claim at once with a reason.
- **SSRF guard**: the eval hook only fetches public http(s) hosts.

## Core adapter (M6)

[soap.py](backend/app/core/soap.py) and [tasks.py](backend/app/core/tasks.py):

- **Session**: the token is reused and refreshed *before* the server limits (270 s, 23 calls, against the server's 300 s / 25 calls). If the server still says `SESSION_EXPIRED`, the adapter logs in again and retries once.
- **Retries**: `SYSTEM_BUSY`, timeouts and 5xx are retried with exponential backoff. `POLICY_NOT_FOUND` and `INVALID_REQUEST` are not.
- **Idempotency**: decisions go through an **outbox** (`core_submissions`). The `RequestId` is a hash of (claim, decision, amount, version), so re-sending after a lost response returns the core's first result instead of a duplicate payment instruction. A changed decision gets a new version, and the older pending row is marked superseded.
- **Reconciliation**: a scheduled job calls `GetClaimStatus` for sent submissions. If the core has no decision for something we recorded as sent, it re-pushes with the same `RequestId`. If the core's amount differs, it logs the drift. The sandbox is shared with other candidates, so drift actually happens there.
- **Calls are serialised** per process (one session, one lock). Policy records are cached for 6 hours, because each call costs 2–6 s.

## Fraud and quality signals (M4)

| Flag | Rule |
|---|---|
| `duplicate_bill` | Same bill number already in an **earlier** claim (the original stays clean, the resubmission is flagged); or same patient + admission date + total; or two bills in one claim with different numbers but identical amounts. Claims with the same claim number (resubmissions) are excluded. Matched on **content, not image similarity**: measured on this dataset, two different bills on one hospital template are closer in pHash (distance 2) than a re-photo of the same bill (6), so an image rule flagged every claim. |
| `impossible_dates` | Discharge before admission on any document; a date that is not on the calendar; a date more than `FUTURE_DATE_GRACE_DAYS` (366) after today; bill dated before admission. (The grace exists because claims for the 2027 policy year are filed before 1 Jan 2027: flagging any future date sent every M7 claim to query.) |
| `total_mismatch` | A bill's printed TOTAL differs from the sum of its lines by more than ₹1. |
| `name_age_mismatch` | Any document's name differs from the policy holder (token-sorted similarity < 0.85); a document's age differs by more than 1 year from the age computed from the policy DOB at admission; ID-card DOB differs from the policy. |

Any flag sends the claim to `query`. The payable amount is still computed, so the officer sees what would be paid.

Inside one claim, a byte-identical page is analysed once, and a bill whose number appears twice (scan + photo of the same sheet) is counted once. Both are noted as quality issues, not fraud. `total_billed` is the sum of the bill's lines; a printed TOTAL that disagrees raises `total_mismatch`.

## Eval results and error analysis

Gold set of 20 claims, full pipeline. Report: [backend/evals/results/latest.md](backend/evals/results/latest.md).

| Metric | Result |
|---|---|
| Decision accuracy | 20 / 20 |
| Payable exact to the rupee | 20 / 20 (MAE ₹0) |
| Field F1 | 0.99 (only miss: CLM016 discharge date, which is not printed on any document) |
| Fraud flags | precision 1.0, recall 1.0 |
| Pages read without an LLM (all 60 claims) | 77% (210 of 274) |

The first full run with OCR-first got 18/20 decisions, 17/20 exact amounts and 2 false fraud flags. Each miss was traced to its page and fixed in code, not by tuning to the answer:

| Miss | Root cause | Fix |
|---|---|---|
| CLM002 → false `name_age_mismatch` | A speck read as "2" (OCR confidence 27%) next to the real age "41" | Tokens of 1–2 characters under 50% confidence are dropped from the OCR text |
| CLM011 → false `name_age_mismatch` | Name read as `$' hobha Kulkarni` | Names with stray characters fail the quality gate, so the LLM reads that page |
| CLM019 off by ₹1 | "21,600.00" read as "21,600.60" at 94% confidence; the gate tolerated ₹1 | Bill lines must equal the printed total exactly, otherwise the LLM reads the page |
| CLM010, CLM015 off by ₹1 | We rounded the claim once at the end; the gold set rounds each proportionally reduced line | Lines reduced under 4.1 / 4.2 are rounded to the rupee |
| CLM004 → false `duplicate_bill` | CLM032 resubmits CLM004's bill, and the check ran both ways | Only earlier submissions count; CLM032 is flagged, CLM004 is not |
| Names "Anita lyer", diagnoses "Pneumonia (j18.3)" | OCR l/I confusion; ICD codes with misread letters | Title-case name repair; ICD stripper accepts OCR variants |

The lesson that shaped the design: a confident OCR misread looks exactly like tampering. That is why the gate requires exact sums, and why any fraud flag that rests on an OCR-only page triggers an LLM re-read of that page before it is raised.

## Trade-offs

| Choice | Alternative | Why |
|---|---|---|
| Postgres job table | Celery + Redis / SQS | One less system inside the insurer's network. Transactional enqueue. Easily enough for 40k claims/month (~1 per minute). |
| Files in Postgres | S3 / object storage | Simple and stateless for the pilot; one India-region store to secure. At production volume (40k claims × ~5 MB) move to S3 ap-south-1 with SSE-KMS; the `Document.data` column becomes a key. |
| OCR first, LLM on escalation | Vision LLM on every page | Free-tier quotas (Groq: 100 requests/day) cannot carry 40k claims/month or even the 60-claim pack; OCR is free, local (good for residency) and exact on printed templates. Cost: handwriting and odd layouts still need the LLM, and the gate must be conservative. |
| One vision call per escalated page (classify + extract) | Separate classifier, then extractor | Half the calls and cost. The model sees the whole page for both tasks. |
| Open-weights models (Qwen, gpt-oss) on Groq | GPT-4o / Claude / Gemini | Fast and cheap. Model names are env vars, and the client speaks the OpenAI-compatible API, so swapping in a model hosted in India (Bedrock Mumbai, Azure Central India, or self-hosted) is a config change. |
| Keywords before LLM for classification | LLM for everything | Free, instant and auditable; the LLM only handles the long tail. |
| JSON columns for outputs | Normalised tables | Scope changes mid-week; the claim view reads whole documents. |
| Threads, not asyncio, in the worker | async everywhere | The SOAP, LLM and DB clients are simple sync code; this is I/O-bound, and threads are easy to reason about in the walkthrough. |
| Rule versions by admission date | One rule set switched on at a deploy date | The client defined the change by admission date. A deploy-date switch would silently re-price claims already in the queue, and make results depend on when a job happened to run. |
| Approve threshold (`APPROVE_TOLERANCE_PCT=5`) | Strict "approve only if payable == billed" | The gold set labels claims with only small routine non-payables (≤1.6%) as approve, and ≥9% deductions as partial. Made a visible business setting. |

## Repository layout

```
backend/
  app/
    main.py            FastAPI app, lifespan starts the worker
    config.py          all settings from env
    models.py          SQLAlchemy models (data model above)
    jobqueue.py        Postgres queue (SKIP LOCKED, retries, backoff)
    worker.py          worker threads + reconcile scheduler
    audit.py           append-only audit helper
    auth.py            officer logins (PBKDF2 + HMAC tokens)
    pipeline/          intake, render, ocr, llm, extract, consolidate, orchestrator
    rules/             policies (wording + rule versions as data), classify, engine (deterministic), network (M7)
    fraud/signals.py   fraud and quality signals
    core/              SOAP adapter, outbox push, reconcile
    routers/           claims (workbench), eval_hook, metrics, chat, auth
  evals/               scoring.py, run_evals.py, gold_set_20.json, results/, m7/ (change-request cases)
  scripts/             fetch_dataset.py, seed.py, retry_degraded.py
  tests/               engine, M7 rules, SOAP adapter, pipeline end-to-end, OCR parser + LLM fallback, scoring
Frontend/              React + Vite + TypeScript workbench
docs/                  discovery, rollout plan, data residency
docker-compose.yml     on-prem install
```
