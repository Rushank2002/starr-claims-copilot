"""Merge page-level extractions into one claim record.

Every claim-level field keeps `sources`: the pages (and boxes, when OCR found them) it was read
from, plus every other page's reading of the same field. That is what lets an officer click a
field and see where the number came from, and what fraud checks use to compare documents.
"""
from app.pipeline import ocr

# Which document is most authoritative for each field (first wins; others are kept as evidence).
PRIORITY = {
    "patient_name": ["discharge", "bill", "id", "prescription", "lab", "other"],
    "age": ["discharge", "bill", "id", "lab", "prescription", "other"],
    "sex": ["discharge", "bill", "id", "other"],
    "dob": ["id", "other"],
    "policy_number": ["bill", "id", "discharge", "other"],
    "sum_insured": ["id"],
    "plan": ["id"],
    "hospital_name": ["bill", "discharge", "prescription", "lab"],
    "admission_date": ["discharge", "bill", "other"],
    "discharge_date": ["discharge", "bill", "other"],
    "diagnosis": ["discharge", "bill", "prescription", "other"],
    "icd_code": ["discharge", "bill"],
    "procedure": ["discharge", "bill", "prescription"],
    "bill_number": ["bill"],
    "bill_date": ["bill"],
}


def _same(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() == b.strip().lower()
    return a == b


def consolidate(pages: list[dict]) -> dict:
    """pages: [{id, seq, doc_type, extraction, ocr_words, duplicate_of}] -> fields dict."""
    live = [p for p in pages if p.get("extraction") and not p.get("duplicate_of")]
    fields: dict = {}
    for key, order in PRIORITY.items():
        readings = []
        for p in live:
            v = p["extraction"].get(key)
            if v in (None, ""):
                continue
            readings.append(
                {
                    "page_id": p["id"],
                    "seq": p["seq"],
                    "doc_type": p["doc_type"],
                    "value": v,
                    "box": ocr.locate(p.get("ocr_words"), v),
                }
            )
        rank = {d: i for i, d in enumerate(order)}
        readings.sort(key=lambda r: (rank.get(r["doc_type"], 99), r["seq"]))
        value = readings[0]["value"] if readings else None
        conflict = any(not _same(r["value"], value) for r in readings[1:])
        fields[key] = {"value": value, "sources": readings, "conflict": conflict}

    # ---- bills: dedupe by bill number, then merge line items
    bills = [p for p in live if p["doc_type"] == "bill"]
    groups: dict[str, list[dict]] = {}
    for b in bills:
        key = (b["extraction"].get("bill_number") or f"page-{b['seq']}").upper().replace(" ", "")
        groups.setdefault(key, []).append(b)
    primary_bills = [g[0] for g in groups.values()]
    repeated_bills = {k: [p["seq"] for p in g] for k, g in groups.items() if len(g) > 1}

    line_items = []
    total_printed = 0.0
    any_total = False
    room = None
    for b in primary_bills:
        ex = b["extraction"]
        for idx, it in enumerate(ex.get("line_items") or []):
            line_items.append(
                {
                    "id": f"{b['seq']}-{idx}",
                    "description": it["description"],
                    "amount": it["amount"],
                    "page_id": b["id"],
                    "seq": b["seq"],
                    "bill_number": ex.get("bill_number"),
                    "box": ocr.locate(b.get("ocr_words"), it["description"]),
                }
            )
        if ex.get("total") is not None:
            total_printed += ex["total"]
            any_total = True
        if ex.get("room") and room is None:
            room = {**ex["room"], "page_id": b["id"], "seq": b["seq"]}

    items_sum = round(sum(i["amount"] for i in line_items), 2)
    total_sources = [
        {"page_id": b["id"], "seq": b["seq"], "doc_type": "bill", "value": b["extraction"].get("total"),
         "box": ocr.locate(b.get("ocr_words"), b["extraction"].get("total"))}
        for b in primary_bills if b["extraction"].get("total") is not None
    ]
    fields["total_billed"] = {
        # The amount billed is what the lines add up to; a printed TOTAL that disagrees is evidence of
        # tampering (total_mismatch flag), not the bill. Fall back to the printed total if no lines were read.
        "value": items_sum if line_items else (round(total_printed, 2) if any_total else None),
        "printed_total": round(total_printed, 2) if any_total else None,
        "sources": total_sources,
        "conflict": False,
        "items_sum": items_sum,
    }
    fields["line_items"] = line_items
    fields["room"] = room
    fields["bills"] = [
        {"page_id": b["id"], "seq": b["seq"], "bill_number": b["extraction"].get("bill_number"),
         "hospital_name": b["extraction"].get("hospital_name"), "total": b["extraction"].get("total"),
         "items_sum": round(sum(i["amount"] for i in b["extraction"].get("line_items") or []), 2),
         "patient_name": b["extraction"].get("patient_name"),
         "admission_date": b["extraction"].get("admission_date"),
         "discharge_date": b["extraction"].get("discharge_date")}
        for b in primary_bills
    ]
    fields["repeated_bills"] = repeated_bills
    fields["page_types"] = {str(p["seq"]): p["doc_type"] for p in pages}
    fields["anomalies"] = [
        {"seq": p["seq"], "text": a} for p in live for a in (p["extraction"].get("anomalies") or [])
    ]
    return fields


def value(fields: dict | None, key: str):
    if not fields:
        return None
    f = fields.get(key)
    return f.get("value") if isinstance(f, dict) else f
