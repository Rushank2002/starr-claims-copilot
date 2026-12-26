"""Map bill lines and diagnoses onto policy categories.

Deterministic keywords decide first (auditable, free, instant). The LLM is only asked about what the
keywords cannot place, and its answer must name a category from our closed list AND a clause that
exists in the wording; anything else is rejected and the item goes to the officer.
"""
import re

from app.pipeline import llm
from app.rules.policies import COMMON, PLANS, clauses

CATEGORIES = {
    "room_rent": ("4.1", True),
    "nursing": ("4.2", True),
    "doctor_visit": ("4.2", True),
    "surgeon": ("4.2", True),
    "anaesthetist": ("4.2", True),
    "ot": ("4.2", True),
    "pharmacy": ("2.1", True),
    "implants": ("2.1", True),
    "consumables": ("2.1", True),
    "diagnostics": ("2.1", True),
    "other_payable": ("2.1", True),
    "non_payable": ("5.1", False),
    "excluded": ("5.2", False),
}

_PAYABLE_CLAUSES = {"2.1", "4.1", "4.2"}
_ALLOWED_CLAUSES = {cat: ({"5.1"} if cat == "non_payable" else {"5.2"} if cat == "excluded" else _PAYABLE_CLAUSES)
                    for cat in CATEGORIES}

# non-payables are checked BEFORE payables ("diet charges for attendant" must not match "diet")
_NON_PAYABLE_RX = [
    (r"admission\s*kit", "admission kit"),
    (r"toiletr", "toiletries"),
    (r"attendant", "attendant charges"),
    (r"documentation|registration\s*fee|file\s*charge|medical\s*record", "documentation charges"),
    (r"\bgloves?\b", "gloves"),
    (r"telephone|phone\s*charge|\bstd\b|\bisd\b", "telephone charges"),
    (r"cosmetic|beauty", "cosmetic charges"),
]
_PAYABLE_RX = [
    (r"room\s*(rent|charge)|bed\s*charge|ward\s*charge|icu\s*charge|accommodation", "room_rent"),
    (r"nursing", "nursing"),
    (r"doctor|consultant|consultation|physician|visit", "doctor_visit"),
    (r"surgeon|surgery\s*fee|surgical\s*fee|operation\s*fee", "surgeon"),
    (r"anaesth|anesth", "anaesthetist"),
    (r"\bot\b|operation\s*theat|theatre|o\.t\.", "ot"),
    (r"pharmac|medicine|drug", "pharmacy"),
    (r"implant|\biol\b|lens|stent|prosthe|plate|screw", "implants"),
    (r"consumable|disposable|surgical\s*items", "consumables"),
    (r"diagnos|lab|investigation|radiolog|x-?ray|scan|mri|ct\b|ultrasound|pathology|ecg|blood\s*test", "diagnostics"),
]


def classify_item_keywords(description: str) -> dict | None:
    d = description.lower()
    for rx, label in _NON_PAYABLE_RX:
        if re.search(rx, d):
            return {"category": "non_payable", "matched": label, "clause": "5.1", "by": "rule"}
    for rx, cat in _PAYABLE_RX:
        if re.search(rx, d):
            return {"category": cat, "matched": None, "clause": CATEGORIES[cat][0], "by": "rule"}
    return None


def classify_items_llm(descriptions: list[str], plan: str, usage: llm.Usage) -> dict[str, dict]:
    """Ask the LLM to place unknown bill lines, citing a clause. Output is validated."""
    wording = clauses(PLANS[plan]["wording"])
    relevant = {k: wording[k] for k in ("2.1", "4.1", "4.2", "5.1", "5.2") if k in wording}
    prompt = (
        "Classify each hospital bill line into exactly one category, using ONLY these policy clauses:\n"
        + "\n".join(f"[{k}] {v}" for k, v in relevant.items())
        + "\n\nCategories: " + ", ".join(CATEGORIES)
        + "\nReturn JSON {\"items\": [{\"description\": str, \"category\": str, \"clause\": str, "
        "\"quote\": short exact quote from that clause, \"reason\": str}]}.\nLines:\n"
        + "\n".join(f"- {d}" for d in descriptions)
    )
    out = llm.chat_json([{"role": "user", "content": prompt}], vision=False, step="clause_reasoning", usage=usage)
    result = {}
    for it in out.get("items") or []:
        desc, cat, cl = it.get("description"), it.get("category"), str(it.get("clause") or "")
        if desc not in descriptions:
            continue
        quote = str(it.get("quote") or "")
        valid = (
            cat in CATEGORIES
            and cl in wording
            and cl in _ALLOWED_CLAUSES.get(cat, set())  # category and cited clause must agree
            and (not quote or _quote_ok(quote, wording[cl]))
        )
        if valid and cat == "non_payable":
            # 5.1 is a closed list: the model may not invent new non-payables
            valid = any(np in (quote + " " + desc).lower() for np in COMMON["non_payables"])
        if valid:
            result[desc] = {"category": cat, "clause": cl, "quote": quote, "reason": it.get("reason"), "by": "llm"}
    return result


def _quote_ok(quote: str, clause_text: str) -> bool:
    q = re.sub(r"\W+", " ", quote.lower()).strip()
    c = re.sub(r"\W+", " ", clause_text.lower())
    if not q:
        return True
    words = q.split()
    hits = sum(1 for w in words if w in c)
    return hits / len(words) >= 0.8  # paraphrase tolerance; fabricated quotes fail


# ----------------------------------------------------------------------------- conditions

_ACCIDENT_RX = r"fracture|injur|accident|trauma|\brta\b|road\s*traffic|burn|fall|dislocation|laceration|sprain"
_SPECIFIC_RX = {
    "cataract": r"cataract|phaco|\biol\b|lens\s*opacit",
    "inguinal hernia": r"inguinal\s*hernia|hernioplasty|herniorrhaphy|\bhernia\b",
    "knee replacement": r"knee\s*replacement|\btkr\b|arthroplasty.*knee|knee.*arthroplasty",
    "hysterectomy": r"hysterectomy",
    "kidney stones": r"kidney\s*stone|renal\s*(calcul|stone)|nephrolith|urolith|ureteric\s*calcul|\bpcnl\b|\burs\b|lithotripsy",
}
_EXCLUDED_RX = r"cosmetic|aesthetic|self[-\s]*inflicted|suicid|outside\s*india|abroad"
# Common acute illnesses that are none of: accident, a 3.2 specific condition, a 5.2 exclusion.
# Recognising them needs no LLM call; anything not listed here goes to the LLM.
_GENERAL_RX = (r"dengue|typhoid|enteric\s*fever|malaria|pneumonia|bronchitis|gastroenteritis|appendicitis|"
               r"viral\s*fever|chikungunya|urinary\s*tract\s*infection|\buti\b|cellulitis|jaundice|hepatitis|"
               r"covid|influenza|asthma|copd|cholecystitis|pancreatitis|myocardial\s*infarction|angina|stroke|"
               r"sepsis|diarrh|vomiting|dehydration|tuberculosis|pyelonephritis|meningitis|"
               # common day-care treatments (M7) that are not 3.2 conditions or 5.2 exclusions
               r"carcinoma|cancer|chemotherap|chronic\s*kidney|renal\s*failure|\bckd\b|dialysis|tonsil|endoscop|gastritis")


def classify_condition_keywords(diagnosis: str | None, procedure: str | None) -> dict:
    text = f"{diagnosis or ''} {procedure or ''}".lower()
    specific = next((name for name, rx in _SPECIFIC_RX.items() if re.search(rx, text)), None)
    return {
        "accident": bool(re.search(_ACCIDENT_RX, text)),
        "specific_condition": specific,
        "excluded": bool(re.search(_EXCLUDED_RX, text)),
        "known_general": bool(re.search(_GENERAL_RX, text)),
        "by": "rule",
    }


def classify_condition_llm(diagnosis: str | None, procedure: str | None, plan: str, usage: llm.Usage) -> dict | None:
    wording = clauses(PLANS[plan]["wording"])
    rel = {k: wording[k] for k in ("3.1", "3.2", "5.2") if k in wording}
    prompt = (
        "Policy clauses:\n" + "\n".join(f"[{k}] {v}" for k, v in rel.items())
        + f"\n\nDiagnosis: {diagnosis}\nProcedure: {procedure}\n"
        "Answer in JSON: {\"accident\": bool (injury caused by an accident), "
        "\"specific_condition\": one of " + str(COMMON["specific_conditions"]) + " or null, "
        "\"excluded\": bool (clause 5.2 applies), \"clauses\": [clause numbers relied on], \"reason\": str}"
    )
    out = llm.chat_json([{"role": "user", "content": prompt}], vision=False, step="clause_reasoning", usage=usage)
    sc = out.get("specific_condition")
    if sc not in COMMON["specific_conditions"]:
        sc = None
    cited = [c for c in out.get("clauses") or [] if c in wording]
    return {
        "accident": bool(out.get("accident")),
        "specific_condition": sc,
        "excluded": bool(out.get("excluded")),
        "clauses": cited,
        "reason": out.get("reason"),
        "by": "llm",
    }
