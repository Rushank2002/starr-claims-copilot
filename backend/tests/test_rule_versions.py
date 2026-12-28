"""Rule versions published from the workbench: chosen by admission date, previewed, published, retired.

Only the supervisor changes rules; decided claims never move; retiring a version restores the one before.
"""
from datetime import date
from decimal import Decimal

import pytest

from app.rules import rulebook
from app.rules.engine import Inputs, adjudicate
from app.rules.policies import BUILTIN_BOOK, RULESET_2027, RULESET_LEGACY, ruleset_for
from tests.test_pipeline import _dates, app_client, drain, files, login  # noqa: F401  (fixture)


def _custom(vid, eff, published_at, **numbers):
    v = {**BUILTIN_BOOK[RULESET_2027], "id": vid, "effective_from": eff, "builtin": False,
         "published_at": published_at, "plans": {k: dict(p) for k, p in BUILTIN_BOOK[RULESET_2027]["plans"].items()}}
    v.update(numbers)
    return v


# ------------------------------------------------------------------ engine + selection (no database)

def test_builtin_book_selection_is_unchanged():
    assert ruleset_for(date(2026, 12, 31)) == RULESET_LEGACY
    assert ruleset_for(date(2027, 1, 1)) == RULESET_2027
    assert ruleset_for(None) == RULESET_LEGACY


def test_version_chosen_by_admission_date_and_latest_publication_wins():
    book = dict(BUILTIN_BOOK)
    book["2027-03-v2"] = _custom("2027-03-v2", date(2027, 3, 1), "2027-02-01T00:00:00")
    assert ruleset_for(date(2027, 2, 28), book) == RULESET_2027
    assert ruleset_for(date(2027, 3, 1), book) == "2027-03-v2"
    book["2027-03-v3"] = _custom("2027-03-v3", date(2027, 3, 1), "2027-02-05T00:00:00")
    assert ruleset_for(date(2027, 3, 9), book) == "2027-03-v3"  # same start date: the later one
    assert ruleset_for(date(2026, 5, 1), book) == RULESET_LEGACY


def test_engine_applies_the_versions_numbers_and_cites_it():
    book = dict(BUILTIN_BOOK)
    v = _custom("2027-01-v2", date(2027, 1, 1), "2027-01-01T00:00:00", non_network_copay_pct=10)
    v["plans"]["SENIOR"] = {**v["plans"]["SENIOR"], "copay": {"pct": 25, "min_age": 0}}
    book[v["id"]] = v
    inp = Inputs(plan="SENIOR", sum_insured=Decimal(500000), first_policy_start=date(2020, 1, 1), dob=date(1958, 1, 1),
                 member_age=None, admission=date(2027, 2, 1), discharge=date(2027, 2, 3), room=None,
                 line_items=[{"id": "1", "description": "Pharmacy", "amount": 50000, "category": "pharmacy"}],
                 condition={}, network=False)
    old, new = adjudicate(inp), adjudicate(inp, book)
    assert old.payable == Decimal(35000)  # 20% + 15% = 35%, capped at 30%
    assert new.ruleset == "2027-01-v2" and "2027-01-v2" in new.citations
    assert new.payable == Decimal(35000)  # 25% + 10% = 35%, still capped at 30%
    v["copay_cap_pct"] = 40
    assert adjudicate(inp, book).payable == Decimal(32500)  # 35%


def test_validation_and_readable_changes():
    base = rulebook._rules_of(BUILTIN_BOOK[RULESET_2027])
    new = rulebook.normalise({"plans": {"SENIOR": {"copay": {"pct": 25, "min_age": 0}},
                                        "SMART": {"cataract_sublimit": 50000}},
                              "non_network_copay_pct": 20}, base)
    assert rulebook.diff(base, new) == [
        "Starr Smart Health cataract sub-limit Rs 40,000 -> Rs 50,000 per eye",
        "Starr Senior Care age co-pay 20% -> 25%",
        "Non-network co-pay 15% -> 20%",
    ]
    for bad in ({"non_network_copay_pct": 120}, {"plans": {"GOLD": {}}}, {"copay_cap_pct": "30"},
                {"plans": {"FAMILY": {"room_limit": {"normal": 0}}}}, {"initial_waiting_days": 1.5}):
        with pytest.raises(rulebook.RuleError):
            rulebook.normalise(bad, base)
    assert base["plans"]["SENIOR"]["copay"]["pct"] == 20  # base untouched


# ------------------------------------------------------------------ workbench flow (API)

def _sup(c):
    t = c.post("/api/auth/login", json={"username": "supervisor", "password": "starr-demo"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_supervisor_publishes_previews_and_retires_officer_cannot(app_client, monkeypatch):  # noqa: F811
    c = app_client
    off, sup = login(c), _sup(c)
    _dates(monkeypatch, "2027-01-10", "2027-01-16", "APO/2027/00011")
    pk = c.post("/api/claims", data={"claim_id": "R1", "policy_number": "STH2402405"},
                files=files("BILL", "DISCHARGE", seed=11), headers=off).json()["id"]
    _dates(monkeypatch, "2027-01-11", "2027-01-17", "APO/2027/00012")
    pk_done = c.post("/api/claims", data={"claim_id": "R2", "policy_number": "STH2402405"},
                     files=files("BILL", "DISCHARGE", seed=12), headers=off).json()["id"]
    drain()
    for p in (pk, pk_done):
        c.post(f"/api/claims/{p}/network", json={"network": False, "remember": False}, headers=off)
    drain()
    assert c.get(f"/api/claims/{pk}", headers=off).json()["auto_payable"] == 71202  # 83,767 less 15%
    decided = {"decision": "partial", "payable_amount": 71202, "reason": "Checked with the hospital", "push_to_core": False}
    assert c.post(f"/api/claims/{pk_done}/decision", json=decided, headers=off).status_code == 200

    listing = c.get("/api/rules", headers=off).json()
    assert listing["can_edit"] is False and {v["id"] for v in listing["versions"]} >= {RULESET_LEGACY, RULESET_2027}
    assert c.post("/api/rules/drafts", json={"effective_from": "2027-01-01"}, headers=off).status_code == 403

    d = c.post("/api/rules/drafts", json={"effective_from": "2027-01-01", "note": "Board decision"}, headers=sup).json()
    assert d["id"] == "2027-01-v2" and d["based_on"] == RULESET_2027 and d["status"] == "draft"
    assert c.post(f"/api/rules/{d['id']}/publish", headers=sup).status_code == 409  # nothing changed yet
    bad = c.put(f"/api/rules/{d['id']}", json={"rules": {"non_network_copay_pct": 150}}, headers=sup)
    assert bad.status_code == 422
    e = c.put(f"/api/rules/{d['id']}", json={"rules": {"non_network_copay_pct": 20}}, headers=sup).json()
    assert e["changes"] == ["Non-network co-pay 15% -> 20%"]

    pv = c.get(f"/api/rules/{d['id']}/preview", headers=sup).json()
    assert [(x["id"], x["old_payable"], x["new_payable"]) for x in pv["changes"]] == [(pk, 71202, 67014)]
    assert c.get(f"/api/claims/{pk}", headers=off).json()["auto_payable"] == 71202  # preview changes nothing

    r = c.post(f"/api/rules/{d['id']}/publish", headers=sup).json()
    assert r["impact"]["moved"] == 1
    got = c.get(f"/api/claims/{pk}", headers=off).json()
    assert got["auto_payable"] == 67014 and got["adjudication"]["ruleset"] == "2027-01-v2"
    assert any(x["clause"] == "2027-01-v2" and "Non-network co-pay 15% -> 20%" in x["text"]
               and "Published by supervisor" in x["text"] for x in got["adjudication"]["citations"])
    done = c.get(f"/api/claims/{pk_done}", headers=off).json()
    assert done["auto_payable"] == 71202 and done["adjudication"]["ruleset"] == RULESET_2027  # decided: untouched
    assert c.put(f"/api/rules/{d['id']}", json={"note": "x"}, headers=sup).status_code == 409  # published: frozen
    assert "rules_reapplied" in [a["action"] for a in c.get(f"/api/claims/{pk}/audit", headers=off).json()]

    # a new claim admitted under the version gets it straight from the pipeline
    _dates(monkeypatch, "2027-02-10", "2027-02-16", "APO/2027/00013")
    pk3 = c.post("/api/claims", data={"claim_id": "R3", "policy_number": "STH2402405"},
                 files=files("BILL", "DISCHARGE", seed=13), headers=off).json()["id"]
    drain()
    c.post(f"/api/claims/{pk3}/network", json={"network": False, "remember": False}, headers=off)
    drain()
    assert c.get(f"/api/claims/{pk3}", headers=off).json()["auto_payable"] == 67014

    assert c.post(f"/api/rules/{RULESET_2027}/retire", headers=sup).status_code == 409  # contracted: kept
    assert c.post(f"/api/rules/{d['id']}/retire", headers=off).status_code == 403
    c.post(f"/api/rules/{d['id']}/retire", headers=sup)
    for p in (pk, pk3):
        back = c.get(f"/api/claims/{p}", headers=off).json()
        assert back["auto_payable"] == 71202 and back["adjudication"]["ruleset"] == RULESET_2027
