# Discovery, rollout plan and data residency (M1)

## 1. What we learned in discovery

**The problem.** Starr Health handles 40,000 claims a month, about 1,800 per working day. Each claim is 10–40 pages: bills, discharge summary, prescriptions, lab reports and an ID. A claims officer reads all of it, applies the policy (room-rent cap and proportional deduction, waiting periods, co-pay, sub-limits, non-payables), checks for fraud and decides. Turnaround is **4 days**, and the regulator wants it faster.

**Where the time goes.** Officers spend most of their time *finding and re-typing* data and *doing arithmetic*, not judging. The proportional deduction alone touches 5–6 bill lines and is a common source of errors and disputes.

**Constraints we design around:**

| Constraint | Design response |
|---|---|
| Core is a legacy SOAP service, 2–6 s per call, sessions expire after 5 min / 25 calls | Adapter with session refresh, retries, idempotent outbox, reconciliation; policy cache |
| Data must stay in India | See section 5 |
| Client will change scope mid-week | Policy rules are data, claim types are pluggable, outputs stored as JSON, evals rerun cheaply on cached extractions (`--readjudicate`) |
| Officers stay accountable for decisions (and IRDAI expects human oversight) | The copilot *recommends*; only an officer's decision goes to the core. Overrides need a reason and are audited. |
| Mixed documents: scans, phone photos, handwriting, Hindi, duplicates, tampering | Vision model per page, perceptual-hash dedupe, deterministic fraud checks with evidence |

**Questions for the client before go-live** (assumptions in brackets are what the pilot build uses):

1. Is the core's `Age` field authoritative, or DOB at admission? [DOB at admission, from the core.]
2. Is a claim with only routine non-payables (admission kit, toiletries) recorded as *approve* or *partial*? [Approve when deductions are ≤ 5% of the bill and there is no limit-based deduction; the gold set behaves this way. It is a setting.]
3. Cataract sub-limit: per eye; do bilateral claims arrive as one claim? [Per eye; "bilateral" doubles the cap.]
4. Should a claim with fraud signals still carry a computed payable when sent to `query`? [Yes, so the investigator sees the exposure.]
5. Who may override above what amount? (Delegation of authority matrix.) [Any officer in the pilot; the supervisor role exists for a limit.]
6. Sum insured consumed by earlier claims this policy year: is it available from the core? [Not in the sandbox API; we cap at the full sum insured and note it.]

## 2. Architecture in one paragraph

Documents arrive (upload or API) and are queued in Postgres. A worker renders each page and has a vision model classify it and extract fields. It merges the fields with links to their source pages, fetches the member's policy from the SOAP core, then runs a **deterministic rules engine** that pays each line with a reason and a clause. Deterministic **fraud checks** follow, and a pure decision function. The officer sees the recommendation next to the source pages, accepts or overrides it (with a reason), and the decision is pushed to the core through an idempotent outbox. Every automated and human step is in the audit log. See [ARCHITECTURE.md](../ARCHITECTURE.md).

## 3. Pilot plan: 5 officers, 4 weeks

| Week | What happens | Exit criteria |
|---|---|---|
| 0 (setup) | Deploy in Starr's India region (VPC, SSO, core connectivity from the private subnet). Run the gold set and 200 historical decided claims through the copilot in **shadow mode** (no officer sees it). | Payable exact-match ≥ 85% and decision accuracy ≥ 90% on historical claims; no P1 security findings |
| 1 | 5 officers (mix of senior and junior, 2 from the fraud desk) use the workbench on **a share of their normal queue**: cashless in-patient claims under ₹2 lakh. Copilot recommendation shown; officer decides as today. Daily 15-minute feedback huddle. | Officers can complete a claim end-to-end in the workbench |
| 2 | Same officers, full in-patient queue. Overrides reviewed daily by the claims head; recurring override reasons become rule fixes or new evals. | Override rate trending down; no regulatory complaints traced to the copilot |
| 3 | A/B: the 5 pilot officers against 5 matched officers on the old process. Decision push to core switched on for the pilot group. | Success metrics below |
| 4 | Go / no-go with the claims head, compliance and IT security. Plan for 50 officers. | Signed off |

**Not in the pilot:** reimbursement claims above ₹5 lakh, claims with a pending legal or investigation flag, and any auto-approval without an officer.

**Training:** a 45-minute walkthrough: queue, source highlights, how to read the waterfall, when and how to override. The 1-page guide is the "How an officer can trust a number" section of ARCHITECTURE.md.

## 4. Success metrics

| Metric | Baseline | Pilot target | How measured |
|---|---|---|---|
| Turnaround (documents received → decision) | 4 days | **< 1 day** median | `received_to_decision_hours` on Metrics page |
| Officer handling time per claim | ~45 min (to confirm in discovery) | **< 15 min** | `ready_to_decision_minutes` |
| Payable amount accuracy vs final officer decision | n/a | ≥ 90% within ₹1 | override rate + amount delta in audit |
| Decision accuracy on gold set | n/a | ≥ 90% | `python -m evals.run_evals` |
| Field extraction F1 | n/a | ≥ 0.95 | evals |
| Override rate | n/a | < 15% by week 3, every override with a reason | audit `officer_override` |
| Fraud signals: precision / recall on planted and known cases | n/a | recall ≥ 90%, precision ≥ 70% | evals + fraud desk review |
| Cost per claim (LLM) | n/a | < ₹2 | `cost_inr` per claim |
| Core push success | n/a | 100% reconciled within 1 hour | outbox status, reconcile job |
| Officer satisfaction | n/a | ≥ 4/5 | weekly pulse |

## 5. Risks and mitigations

| Risk | Likelihood / impact | Mitigation |
|---|---|---|
| Model misreads an amount (handwriting, poor photo) | Medium / High | The model copies, never computes; totals are cross-checked against line items; every number links to its page; officer confirms. Low-confidence pages are noted. |
| Model "fixes" a tampered document | Medium / High | Prompt forbids correction; fraud checks are deterministic code on the extracted values; images compared by pHash across claims |
| Over-trust: officers rubber-stamp | Medium / High | Overrides are cheap and expected; daily review of accepted-but-wrong cases; flagged claims sort to the top; claims head sees acceptance time per officer |
| Policy rule misinterpreted | Low / High | Rules are written from the wording with clause citations, unit-tested against gold claims, and reviewed with the product team; changes go through CHANGELOG + evals |
| Core outage or slowness | High / Medium | Retries, session handling, outbox; claims keep flowing and decisions queue until the core recovers |
| Duplicate payment through retry | Low / Very high | RequestId idempotency + reconciliation |
| PII leakage | Low / Very high | Data residency below; no PII in logs; LLM provider with zero-retention terms; access by SSO role |
| LLM provider outage / rate limits | Medium / Medium | Retries honour 429; OCR fallback path; model is a config switch |
| Scope change mid-pilot (new claim type, new co-pay) | Certain / Medium | Rules as data; claim types pluggable; `--readjudicate` re-scores the gold set on cached extractions in minutes |
| Regulatory: automated decisions | Medium / High | Human-in-the-loop by design; full audit trail of model version, inputs and the deciding officer |

## 6. Data residency approach

**Principle:** claim documents and personal health data are stored and processed in India. Anything that leaves the India boundary is listed, minimised and contractually covered.

| Data | Where it lives in production | Notes |
|---|---|---|
| Uploaded documents, page images, extractions, decisions, audit | PostgreSQL (and object storage at scale) in **AWS ap-south-1 Mumbai** (or Azure Central India), encrypted at rest (KMS), private subnet | The only stateful store. Backups stay in-region (ap-south-2 Hyderabad for DR). |
| Application and worker | Same region, private subnets; only the workbench is behind the insurer's SSO / VPN | No public endpoint except the test hook, which is disabled in production (`EVAL_HOOK_ENABLED=false`) |
| LLM inference | **Production: a model served in India.** Options, in order: (1) open-weights model self-hosted on GPUs in ap-south-1 (the same open-weights Qwen and gpt-oss models used in the pilot, so prompts carry over); (2) a managed model offered in the Mumbai region (Bedrock / Azure OpenAI Central India). | The LLM client is OpenAI-compatible and the model is an env var, so moving providers is configuration, not code. |
| LLM inference in this build | Groq (US) | **Synthetic data only.** Called out as the main gap between this demo and production. Groq is used for speed and cost while the residency-compliant endpoint is provisioned. |
| OCR | Tesseract inside the container | Never leaves the host. It is also the fallback extractor, so the system keeps working with no external model at all. |
| Core system | Insurer's own data centre | Reached from the private subnet over the insurer's network |
| Logs and metrics | In-region log store; logs carry claim ids, not names or diagnoses | |

The Docker Compose install (`docker compose up`) runs the whole stack on one on-prem host for insurers who will not use a public cloud.
