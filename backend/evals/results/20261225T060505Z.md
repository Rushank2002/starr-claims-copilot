# Eval run: [gold20] rescore 2026-12-25 06:05Z

Claims: 20

| Metric | Value |
|---|---|
| Decision accuracy | 1.0 |
| Payable exact (within Rs 1) | 1.0 |
| Payable within 1% | 1.0 |
| Payable MAE (Rs) | 0.0 |
| Field F1 (micro) | 0.99 |
| Fraud flag precision / recall | 1.0 / 1.0 |
| Cost per claim (Rs, avg) | 0.0134 |

## Field F1

| Field | P | R | F1 |
|---|---|---|---|
| patient_name | 1.0 | 1.0 | 1.0 |
| admission_date | 1.0 | 1.0 | 1.0 |
| discharge_date | 0.95 | 0.95 | 0.95 |
| diagnosis | 1.0 | 1.0 | 1.0 |
| total_billed | 1.0 | 1.0 | 1.0 |

## Latency per step (ms)

| Step | p50 | p90 |
|---|---|---|
| adjudicate | 62.0 | 79.0 |
| classify | 0.0 | 15.0 |
| consolidate | 1047.0 | 1357.0 |
| core_policy | 14985.0 | 24922.0 |
| extract | 10313.0 | 37671.0 |
| fraud | 251.0 | 654.0 |
| ocr | 3110.0 | 4562.0 |
| render | 1344.0 | 5030.0 |
| total | 39032.0 | 51561.0 |
| verify | 22516.0 | 89110.0 |

## Per claim

| Claim | Gold | Got | Gold Rs | Got Rs | Flags expected | Flags got |
|---|---|---|---|---|---|---|
| CLM001 | approve | approve | 51300 | 51300.0 |  |  |
| CLM002 | partial | partial | 29900 | 29900.0 |  |  |
| CLM003 | partial | partial | 83767 | 83767.0 |  |  |
| CLM004 | approve | approve | 35700 | 35700.0 |  |  |
| CLM005 | partial | partial | 33733 | 33733.0 |  |  |
| CLM006 | approve | approve | 84400 | 84400.0 |  |  |
| CLM007 | approve | approve | 83900 | 83900.0 |  |  |
| CLM008 | query | query | 43743 | 43743.0 | total_mismatch | total_mismatch |
| CLM009 | partial | partial | 100080 | 100080.0 |  |  |
| CLM010 | partial | partial | 44145 | 44145.0 |  |  |
| CLM011 | approve | approve | 114500 | 114500.0 |  |  |
| CLM012 | partial | partial | 40000 | 40000.0 |  |  |
| CLM013 | partial | partial | 24000 | 24000.0 |  |  |
| CLM014 | partial | partial | 56080 | 56080.0 |  |  |
| CLM015 | partial | partial | 59845 | 59845.0 |  |  |
| CLM016 | query | query | 40000 | 40000.0 | impossible_dates | impossible_dates |
| CLM017 | approve | approve | 131400 | 131400.0 |  |  |
| CLM018 | partial | partial | 24000 | 24000.0 |  |  |
| CLM019 | partial | partial | 33522 | 33522.0 |  |  |
| CLM020 | partial | partial | 35000 | 35000.0 |  |  |
