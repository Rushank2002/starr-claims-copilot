"""Page classification + structured extraction.

Primary: a vision LLM reads each page image and returns JSON (one call does both classify and
extract, which halves cost vs two calls). The model is told to COPY what is printed, never to
compute or fix: tamper detection depends on seeing the document's own (possibly wrong) numbers.

Fallback: when the LLM is unavailable, Tesseract text + regexes for the common layouts.
"""
import re
from datetime import date, datetime

from app.pipeline import llm

DOC_TYPES = {"bill", "discharge", "prescription", "id", "lab", "other"}

SYSTEM_PROMPT = """You read one page of an Indian health-insurance claim (scanned or photographed, \
possibly handwritten, possibly in Hindi). Return ONLY a JSON object with these keys:

doc_type: one of "bill" (hospital final bill / invoice with amounts), "discharge" (discharge summary), \
"prescription" (doctor's Rx), "id" (insurance member ID card), "lab" (lab / investigation report), "other".
language: "en", "hi" or "mixed". handwritten: true/false.
hospital_name, patient_name, age (integer years), sex ("M"/"F"), dob, policy_number, plan, sum_insured (number),
admission_date, discharge_date, bill_number, bill_date, document_date,
diagnosis (disease name only, without ICD code), icd_code, procedure,
day_care: true if the page says "day care" or "day-care" (a day-care admission / procedure), else false,
room: {"type": "normal" or "icu", "rate_per_day": number, "days": integer} or null,
line_items: list of {"description": string, "amount": number} exactly as listed on a bill (empty list if none),
total: the TOTAL printed on the bill (number) or null,
anomalies: list of short strings for anything that looks altered or inconsistent on this page \
(overwritten digits, mismatched fonts, totals that do not add up, dates out of order).

Rules:
- Copy values exactly as printed. Do NOT compute, correct or infer missing values. Use null when absent.
- Dates as YYYY-MM-DD. Amounts as plain numbers (108000, not "1,08,000.00").
- Names in Latin script (transliterate Hindi names); diagnosis/procedure in English.
- A room line like "ICU @ Rs 5,400/day x 2" means room.type="icu", rate_per_day=5400, days=2. \
"Single room", "Private", "General ward", "Semi-private" are type "normal"."""


def extract_page_llm(jpeg: bytes, usage: llm.Usage) -> dict:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Extract this page. JSON only."},
                llm.image_part(jpeg),
            ],
        },
    ]
    raw = llm.chat_json(messages, vision=True, step="extract", usage=usage, max_tokens=1500)
    out = normalise(raw)
    out["_model"] = raw.get("_model")
    return out


# ----------------------------------------------------------------------------- normalisation

def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.\-]", "", str(v).replace(",", ""))
    try:
        return float(s) if s not in ("", ".", "-") else None
    except ValueError:
        return None


def _int(v):
    n = _num(v)
    return int(n) if n is not None else None


_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%Y/%m/%d", "%d-%b-%Y")


def parse_date(v) -> str | None:
    if not v:
        return None
    if isinstance(v, (date, datetime)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        except ValueError:
            return s  # keep impossible dates visible (e.g. 2026-02-30) rather than hide them
    return None


def _clean_str(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def clean_diagnosis(v):
    s = _clean_str(v)
    if not s:
        return None
    # trailing ICD-10 code, also as OCR misreads it: '(S52.5)' -> '($52.5)', '(J18.9)' -> '(j18.9)'
    return re.sub(r"\s*\([A-Za-z$5][0-9OoIl]{2}(\.[0-9A-Za-z]{1,4})?\)\s*$", "", s).strip()


def _bool(v) -> bool:
    return v is True or str(v).strip().lower() in ("true", "yes", "1")


def normalise(raw: dict) -> dict:
    dt = str(raw.get("doc_type") or "other").lower().strip()
    aliases = {"invoice": "bill", "final_bill": "bill", "discharge_summary": "discharge", "id_card": "id",
               "member_id": "id", "lab_report": "lab", "investigation": "lab", "rx": "prescription"}
    dt = aliases.get(dt, dt)
    if dt not in DOC_TYPES:
        dt = "other"
    room = raw.get("room") if isinstance(raw.get("room"), dict) else None
    if room:
        rtype = str(room.get("type") or "").lower()
        room = {
            "type": "icu" if "icu" in rtype or "intensive" in rtype else "normal",
            "rate_per_day": _num(room.get("rate_per_day")),
            "days": _int(room.get("days")),
        }
        if room["rate_per_day"] is None and room["days"] is None:
            room = None
    items = []
    for it in raw.get("line_items") or []:
        if not isinstance(it, dict):
            continue
        desc, amt = _clean_str(it.get("description")), _num(it.get("amount"))
        if desc and amt is not None:
            items.append({"description": desc, "amount": amt})
    sex = _clean_str(raw.get("sex"))
    return {
        "doc_type": dt,
        "language": _clean_str(raw.get("language")) or "en",
        "handwritten": bool(raw.get("handwritten")),
        "hospital_name": _clean_str(raw.get("hospital_name")),
        "patient_name": _clean_str(raw.get("patient_name")),
        "age": _int(raw.get("age")),
        "sex": sex[0].upper() if sex else None,
        "dob": parse_date(raw.get("dob")),
        "policy_number": (_clean_str(raw.get("policy_number")) or "").replace(" ", "").upper() or None,
        "plan": _clean_str(raw.get("plan")),
        "sum_insured": _num(raw.get("sum_insured")),
        "admission_date": parse_date(raw.get("admission_date")),
        "discharge_date": parse_date(raw.get("discharge_date")),
        "bill_number": _clean_str(raw.get("bill_number")),
        "bill_date": parse_date(raw.get("bill_date")),
        "document_date": parse_date(raw.get("document_date")),
        "diagnosis": clean_diagnosis(raw.get("diagnosis")),
        "icd_code": _clean_str(raw.get("icd_code")),
        "procedure": _clean_str(raw.get("procedure")),
        "day_care": _bool(raw.get("day_care")),
        "room": room,
        "line_items": items,
        "total": _num(raw.get("total")),
        "anomalies": [str(a) for a in (raw.get("anomalies") or []) if a][:10],
    }


# ----------------------------------------------------------------------------- OCR path (no LLM)
# Labels are anchored at the start of a line; values stop at a run of 2+ spaces (next column).
_LABELS = {
    "patient_name": r"^\s*(?:patient(?:'s)?\s*name|patient|name|member)\s*[:.;]\s*(.+?)(?:\s{2,}|\s+collected\b|$)",
    "age": r"^\s*age(?:\s*/\s*sex)?\s*[:.;]\s*(\d{1,3})",
    "sex": r"^\s*(?:sex|age\s*/\s*sex)\s*[:.;]\s*(?:\d{1,3}\s*[/|]\s*)?([MF])\b",
    "dob": r"^\s*(?:dob|date\s*of\s*birth)\s*[:.;]\s*([\d][\d\-/\. ]+\d)",
    "policy_number": r"policy\s*no\.?\s*[:.;]\s*([A-Z0-9$]{6,})",
    "sum_insured": r"^\s*sum\s*insured\s*[:.;]\s*(?:rs\.?|inr|₹)?\s*([\d,]+)",
    "plan": r"^\s*plan\s*[:.;]\s*(.+?)(?:\s{2,}|$)",
    "admission_date": r"^\s*(?:date\s*of\s*admission|admitted|admission\s*date|doa)\s*[:.;]\s*([\d][\d\-/\. ]+\d)",
    "discharge_date": r"^\s*(?:date\s*of\s*discharge|discharged|discharge\s*date|dod)\s*[:.;]\s*([\d][\d\-/\. ]+\d)",
    "bill_number": r"^\s*(?:bill|invoice)\s*no\.?\s*[:.;]\s*(\S+)",
    "bill_date": r"^\s*bill\s*date\s*[:.;]\s*([\d][\d\-/\. ]+\d)",
    "diagnosis": r"^\s*(?:final\s*)?diagnosis\s*[:.;]\s*(.+?)(?:\s{2,}|$)",
    "procedure": r"^\s*procedure\s*[:.;]\s*(.+?)(?:\s{2,}|$)",
    "document_date": r"(?:^\s*date|collected)\s*[:.;]\s*([\d\-/\.]+)",
}
_AMOUNT = re.compile(r"([\d,]+\.\s?\d{2})\.?\s*$")
_JUNK = " :;.,~|-—–_'‘’\"`"


def classify_text(low: str) -> str:
    if "final bill" in low or "invoice" in low or ("particulars" in low and "total" in low):
        return "bill"
    if "discharge summary" in low:
        return "discharge"
    if "insurance" in low and ("member" in low or "sum insured" in low):
        return "id"
    if any(k in low for k in ("haemoglobin", "hemoglobin", "platelet", "wbc", "creatinine", "diagnostics lab", "lab report")):
        return "lab"
    if "mbbs" in low or re.search(r"\brx\b", low) or "prescription" in low:
        return "prescription"
    return "other"


DAY_CARE_RX = re.compile(r"\bday[\s\-]*care\b", re.I)  # M7: "day care" / "day-care" / "daycare"


def fix_name(name: str) -> str:
    """OCR reads a capital I as lower-case l ('Anita lyer'). Printed names are title case, so a name word
    that starts with 'l' followed by lower-case letters is a misread 'I'."""
    return " ".join("I" + w[1:] if re.fullmatch(r"l[a-z]+", w) else w for w in name.split())


def extract_page_text(text: str) -> dict:
    """Extraction from OCR text with label regexes. Accurate on printed templates, weak on handwriting:
    the quality gate below decides whether the result can be trusted."""
    t = text or ""
    dt = classify_text(t.lower())
    raw: dict = {"doc_type": dt, "line_items": []}
    for key, pat in _LABELS.items():
        pat = pat.replace(r"[:.;]\s*", r"[:.;]+[\s\-—–'‘’.]*", 1)  # 'Date of admission:  — 2026-11-21'
        m = re.search(pat, t, re.I | re.M)
        if m:
            raw[key] = m.group(1).strip(_JUNK)
    for key in ("dob", "admission_date", "discharge_date", "bill_date", "document_date"):
        if raw.get(key):
            raw[key] = re.sub(r"(?<=\d)\s+(?=\d)", "", raw[key])  # '197 6-04-23'
    if raw.get("policy_number"):
        raw["policy_number"] = fix_policy_number(raw["policy_number"])
    if raw.get("patient_name"):
        raw["patient_name"] = fix_name(raw["patient_name"])
    first = [l.strip() for l in t.splitlines() if l.strip()]
    raw["hospital_name"] = first[0] if first and dt in ("bill", "discharge", "lab") else None
    m = re.search(r"room\s*[:.;]?\s*(.+?)@\s*(?:rs\.?|inr|₹)?\s*([\d,]+)\s*/\s*day\s*[x×*]\s*(\d+)", t, re.I)
    if m:
        raw["room"] = {"type": m.group(1), "rate_per_day": m.group(2), "days": m.group(3)}
    raw["day_care"] = bool(DAY_CARE_RX.search(t))
    if dt == "bill":
        raw["line_items"], total = parse_bill_lines(t)
        if total is not None:
            raw["total"] = total
    out = normalise(raw)
    out["handwritten"] = dt == "prescription"
    out["extractor"] = "ocr"
    return out


_POLICY_RX = re.compile(r"^[A-Z]{2,4}\d{5,}$")


def fix_policy_number(v: str) -> str:
    """Undo common OCR confusions: letters in the prefix, digits in the number ('$TH24O24O5')."""
    m = re.match(r"^([A-Z$5]{2,4}?)([0-9OIlSB]{5,})$", v.upper().replace(" ", ""))
    if not m:
        return v
    prefix = m.group(1).translate(str.maketrans("$501", "SSOI"))
    digits = m.group(2).translate(str.maketrans("OILSB", "01158"))
    return prefix + digits


def _amount(text: str) -> float | None:
    try:
        return float(text.replace(",", "").replace(" ", ""))
    except ValueError:
        return None


def parse_bill_lines(text: str) -> tuple[list[dict], float | None]:
    """Bill table: 'Description ..... 1,200.00'. On skewed scans OCR may put the amount on the next
    line, with noise ('7', ':', '~') in between; a description waits for the next bare amount."""
    items, total, pending, in_items = [], None, None, False
    for line in text.splitlines():
        l = line.strip()
        if not in_items:
            in_items = bool(re.search(r"particulars|description", l, re.I))
            continue
        m = _AMOUNT.search(l)
        desc = (l[: m.start()] if m else l).strip(_JUNK)
        has_words = len(re.findall(r"[A-Za-z]", desc)) >= 3
        if m:
            amt = _amount(m.group(1))
            if has_words:
                label = desc
            elif pending:
                label, pending = pending, None
            else:
                continue
            if re.match(r"(grand\s*)?total\b", label, re.I):
                total = amt
                break
            items.append({"description": label, "amount": amt})
        elif has_words:
            pending = desc
    return items, total


def ocr_quality_gate(ex: dict, words: list[list]) -> tuple[bool, str]:
    """Can this OCR reading be trusted without the LLM? Conservative: any doubt -> LLM.
    The escalations are what keep fraud flags precise (an OCR misread must not look like tampering)."""
    if not words:
        return False, "no text found"
    if any(re.search(r"[\u0900-\u097F]", w[0]) for w in words):
        return False, "Hindi text"
    confs = [w[6] for w in words if len(w) > 6 and w[6] >= 0]
    mean_conf = sum(confs) / len(confs) if confs else 0
    dt = ex["doc_type"]
    if dt == "other":
        return False, "page type not recognised"
    name = ex.get("patient_name")
    if name and not re.fullmatch(r"[A-Za-z][A-Za-z .'\-]*[A-Za-z.]", str(name)):
        return False, "patient name has stray characters"
    if dt == "prescription":
        # The printed header identifies the page; the handwritten body is not needed for adjudication.
        # Its name is cross-checked, and a mismatch is re-read by the LLM before any flag is raised.
        return True, "prescription header"
    if mean_conf < 75:
        return False, f"low OCR confidence {mean_conf:.0f}"
    need = {
        "bill": ["patient_name", "bill_number", "admission_date", "discharge_date", "total"],
        "discharge": ["patient_name", "age", "admission_date", "discharge_date", "diagnosis"],
        "id": ["patient_name", "policy_number"],
        "lab": ["patient_name"],
    }.get(dt, [])
    missing = [k for k in need if ex.get(k) in (None, "")]
    if missing:
        return False, "missing " + ", ".join(missing)
    for k in ("admission_date", "discharge_date", "bill_date", "dob"):
        v = ex.get(k)
        if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v)):
            return False, f"unreadable {k}"
    if ex.get("policy_number") and not _POLICY_RX.match(ex["policy_number"]):
        return False, "policy number looks misread"
    if dt == "bill":
        items = ex.get("line_items") or []
        if len(items) < 2:
            return False, "too few bill lines read"
        if abs(sum(i["amount"] for i in items) - (ex.get("total") or 0)) > 0.005:
            return False, "lines do not add up to the total (LLM must confirm before a mismatch flag)"
        room = ex.get("room")
        rr = next((i for i in items if re.search(r"room", i["description"], re.I)), None)
        if room and rr and room.get("rate_per_day") and room.get("days") and abs(room["rate_per_day"] * room["days"] - rr["amount"]) > 1:
            return False, "room rate x days does not match room rent line"
    return True, f"ocr ok (confidence {mean_conf:.0f})"
