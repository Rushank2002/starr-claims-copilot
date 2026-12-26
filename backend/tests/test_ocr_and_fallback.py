"""OCR-first extraction (parser + quality gate) and LLM provider fallback. No network, no Tesseract."""
import httpx
import pytest

from app.config import get_settings
from app.pipeline import extract, llm

# What ocr.lines_text produces for the CLM003 bill (columns separated by 2+ spaces)
BILL_TEXT = """Apollo Lite Clinic
Chennai  |  GSTIN 27AAACS8112Q1Z5
FINAL BILL / INVOICE
Bill No:  APO/2026/31199
Bill Date:  2026-11-27
Patient:  Venkat Pillai
Age / Sex:  50 / M
Policy No:  STH2402405
Admitted:  2026-11-21
Discharged:  2026-11-27
Room:  Single room @ Rs 18,000/day x 6
Particulars  Amount (Rs)
Room rent  108,000.00
Nursing charges  4,800.00
Doctor visit charges  7,200.00
Pharmacy  11,100.00
Diagnostics  4,800.00
Consumables  1,200.00
Admission kit  1,200.00
Cosmetic charges  400.00
Attendant charges  600.00
TOTAL  139,300.00
Authorised signatory"""

LAB_TEXT = """Precision Diagnostics Lab
Patient: Dinesh Naidu    Collected: 2026-10-02
Haemoglobin  11.8 g/dL
Platelets  271920 /cumm"""


def words(conf=92.0, hindi=False):
    w = [["Bill", 0.1, 0.1, 0.2, 0.12, "L0", conf]]
    if hindi:
        w.append(["रोगी", 0.3, 0.1, 0.4, 0.12, "L0", conf])
    return w


def test_ocr_parser_reads_printed_bill():
    ex = extract.extract_page_text(BILL_TEXT)
    assert ex["doc_type"] == "bill"
    assert ex["patient_name"] == "Venkat Pillai" and ex["age"] == 50 and ex["sex"] == "M"
    assert ex["bill_number"] == "APO/2026/31199" and ex["policy_number"] == "STH2402405"
    assert (ex["admission_date"], ex["discharge_date"]) == ("2026-11-21", "2026-11-27")
    assert ex["room"] == {"type": "normal", "rate_per_day": 18000.0, "days": 6}
    assert len(ex["line_items"]) == 9 and ex["total"] == 139300
    assert extract.ocr_quality_gate(ex, words())[0]


def test_lab_value_stops_at_next_column():
    ex = extract.extract_page_text(LAB_TEXT)
    assert ex["doc_type"] == "lab" and ex["patient_name"] == "Dinesh Naidu"


def test_gate_escalates_tampered_total_low_confidence_and_hindi():
    tampered = extract.extract_page_text(BILL_TEXT.replace("TOTAL  139,300.00", "TOTAL  179,300.00"))
    ok, why = extract.ocr_quality_gate(tampered, words())
    assert not ok and "total" in why  # the LLM must confirm before a total_mismatch flag
    assert not extract.ocr_quality_gate(extract.extract_page_text(BILL_TEXT), words(conf=50))[0]
    assert not extract.ocr_quality_gate(extract.extract_page_text(BILL_TEXT), words(hindi=True))[0]
    missing = extract.extract_page_text(BILL_TEXT.replace("Bill No:  APO/2026/31199\n", ""))
    assert not extract.ocr_quality_gate(missing, words())[0]


@pytest.fixture
def two_providers(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "groq_api_key", "g")
    monkeypatch.setattr(s, "gemini_api_key", "m")
    monkeypatch.setattr(s, "llm_provider", "groq")
    monkeypatch.setattr(llm.time, "sleep", lambda x: None)
    llm._cooldown.clear()
    yield
    llm._cooldown.clear()


def ok_response(content='{"doc_type": "bill"}'):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


def test_daily_quota_switches_to_gemini(two_providers, monkeypatch):
    calls = []

    def fake_post(url, **kw):
        calls.append(url)
        if "groq" in url:
            return httpx.Response(429, text='{"error":{"message":"Rate limit reached on requests per day (RPD): Limit 100. Please try again in 14m24s"}}')
        return ok_response()

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    u = llm.Usage()
    out = llm.chat_json([{"role": "user", "content": "x"}], vision=True, step="extract", usage=u)
    assert out["_model"].startswith("gemini:") and u.by_provider == {"gemini": 1}
    # groq is now cooling down: the next call goes straight to gemini
    calls.clear()
    llm.chat_json([{"role": "user", "content": "x"}], vision=True, step="extract", usage=u)
    assert all("groq" not in c for c in calls)


def test_short_rate_limit_waits_on_same_provider(two_providers, monkeypatch):
    seq = iter([httpx.Response(429, text="tokens per minute (TPM): Limit 8000. Please try again in 1.5s"), ok_response()])
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: next(seq))
    out = llm.chat_json([{"role": "user", "content": "x"}], vision=True, step="extract", usage=llm.Usage())
    assert out["_model"].startswith("groq:")


def test_duration_parser():
    assert llm._duration_s("14m24s") == 864 and llm._duration_s("1.5s") == 1.5 and llm._duration_s("450ms") == 0.45


def test_ocr_misreads_in_names_and_icd_codes():
    from app.pipeline.extract import clean_diagnosis, fix_name

    assert fix_name("Anita lyer") == "Anita Iyer"          # l/I confusion on a title-case name
    assert fix_name("Lalita Iyer") == "Lalita Iyer"
    assert clean_diagnosis("Fracture of radius ($52.5)") == "Fracture of radius"  # S read as $
    assert clean_diagnosis("Pneumonia (j18.3)") == "Pneumonia"
    assert clean_diagnosis("Diabetes (Type 2)") == "Diabetes (Type 2)"           # not a code: kept
