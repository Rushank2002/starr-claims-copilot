"""Build the M7 eval cases: synthetic claims for the change request (day-care, non-network, both, cut-off).

    python -m evals.m7.make_cases

Each case is a real member from the core sandbox (so GetPolicy, waiting periods and identity checks run
for real) with a fictional hospital. Documents use the same printed layout as the claims pack, so they go
through the normal OCR -> gate -> rules pipeline. Writes evals/m7/claims/<id>/*.pdf, claims_index.json
and gold_m7.json. Expected amounts are worked by hand in the `why` of each case (and in test_m7.py).
"""
import json
import zlib
from datetime import date
from pathlib import Path

import pymupdf as fitz

HERE = Path(__file__).resolve().parent

# member: (name, sex, dob, policy, plan label, sum insured) as returned by GetPolicy
CASES = [
    {
        "claim_id": "M7C01", "network": True,
        "member": ("Geeta Saxena", "F", date(1955, 1, 8), "STH2400962", "Starr Senior Care", 1_000_000),
        "hospital": "Lakeview Eye Centre", "city": "Pune", "prefix": "LEC",
        "adm": date(2027, 1, 12), "dis": date(2027, 1, 12), "daycare_text": True,
        "diagnosis": "Senile cataract, right eye", "procedure": "Phacoemulsification with IOL (Day Care)",
        "room": ("Day care bed", 6000, 1),
        "lines": [("Day care bed charges", 6000), ("Surgeon fees", 9000), ("OT charges", 5000),
                  ("Lens implant (IOL)", 8000), ("Pharmacy", 1200), ("Documentation charges", 300)],
        "gold": {"decision": "partial", "payable_amount": 23360, "claim_type": "daycare"},
        "before": {"decision": "partial", "payable_amount": 20694},
        "why": "Day-care (text and same date): no 4.1/4.2. 29,500 - 300 (5.1) = 29,200; under the 30,000 cataract "
               "sub-limit; Senior 20% co-pay -> 23,360. Old rules: room 6,000 vs 5,000 cap, 5/6 on room, surgeon, "
               "OT -> 25,867, then 20% -> 20,694.",
    },
    {
        "claim_id": "M7C02", "network": True,
        "member": ("Anita Joshi", "F", date(1976, 11, 8), "STH2401591", "Starr Family Floater", 1_000_000),
        "hospital": "Riverside Kidney Care", "city": "Nashik", "prefix": "RKC",
        "adm": date(2027, 1, 8), "dis": date(2027, 1, 8), "daycare_text": False,
        "diagnosis": "Chronic kidney disease stage 5", "procedure": "Haemodialysis",
        "room": ("Single room", 15000, 1),
        "lines": [("Room rent", 15000), ("Nursing charges", 2000), ("Doctor visit charges", 3000),
                  ("Pharmacy", 4000), ("Diagnostics", 3500), ("Consumables", 1500), ("Attendant charges", 500)],
        "gold": {"decision": "approve", "payable_amount": 29000, "claim_type": "daycare"},
        "before": {"decision": "partial", "payable_amount": 17000},
        "why": "Day-care by same date only (summary does not say day care). Only attendant charges (5.1) "
               "deducted: 500 of 29,500 = 1.7% -> approve. Old rules: room 15,000 vs 6,000, proportion 0.4.",
    },
    {
        "claim_id": "M7C03", "network": False,
        "member": ("Kavita Saxena", "F", date(1985, 5, 25), "STH2400518", "Starr Smart Health", 1_000_000),
        "hospital": "Greenfield Multispeciality Hospital", "city": "Indore", "prefix": "GMH",
        "adm": date(2027, 1, 5), "dis": date(2027, 1, 8), "daycare_text": False,
        "diagnosis": "Dengue fever", "procedure": "Medical Management",
        "room": ("Single room", 8000, 3),
        "lines": [("Room rent", 24000), ("Nursing charges", 3000), ("Doctor visit charges", 4500),
                  ("Pharmacy", 9000), ("Diagnostics", 5000), ("Consumables", 2000), ("Documentation charges", 500)],
        "gold": {"decision": "partial", "payable_amount": 40375, "claim_type": "inpatient"},
        "before": {"decision": "approve", "payable_amount": 47500},
        "why": "Inpatient, room 8,000 within 1% of SI (10,000). 48,000 - 500 = 47,500, non-network 15% -> 40,375.",
    },
    {
        "claim_id": "M7C04", "network": False,
        "member": ("Arvind Kulkarni", "M", date(1955, 4, 3), "STH2402664", "Starr Senior Care", 500_000),
        "hospital": "Hillcrest Cancer Institute", "city": "Nagpur", "prefix": "HCI",
        "adm": date(2027, 1, 20), "dis": date(2027, 1, 20), "daycare_text": True,
        "diagnosis": "Carcinoma colon", "procedure": "Chemotherapy cycle 3 (day-care)",
        "room": ("Day care bed", 4000, 1),
        "lines": [("Day care bed charges", 4000), ("Doctor visit charges", 2500), ("Chemotherapy drugs", 30000),
                  ("Diagnostics", 6000), ("Consumables", 3000), ("Nursing charges", 1500), ("Toiletries", 300)],
        "gold": {"decision": "partial", "payable_amount": 32900, "claim_type": "daycare"},
        "before": {"decision": "partial", "payable_amount": 37600},
        "why": "Day-care + non-network. 47,300 - 300 = 47,000; co-pay 20% + 15% = 35%, capped at 30% -> 32,900.",
    },
    {
        "claim_id": "M7C05", "network": False,
        "member": ("Lalitha Joshi", "F", date(1958, 5, 13), "STH2400814", "Starr Senior Care", 1_000_000),
        "hospital": "Sahyadri City Hospital", "city": "Satara", "prefix": "SCH",
        "adm": date(2027, 1, 10), "dis": date(2027, 1, 14), "daycare_text": False,
        "diagnosis": "Pneumonia", "procedure": "Medical Management",
        "room": ("Single room", 5000, 4),
        "lines": [("Room rent", 20000), ("Nursing charges", 4000), ("Doctor visit charges", 6000),
                  ("Pharmacy", 12000), ("Diagnostics", 6000), ("Consumables", 2000)],
        "gold": {"decision": "partial", "payable_amount": 35000, "claim_type": "inpatient"},
        "before": {"decision": "partial", "payable_amount": 40000},
        "why": "The brief's example: Senior, non-network, 50,000 after deductions; 20% + 15% capped at 30% -> 35,000.",
    },
    {
        "claim_id": "M7C06", "network": False,
        "member": ("Sunita Pillai", "F", date(1960, 10, 17), "STH2400407", "Starr Smart Health", 300_000),
        "hospital": "Northgate Urology Centre", "city": "Aurangabad", "prefix": "NUC",
        "adm": date(2027, 2, 3), "dis": date(2027, 2, 4), "daycare_text": True,
        "diagnosis": "Right renal calculus", "procedure": "ESWL lithotripsy (Day Care)",
        "room": ("Single room", 6000, 1),
        "lines": [("Room rent", 6000), ("Surgeon fees", 15000), ("Anaesthetist fees", 4000), ("OT charges", 8000),
                  ("Pharmacy", 3000), ("Consumables", 2000), ("Telephone charges", 200)],
        "gold": {"decision": "partial", "payable_amount": 28500, "claim_type": "daycare"},
        "before": {"decision": "partial", "payable_amount": 19350},
        "why": "Day-care by text across midnight + non-network + Smart age 66: 38,200 - 200 = 38,000; "
               "10% + 15% = 25% -> 28,500. Kidney stones: 24-month wait met (cover since 2022).",
    },
    {
        "claim_id": "M7C07", "network": False,
        "member": ("Geeta Menon", "F", date(1974, 3, 9), "STH2400074", "Starr Smart Health", 500_000),
        "hospital": "Bayside ENT Clinic", "city": "Thane", "prefix": "BEC",
        "adm": date(2026, 12, 31), "dis": date(2026, 12, 31), "daycare_text": True,
        "diagnosis": "Chronic tonsillitis", "procedure": "Tonsillectomy (Day Care)",
        "room": ("Single room", 7000, 1),
        "lines": [("Room rent", 7000), ("Surgeon fees", 12000), ("OT charges", 5000), ("Pharmacy", 2000),
                  ("Consumables", 1000), ("Documentation charges", 200)],
        "gold": {"decision": "partial", "payable_amount": 20142, "claim_type": "inpatient"},
        "before": {"decision": "partial", "payable_amount": 20142},
        "why": "Cut-off: admitted 31 Dec 2026, so the old rules apply even though it is same-day, says day care and "
               "is non-network: inpatient, room 7,000 vs 5,000 cap, proportion 5/7, no 15% co-pay -> 20,142.",
    },
    {
        "claim_id": "M7C08", "network": True,
        "member": ("Arvind Rao", "M", date(1963, 12, 25), "STH2402812", "Starr Smart Health", 300_000),
        "hospital": "Lakeview Eye Centre", "city": "Pune", "prefix": "LEC",
        "adm": date(2027, 1, 22), "dis": date(2027, 1, 22), "daycare_text": True,
        "diagnosis": "Cataract, left eye", "procedure": "Phacoemulsification with IOL (Day Care)",
        "room": ("Day care bed", 2000, 1),
        "lines": [("Day care bed charges", 2000), ("Surgeon fees", 20000), ("Lens implant (IOL)", 10000),
                  ("Pharmacy", 1500)],
        "gold": {"decision": "reject", "payable_amount": 0, "claim_type": "daycare"},
        "before": {"decision": "reject", "payable_amount": 0},
        "why": "Day-care does not lift waiting periods: cataract needs 24 months, cover started 27 Jan 2026 (3.2).",
    },
]

W, H = 595, 842
FONT = "helv"


def _age(dob: date, on: date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def _money(v: float) -> str:
    return f"{v:,.2f}"


def _text(page, x, y, s, size=11, bold=False):
    page.insert_text((x, y), s, fontsize=size, fontname="hebo" if bold else FONT)


def _right(page, x_right, y, s, size=11):
    page.insert_text((x_right - fitz.get_text_length(s, fontname=FONT, fontsize=size), y), s, fontsize=size, fontname=FONT)


def discharge_pdf(c: dict) -> bytes:
    name, sex, dob, *_ = c["member"]
    doc = fitz.open()
    p = doc.new_page(width=W, height=H)
    _text(p, 60, 70, c["hospital"], 16, bold=True)
    _text(p, 60, 90, f"{c['city']} | Reg. No. MH/{c['prefix']}/2019", 9)
    _text(p, 60, 130, "DISCHARGE SUMMARY", 14, bold=True)
    rows = [("Name:", name), ("Age:", f"{_age(dob, c['adm'])} years"), ("Sex:", sex),
            ("IP No:", f"IP{zlib.crc32(c['claim_id'].encode()) % 900000 + 100000}"),
            ("Date of admission:", c["adm"].isoformat()), ("Date of discharge:", c["dis"].isoformat()),
            ("Diagnosis:", c["diagnosis"]), ("Procedure:", c["procedure"]), ("Treating doctor:", "Dr. S. Kale")]
    y = 170
    for label, value in rows:
        _text(p, 60, y, label)
        _text(p, 200, y, value)
        y += 24
    _text(p, 60, y + 10, "Course in hospital:", bold=True)
    course = (f"Patient admitted for {c['procedure'].split(' (')[0].lower()}. "
              "Procedure uneventful. Discharged in stable condition.")
    if c["daycare_text"]:
        course += " Treated as a day care admission."
    _text(p, 60, y + 34, course, 10)
    _text(p, 60, y + 52, "Review after 7 days.", 10)
    return doc.tobytes()


def bill_pdf(c: dict) -> bytes:
    name, sex, dob, policy, *_ = c["member"]
    doc = fitz.open()
    p = doc.new_page(width=W, height=H)
    _text(p, 60, 70, c["hospital"], 16, bold=True)
    _text(p, 60, 90, f"{c['city']} | GSTIN 27AAACX{zlib.crc32(c['prefix'].encode()) % 9000 + 1000}Q1Z5", 9)
    _text(p, 60, 130, "FINAL BILL INVOICE", 14, bold=True)
    rtype, rate, days = c["room"]
    head = [("Bill No:", f"{c['prefix']}/2027/{zlib.crc32(c['claim_id'].encode()) % 90000 + 10000}"),
            ("Bill Date:", c["dis"].isoformat()), ("Patient:", name),
            ("Age / Sex:", f"{_age(dob, c['adm'])} / {sex}"), ("Policy No:", policy),
            ("Admitted:", c["adm"].isoformat()), ("Discharged:", c["dis"].isoformat()),
            ("Room:", f"{rtype} @ Rs {rate:,}/day x {days}")]
    y = 165
    for label, value in head:
        _text(p, 60, y, label)
        _text(p, 170, y, value)
        y += 20
    y += 16
    p.draw_line((60, y - 14), (535, y - 14))
    _text(p, 60, y, "Particulars", bold=True)
    _right(p, 535, y, "Amount (Rs)")
    y += 24
    for desc, amt in c["lines"]:
        _text(p, 60, y, desc)
        _right(p, 535, y, _money(amt))
        y += 22
    p.draw_line((60, y - 10), (535, y - 10))
    _text(p, 60, y + 10, "TOTAL", 12, bold=True)
    _right(p, 535, y + 10, _money(sum(a for _, a in c["lines"])), 12)
    _text(p, 60, y + 70, "Authorised signatory", 10)
    return doc.tobytes()


def id_pdf(c: dict) -> bytes:
    name, sex, dob, policy, plan, si = c["member"]
    doc = fitz.open()
    p = doc.new_page(width=420, height=260)
    _text(p, 24, 36, "STARR HEALTH INSURANCE", 13, bold=True)
    _text(p, 24, 52, "Member ID card", 9)
    rows = [("Member:", name), ("Policy No:", policy), ("Plan:", plan), ("DOB:", dob.isoformat()),
            ("Sum insured:", f"Rs {si:,}")]
    y = 90
    for label, value in rows:
        _text(p, 24, y, label)
        _text(p, 130, y, value)
        y += 26
    return doc.tobytes()


def main() -> None:
    out = HERE / "claims"
    index, gold = [], []
    for c in CASES:
        d = out / c["claim_id"]
        d.mkdir(parents=True, exist_ok=True)
        files = {"scan_01.pdf": id_pdf(c), "scan_02.pdf": discharge_pdf(c), "scan_03.pdf": bill_pdf(c)}
        for fn, data in files.items():
            (d / fn).write_bytes(data)
        name = c["member"][0]
        index.append({"claim_id": c["claim_id"], "policy_number": c["member"][3], "network": c["network"],
                      "files": list(files)})
        gold.append({
            "claim_id": c["claim_id"], **c["gold"], "fraud_flags": [],
            "patient_name": name, "admission_date": c["adm"].isoformat(), "discharge_date": c["dis"].isoformat(),
            "diagnosis": c["diagnosis"], "total_billed": sum(a for _, a in c["lines"]),
            "network": c["network"], "before": c["before"], "why": c["why"],
        })
    (HERE / "claims_index.json").write_text(json.dumps(index, indent=2))
    (HERE / "gold_m7.json").write_text(json.dumps(gold, indent=2))
    print(f"wrote {len(CASES)} cases to {out}")


if __name__ == "__main__":
    main()
