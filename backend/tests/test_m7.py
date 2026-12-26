"""M7 change request: day-care claims and the non-network co-pay, by admission date (cut-off 1 Jan 2027)."""
from datetime import date
from decimal import Decimal

from app.rules.classify import classify_condition_keywords, classify_item_keywords
from app.rules.engine import Inputs, adjudicate, decide
from app.rules.policies import RULESET_2027, RULESET_LEGACY, ruleset_for


def items(rows):
    out = []
    for i, (desc, amt) in enumerate(rows):
        c = classify_item_keywords(desc)
        assert c, f"keyword classifier missed {desc!r}"
        out.append({"id": str(i), "description": desc, "amount": amt, **c})
    return out


def run(plan, si, rows, *, adm, dis, network=True, daycare_text=False, room=None, dx="Dengue fever", proc=None,
        dob=date(1976, 4, 23), start=date(2020, 1, 1)):
    return adjudicate(Inputs(
        plan=plan, sum_insured=Decimal(si), first_policy_start=start, dob=dob, member_age=None,
        admission=adm, discharge=dis, room=room, line_items=items(rows),
        condition=classify_condition_keywords(dx, proc), diagnosis=dx, procedure=proc,
        network=network, daycare_text=daycare_text,
    ))


# ------------------------------------------------------------------ rule version by admission date

def test_cutoff_is_by_admission_date():
    assert ruleset_for(date(2026, 12, 31)) == RULESET_LEGACY
    assert ruleset_for(date(2027, 1, 1)) == RULESET_2027
    assert ruleset_for(None) == RULESET_LEGACY


ROWS_DC = [("Day care bed charges", 6000), ("Surgeon fees", 9000), ("OT charges", 5000), ("Implants", 8000),
           ("Pharmacy", 1200), ("Documentation charges", 300)]


def test_same_day_admission_before_cutoff_keeps_old_rules():
    # 31 Dec 2026, same day, says day care, non-network: legacy rules -> inpatient, room cap, no 15% co-pay
    r = run("SMART", 500_000, ROWS_DC, adm=date(2026, 12, 31), dis=date(2026, 12, 31), network=False,
            daycare_text=True)
    assert r.ruleset == RULESET_LEGACY and r.claim_type == "inpatient"
    assert r.params["copay_pct"] == 0
    assert "E1" not in r.citations and "E2" not in r.citations
    # room 6,000/day vs 1% of 5 lakh = 5,000 -> proportion 5/6 on room, surgeon, OT
    assert r.payable == Decimal(5000 + 7500 + 4167 + 8000 + 1200)


# ------------------------------------------------------------------ day-care

def test_daycare_by_same_date_has_no_room_cap():
    rows = [("Room rent", 15000), ("Nursing charges", 2000), ("Doctor visit charges", 3000), ("Pharmacy", 4000),
            ("Diagnostics", 3500), ("Consumables", 1500), ("Attendant charges", 500)]
    r = run("FAMILY", 1_000_000, rows, adm=date(2027, 1, 8), dis=date(2027, 1, 8), dx="Chronic kidney disease",
            proc="Haemodialysis")
    assert r.claim_type == "daycare" and r.ruleset == RULESET_2027
    assert r.payable == Decimal(29000)  # only the 5.1 attendant charge is deducted
    assert "E1" in r.citations and "4.1" not in r.citations
    decision, reasons = decide(r, [], [], 5.0)
    assert decision == "approve"
    assert reasons[0].startswith("Day-care claim")  # claim type in the decision reason


def test_daycare_by_discharge_text_across_midnight():
    r = run("FAMILY", 1_000_000, [("Room rent", 15000), ("Pharmacy", 1000)], adm=date(2027, 2, 3),
            dis=date(2027, 2, 4), daycare_text=True)
    assert r.claim_type == "daycare"
    assert r.payable == Decimal(16000)


def test_daycare_cataract_keeps_sublimit_and_copay():
    rows = [("Day care bed charges", 6000), ("Surgeon fees", 30000), ("Implants", 12000)]
    r = run("SENIOR", 1_000_000, rows, adm=date(2027, 1, 12), dis=date(2027, 1, 12), dx="Cataract",
            dob=date(1955, 1, 8), start=date(2023, 12, 5))
    assert r.claim_type == "daycare"
    assert r.payable == Decimal(24000)  # 48,000 -> sub-limit 30,000 -> senior 20% co-pay
    assert [s["clause"] for s in r.steps if s["clause"]] == ["4.3", "6.1"]


def test_daycare_waiting_period_still_applies():
    r = run("SMART", 300_000, [("Surgeon fees", 20000)], adm=date(2027, 1, 20), dis=date(2027, 1, 20),
            dx="Cataract", start=date(2026, 1, 27))
    assert r.claim_type == "daycare"
    assert not r.eligible and r.payable == 0
    assert decide(r, [], [], 5.0)[0] == "reject"


# ------------------------------------------------------------------ non-network co-pay

ROWS_IP = [("Room rent", 20000), ("Nursing charges", 4000), ("Doctor visit charges", 6000), ("Pharmacy", 12000),
           ("Diagnostics", 6000), ("Consumables", 2000)]


def test_brief_example_senior_non_network_capped_at_30():
    # Senior, non-network, Rs 50,000 after deductions: 20% + 15% = 35%, capped at 30% -> Rs 35,000
    r = run("SENIOR", 1_000_000, ROWS_IP, adm=date(2027, 1, 10), dis=date(2027, 1, 14), network=False,
            room={"type": "normal", "rate_per_day": 5000, "days": 4}, dob=date(1958, 5, 13))
    assert r.payable == Decimal(35000)
    assert r.params["copay_pct"] == 30
    assert {"6.1", "E2"} <= set(r.citations)
    assert "capped at 30%" in [s for s in r.steps if s["step"] == "copay"][0]["label"]


def test_non_network_15_percent_alone_and_with_smart_age_copay():
    room = {"type": "normal", "rate_per_day": 5000, "days": 4}
    young = run("SMART", 1_000_000, ROWS_IP, adm=date(2027, 1, 10), dis=date(2027, 1, 14), network=False, room=room)
    assert young.payable == Decimal(42500)  # 15%
    old = run("SMART", 1_000_000, ROWS_IP, adm=date(2027, 1, 10), dis=date(2027, 1, 14), network=False, room=room,
              dob=date(1960, 10, 17))
    assert old.payable == Decimal(37500)  # 10% (age 66) + 15% = 25%
    network = run("SMART", 1_000_000, ROWS_IP, adm=date(2027, 1, 10), dis=date(2027, 1, 14), network=True, room=room)
    assert network.payable == Decimal(50000)


def test_copay_applies_after_room_rent_deductions():
    room = {"type": "normal", "rate_per_day": 10000, "days": 2}  # Family limit 6,000 -> proportion 0.6
    rows = [("Room rent", 20000), ("Nursing charges", 5000), ("Pharmacy", 10000)]
    r = run("FAMILY", 500_000, rows, adm=date(2027, 3, 1), dis=date(2027, 3, 3), network=False, room=room)
    assert r.payable == Decimal((12000 + 3000 + 10000) * 85 // 100)  # 21,250


def test_daycare_and_non_network_together():
    rows = [("Day care bed charges", 4000), ("Doctor visit charges", 2500), ("Chemotherapy drugs", 30000),
            ("Diagnostics", 6000), ("Consumables", 3000), ("Nursing charges", 1500), ("Toiletries", 300)]
    r = run("SENIOR", 500_000, rows, adm=date(2027, 1, 20), dis=date(2027, 1, 20), network=False,
            daycare_text=True, dx="Carcinoma breast", proc="Chemotherapy", dob=date(1955, 4, 3))
    assert r.claim_type == "daycare"
    assert r.payable == Decimal(32900)  # 47,000 after 5.1, then 30% (20 + 15 = 35, capped)


def test_unknown_network_after_cutoff_is_a_blocker_but_not_before():
    room = {"type": "normal", "rate_per_day": 5000, "days": 4}
    new = run("SMART", 1_000_000, ROWS_IP, adm=date(2027, 1, 10), dis=date(2027, 1, 14), network=None, room=room)
    assert new.blockers and decide(new, [], [], 5.0)[0] == "query"
    old = run("SMART", 1_000_000, ROWS_IP, adm=date(2026, 11, 10), dis=date(2026, 11, 14), network=None, room=room)
    assert not old.blockers and decide(old, [], [], 5.0)[0] == "approve"
