"""Rules engine tests built from real gold-set claims (bill lines transcribed from the scans)."""
from datetime import date
from decimal import Decimal

from app.rules.classify import classify_condition_keywords, classify_item_keywords
from app.rules.engine import Inputs, adjudicate, decide


def items(rows):
    out = []
    for i, (desc, amt) in enumerate(rows):
        c = classify_item_keywords(desc)
        assert c, f"keyword classifier missed {desc!r}"
        out.append({"id": str(i), "description": desc, "amount": amt, **c})
    return out


def run(plan, si, rows, room, dx, *, start=date(2020, 1, 1), dob=date(1976, 4, 23), adm=date(2026, 11, 21),
        dis=date(2026, 11, 27), total=None, proc=None):
    inp = Inputs(
        plan=plan, sum_insured=Decimal(si), first_policy_start=start, dob=dob, member_age=None,
        admission=adm, discharge=dis, room=room, line_items=items(rows),
        condition=classify_condition_keywords(dx, proc), diagnosis=dx, procedure=proc,
        total_billed=Decimal(total) if total else None,
    )
    return adjudicate(inp)


CLM003 = [("Room rent", 108000), ("Nursing charges", 4800), ("Doctor visit charges", 7200), ("Pharmacy", 11100),
          ("Diagnostics", 4800), ("Consumables", 1200), ("Admission kit", 1200), ("Cosmetic charges", 400),
          ("Attendant charges", 600)]


def test_clm003_room_rent_proportionate_deduction():
    r = run("SMART", 1_000_000, CLM003, {"type": "normal", "rate_per_day": 18000, "days": 6}, "Dengue fever")
    assert r.payable == Decimal("83767")  # gold
    assert {"4.1", "4.2", "5.1"} <= set(r.citations)
    assert all(l["reason"] for l in r.lines)
    decision, _ = decide(r, [], [], 5.0)
    assert decision == "partial"


def test_clm002_icu_within_limit_only_non_payables():
    rows = [("Room rent", 10800), ("Nursing charges", 1600), ("Doctor visit charges", 2400), ("Pharmacy", 4500),
            ("Diagnostics", 7000), ("Consumables", 3600), ("Toiletries", 1200), ("Diet charges for attendant", 1200),
            ("Attendant charges", 600)]
    r = run("SMART", 300_000, rows, {"type": "icu", "rate_per_day": 5400, "days": 2}, "Pneumonia",
            dob=date(1985, 12, 10), adm=date(2026, 10, 2), dis=date(2026, 10, 4))
    assert r.payable == Decimal("29900")
    assert decide(r, [], [], 5.0)[0] == "partial"  # 9% deducted


def test_cataract_sublimit_then_senior_copay():
    rows = [("Room rent", 18000), ("Surgeon fees", 45000), ("OT charges", 12000), ("Implants", 32000)]
    r = run("SENIOR", 300_000, rows, {"type": "normal", "rate_per_day": 18000, "days": 1}, "Cataract",
            start=date(2024, 5, 18), dob=date(1951, 2, 22), adm=date(2026, 11, 15), dis=date(2026, 11, 16))
    assert r.payable == Decimal("24000")  # 30,000 sub-limit, then 20% co-pay (gold CLM013)
    assert [s["clause"] for s in r.steps if s["clause"]] == ["4.3", "6.1"]


def test_specific_waiting_period_rejects():
    rows = [("Surgeon fees", 30000)]
    r = run("SMART", 500_000, rows, None, "Cataract", start=date(2025, 6, 1), adm=date(2026, 11, 1), dis=date(2026, 11, 2))
    assert not r.eligible and r.payable == 0
    assert decide(r, [], [], 5.0)[0] == "reject"
    assert "3.2" in r.citations


def test_initial_waiting_period_does_not_apply_to_accidents():
    rows = [("Surgeon fees", 30000)]
    r = run("FAMILY", 500_000, rows, None, "Fracture of radius", start=date(2026, 11, 1), adm=date(2026, 11, 10), dis=date(2026, 11, 12))
    assert r.eligible
    r2 = run("FAMILY", 500_000, rows, None, "Typhoid fever", start=date(2026, 11, 1), adm=date(2026, 11, 10), dis=date(2026, 11, 12))
    assert not r2.eligible and "3.1" in r2.citations


def test_smart_copay_only_from_61():
    rows = [("Pharmacy", 10000)]
    young = run("SMART", 500_000, rows, None, "Pneumonia", dob=date(1970, 1, 1))
    old = run("SMART", 500_000, rows, None, "Pneumonia", dob=date(1960, 1, 1))
    assert young.payable == 10000 and old.payable == 9000


def test_small_routine_deduction_is_approve_and_fraud_is_query():
    rows = [("Pharmacy", 50000), ("Admission kit", 650)]
    r = run("FAMILY", 500_000, rows, None, "Dengue fever")
    assert decide(r, [], [], 5.0)[0] == "approve"
    assert decide(r, [{"code": "total_mismatch", "detail": "x"}], [], 5.0)[0] == "query"


def test_non_payable_checked_before_payable_keywords():
    assert classify_item_keywords("Diet charges for attendant")["category"] == "non_payable"
    assert classify_item_keywords("Gloves (consumables)")["category"] == "non_payable"
    assert classify_item_keywords("Standard room charges")["category"] == "room_rent"


def test_llm_item_answers_are_validated(monkeypatch):
    from app.pipeline import llm
    from app.rules import classify

    answers = {"items": [
        {"description": "Ambulance", "category": "non_payable", "clause": "2.1"},        # category/clause disagree
        {"description": "Physiotherapy", "category": "non_payable", "clause": "5.1"},    # not on the 5.1 list
        {"description": "Bed side charges", "category": "room_rent", "clause": "4.1"},   # consistent
        {"description": "Mystery", "category": "made_up", "clause": "4.1"},               # unknown category
    ]}
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: answers)
    got = classify.classify_items_llm(["Ambulance", "Physiotherapy", "Bed side charges", "Mystery"], "SMART", llm.Usage())
    assert set(got) == {"Bed side charges"}
