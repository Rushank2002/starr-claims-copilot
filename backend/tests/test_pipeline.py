"""End-to-end pipeline on SQLite with a fake vision model and fake core: upload -> queue -> ready ->
officer decision -> core outbox. Also checks the eval hook contract and fraud signals."""
import io

import pytest
from PIL import Image, ImageDraw

from app.core import tasks as core_tasks
from app.pipeline import extract, llm

BILL = {
    "doc_type": "bill", "hospital_name": "Apollo Lite Clinic", "patient_name": "Venkat Pillai", "age": 50, "sex": "M",
    "policy_number": "STH2402405", "admission_date": "2026-11-21", "discharge_date": "2026-11-27",
    "bill_number": "APO/2026/31199", "bill_date": "2026-11-27",
    "room": {"type": "normal", "rate_per_day": 18000, "days": 6},
    "line_items": [{"description": d, "amount": a} for d, a in [
        ("Room rent", 108000), ("Nursing charges", 4800), ("Doctor visit charges", 7200), ("Pharmacy", 11100),
        ("Diagnostics", 4800), ("Consumables", 1200), ("Admission kit", 1200), ("Cosmetic charges", 400),
        ("Attendant charges", 600)]],
    "total": 139300,
}
DISCHARGE = {"doc_type": "discharge", "patient_name": "Venkat Pillai", "age": 50, "admission_date": "2026-11-21",
             "discharge_date": "2026-11-27", "diagnosis": "Dengue fever (A90)", "procedure": "Medical management"}
ID = {"doc_type": "id", "patient_name": "Venkat Pillai", "policy_number": "STH2402405", "plan": "Starr Smart Health",
      "dob": "1976-04-23", "sum_insured": 1000000}
POLICY = {"policy_number": "STH2402405", "plan": "SMART", "member_name": "Venkat Pillai", "age": 50, "gender": "M",
          "date_of_birth": "1976-04-23", "sum_insured": 1000000.0, "first_policy_start_date": "2022-12-23"}


def page_image(label: str, seed: int) -> bytes:
    img = Image.new("RGB", (600, 800), "white")
    d = ImageDraw.Draw(img)
    for i in range(30):  # distinct visual pattern per page so pHash differs
        d.rectangle([(seed * 37 + i * 19) % 560, (seed * 53 + i * 23) % 760, (seed * 37 + i * 19) % 560 + 30,
                     (seed * 53 + i * 23) % 760 + 12], fill="black")
    d.text((40, 40), label, fill="black")
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def app_client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    import importlib

    from app import config

    config.get_settings.cache_clear()
    from app import db as dbmod

    importlib.reload(dbmod)
    import app.models
    import app.jobqueue
    import app.worker
    import app.core.tasks
    import app.pipeline.orchestrator
    import app.routers.claims
    import app.routers.eval_hook
    import app.routers.metrics
    import app.routers.auth_routes
    import app.routers.chat
    import app.routers.rules
    import app.rules.rulebook
    import app.rules.reapply
    import app.auth
    import app.main

    for m in (app.models, app.jobqueue, app.worker, app.core.tasks, app.rules.rulebook, app.rules.reapply,
              app.pipeline.orchestrator, app.auth, app.routers.claims, app.routers.eval_hook, app.routers.metrics,
              app.routers.auth_routes, app.routers.chat, app.routers.rules, app.main):
        importlib.reload(m)

    by_label = {"BILL": BILL, "DISCHARGE": DISCHARGE, "ID": ID}

    def fake_extract(jpeg, usage):
        usage.add("extract", "fake", 1000, 200, 0.02, 5)
        label = lookup(jpeg)
        return extract.normalise(by_label.get(label, {"doc_type": "other"}))

    monkeypatch.setattr(llm, "available", lambda: True)

    def no_text_llm(*a, **k):
        raise llm.LLMUnavailable("text LLM disabled in tests")

    monkeypatch.setattr(llm, "chat_json", no_text_llm)
    monkeypatch.setattr(extract, "extract_page_llm", fake_extract)
    monkeypatch.setattr(app.pipeline.orchestrator, "fetch_policy", lambda db, pn: dict(POLICY))
    pushed = []

    class FakeClient:
        stats = type("S", (), {"calls": 0, "logins": 0, "retries": 0, "session_refreshes": 0, "last_ms": 0})()

        def submit_decision(self, *a):
            pushed.append(a)
            return {"reference_number": "REF1", "status": "RECEIVED"}

    monkeypatch.setattr(app.core.tasks, "client", lambda: FakeClient())
    monkeypatch.setattr(app.routers.metrics, "client", lambda: FakeClient())
    from fastapi.testclient import TestClient

    with TestClient(app.main.app) as c:
        c.pushed = pushed
        yield c


FAKE_PAGES: dict[str, str] = {}  # pHash -> label (pages are re-encoded, so bytes differ)


def _ph(jpeg: bytes) -> str:
    import imagehash

    return str(imagehash.phash(Image.open(io.BytesIO(jpeg))))


def lookup(jpeg: bytes) -> str | None:
    from app.pipeline.render import phash_distance

    h = _ph(jpeg)
    best = min(FAKE_PAGES, key=lambda k: phash_distance(k, h), default=None)
    return FAKE_PAGES[best] if best and phash_distance(best, h) <= 4 else None


def files(*labels, seed=0):
    out = []
    for i, l in enumerate(labels):
        b = page_image(l, seed * 10 + i)
        FAKE_PAGES[_ph(b)] = l
        out.append(("files", (f"{l}.jpg", b, "image/jpeg")))
    return out


def drain():
    from app import worker

    while worker.run_one("test"):
        pass


def login(c):
    t = c.post("/api/auth/login", json={"username": "officer1", "password": "starr-demo"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_upload_to_decision_to_core(app_client):
    c = app_client
    h = login(c)
    r = c.post("/api/claims", data={"claim_id": "T1", "policy_number": "STH2402405"},
               files=files("BILL", "DISCHARGE", "ID"), headers=h)
    assert r.status_code == 200, r.text
    pk = r.json()["id"]
    drain()
    d = c.get(f"/api/claims/{pk}", headers=h).json()
    assert d["status"] == "ready", d.get("error")
    assert d["auto_decision"] == "partial", (d["adjudication"]["reasons"], d["quality_notes"], d["page_types"] if "page_types" in d else d["fields"]["page_types"])
    assert d["auto_payable"] == 83767
    assert d["fields"]["diagnosis"]["value"] == "Dengue fever"
    assert all(l["reason"] and l["clause"] for l in d["adjudication"]["lines"])
    assert d["fraud_flags"] == []
    assert d["cost_inr"] > 0
    # override without a reason is refused
    bad = c.post(f"/api/claims/{pk}/decision", json={"decision": "approve", "payable_amount": 139300}, headers=h)
    assert bad.status_code == 400
    ok = c.post(f"/api/claims/{pk}/decision", json={"decision": "partial", "payable_amount": 83767}, headers=h)
    assert ok.status_code == 200
    drain()
    assert c.pushed and c.pushed[0][0] == "T1"
    actions = [e["action"] for e in c.get(f"/api/claims/{pk}/audit", headers=h).json()]
    assert actions[:2] == ["claim_received", "auto_decision"] and "officer_approve" in actions and "core_push_ok" in actions


def test_duplicate_bill_across_claims_and_total_mismatch(app_client, monkeypatch):
    c = app_client
    h = login(c)
    c.post("/api/claims", data={"claim_id": "A1", "policy_number": "STH2402405"}, files=files("BILL", "DISCHARGE", seed=1), headers=h)
    drain()
    BILL_TAMPERED = {**BILL, "total": 150000}
    monkeypatch.setitem(BILL, "total", BILL_TAMPERED["total"])
    r = c.post("/api/claims", data={"claim_id": "A2", "policy_number": "STH2402405"}, files=files("BILL", "DISCHARGE", seed=2), headers=h)
    drain()
    d = c.get(f"/api/claims/{r.json()['id']}", headers=h).json()
    assert set(d["fraud_flags"]) >= {"duplicate_bill", "total_mismatch"}
    assert d["auto_decision"] == "query"


def test_eval_hook_contract(app_client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "eval_hook_enabled", True)
    blobs = {f"https://files.example/{l}.jpg": page_image(l, 90 + i) for i, l in enumerate(["BILL", "DISCHARGE"])}
    for u, b in blobs.items():
        FAKE_PAGES[_ph(b)] = u.rsplit("/", 1)[1][:-4]
    from app.pipeline import intake

    monkeypatch.setattr(intake, "download", lambda url: (url.rsplit("/", 1)[1], blobs[url]))
    r = app_client.post("/api/eval/claims", json={"claim_id": "E1", "policy_number": "STH2402405",
                                                  "files": list(blobs), "network": True})
    assert r.status_code == 202
    url = r.json()["status_url"]
    assert app_client.get(url).json()["status"] in ("queued", "processing")
    drain()
    body = app_client.get(url).json()
    assert body["status"] == "ready"
    res = body["result"]
    assert set(res) == {"decision", "payable_amount", "fields", "fraud_flags", "claim_type"}  # claim_type: M7
    assert res["claim_type"] in ("inpatient", "daycare")
    assert set(res["fields"]) == {"patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed"}
    assert res["fields"]["total_billed"] == 139300


def _dates(monkeypatch, adm, dis, bill_no):
    for d in (BILL, DISCHARGE):
        monkeypatch.setitem(d, "admission_date", adm)
        monkeypatch.setitem(d, "discharge_date", dis)
    monkeypatch.setitem(BILL, "bill_number", bill_no)
    monkeypatch.setitem(BILL, "bill_date", dis)


def test_m7_unknown_network_officer_sets_it_and_registry_remembers(app_client, monkeypatch):
    c = app_client
    h = login(c)
    # admitted under the 2027 rules, network not given at upload, hospital not in the registry -> query
    _dates(monkeypatch, "2027-01-10", "2027-01-16", "APO/2027/00001")
    r = c.post("/api/claims", data={"claim_id": "N1", "policy_number": "STH2402405"},
               files=files("BILL", "DISCHARGE", seed=5), headers=h)
    pk = r.json()["id"]
    drain()
    d = c.get(f"/api/claims/{pk}", headers=h).json()
    assert d["auto_decision"] == "query" and d["fraud_flags"] == []
    assert any("Network status" in b for b in d["adjudication"]["blockers"])
    assert d["adjudication"]["ruleset"] == "2027-01" and d["claim_type"] == "inpatient"
    # officer: non-network, remember for the hospital -> re-adjudicated with the 15% co-pay
    assert c.post(f"/api/claims/{pk}/network", json={"network": False, "remember": True}, headers=h).status_code == 200
    drain()
    d = c.get(f"/api/claims/{pk}", headers=h).json()
    assert d["auto_decision"] == "partial" and d["auto_payable"] == 71202  # 83,767 x 0.85
    assert "network_set" in [e["action"] for e in c.get(f"/api/claims/{pk}/audit", headers=h).json()]
    # next claim from the same hospital: taken from the registry, no question asked
    _dates(monkeypatch, "2027-02-10", "2027-02-16", "APO/2027/00002")
    r2 = c.post("/api/claims", data={"claim_id": "N2", "policy_number": "STH2402405"},
                files=files("BILL", "DISCHARGE", seed=6), headers=h)
    drain()
    d2 = c.get(f"/api/claims/{r2.json()['id']}", headers=h).json()
    assert d2["adjudication"]["params"]["network_source"] == "registry"
    assert d2["auto_payable"] == 71202 and not d2["adjudication"]["blockers"]


def test_m7_same_day_claim_is_daycare_in_hook_result(app_client, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "eval_hook_enabled", True)
    _dates(monkeypatch, "2027-01-12", "2027-01-12", "APO/2027/00003")
    blobs = {f"https://files.example/{l}.jpg": page_image(l, 70 + i) for i, l in enumerate(["BILL", "DISCHARGE"])}
    for u, b in blobs.items():
        FAKE_PAGES[_ph(b)] = u.rsplit("/", 1)[1][:-4]
    from app.pipeline import intake

    monkeypatch.setattr(intake, "download", lambda url: (url.rsplit("/", 1)[1], blobs[url]))
    url = app_client.post("/api/eval/claims", json={"claim_id": "D1", "policy_number": "STH2402405",
                                                    "files": list(blobs), "network": True}).json()["status_url"]
    drain()
    res = app_client.get(url).json()["result"]
    assert res["claim_type"] == "daycare"
    assert res["fraud_flags"] == []  # a 2027 date is not "impossible" before 1 Jan 2027
    assert res["payable_amount"] == 137100  # no room cap for day-care: 139,300 - 2,200 non-payables (5.1)
