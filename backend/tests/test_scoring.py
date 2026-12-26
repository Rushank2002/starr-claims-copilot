from evals.scoring import expected_flags, field_match, score


def test_field_normalisation():
    assert field_match("diagnosis", "Dengue fever (A90)", "Dengue fever")
    assert field_match("patient_name", "venkat  pillai", "Venkat Pillai")
    assert field_match("total_billed", 139300.0, 139300)
    assert not field_match("admission_date", "2026-11-20", "2026-11-21")


def test_expected_flags_from_gold_reason():
    assert expected_flags({"reason": "Bill total does not match its line items (clause 7.4)"}) == {"total_mismatch"}
    assert expected_flags({"reason": "Discharge date before admission date on documents (clause 7.4)"}) == {"impossible_dates"}
    assert expected_flags({"reason": "Payable as per policy"}) == set()


def test_score_shape():
    gold = [{"claim_id": "C1", "decision": "approve", "payable_amount": 100, "reason": "ok", "patient_name": "A B",
             "admission_date": "2026-01-01", "discharge_date": "2026-01-02", "diagnosis": "X", "total_billed": 100}]
    preds = {"C1": {"decision": "approve", "payable_amount": 100, "fraud_flags": [],
                    "fields": {"patient_name": "A B", "admission_date": "2026-01-01", "discharge_date": "2026-01-02",
                               "diagnosis": "X", "total_billed": 100}}}
    m, rows = score(gold, preds)
    assert m["decision_accuracy"] == 1 and m["field_f1_micro"]["f1"] == 1 and m["payable_exact_rate"] == 1
