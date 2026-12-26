# Eval run: [m7] full 2026-12-25 06:05Z

Claims: 8

| Metric | Value |
|---|---|
| Decision accuracy | 1.0 |
| Payable exact (within Rs 1) | 1.0 |
| Payable within 1% | 1.0 |
| Payable MAE (Rs) | 0.0 |
| Field F1 (micro) | 1.0 |
| Fraud flag precision / recall | None / None |
| Cost per claim (Rs, avg) | 0.0 |
| Claim type accuracy | 1.0 |

## Field F1

| Field | P | R | F1 |
|---|---|---|---|
| patient_name | 1.0 | 1.0 | 1.0 |
| admission_date | 1.0 | 1.0 | 1.0 |
| discharge_date | 1.0 | 1.0 | 1.0 |
| diagnosis | 1.0 | 1.0 | 1.0 |
| total_billed | 1.0 | 1.0 | 1.0 |

## Latency per step (ms)

| Step | p50 | p90 |
|---|---|---|
| adjudicate | 16.0 | 16.0 |
| classify | 0.0 | 0.0 |
| consolidate | 79.0 | 125.0 |
| core_policy | 0.0 | 16.0 |
| extract | 0.0 | 0.0 |
| fraud | 172.0 | 203.0 |
| ocr | 2188.0 | 2296.0 |
| render | 312.0 | 985.0 |
| total | 1766.0 | 2297.0 |

## Per claim

| Claim | Gold | Got | Gold Rs | Got Rs | Flags expected | Flags got | Type gold | Type got |
|---|---|---|---|---|---|---|---|---|
| M7C01 | partial | partial | 23360 | 23360.0 |  |  | daycare | daycare |
| M7C02 | approve | approve | 29000 | 29000.0 |  |  | daycare | daycare |
| M7C03 | partial | partial | 40375 | 40375.0 |  |  | inpatient | inpatient |
| M7C04 | partial | partial | 32900 | 32900.0 |  |  | daycare | daycare |
| M7C05 | partial | partial | 35000 | 35000.0 |  |  | inpatient | inpatient |
| M7C06 | partial | partial | 28500 | 28500.0 |  |  | daycare | daycare |
| M7C07 | partial | partial | 20142 | 20142.0 |  |  | inpatient | inpatient |
| M7C08 | reject | reject | 0 | 0.0 |  |  | daycare | daycare |
