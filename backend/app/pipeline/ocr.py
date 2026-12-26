"""Tesseract OCR: word boxes (for source highlights) and plain text (for the no-LLM fallback).

Tesseract runs locally inside the container, so it also serves as the on-prem path when no
external model is allowed. Optional: if the binary is absent, callers get None and degrade.
"""
import io
import re
import shutil
from difflib import SequenceMatcher

from PIL import Image

from app.config import get_settings

_available: bool | None = None


def available() -> bool:
    global _available
    if _available is None:
        s = get_settings()
        if not s.ocr_enabled:
            _available = False
        else:
            try:
                import pytesseract

                if s.tesseract_cmd:
                    pytesseract.pytesseract.tesseract_cmd = s.tesseract_cmd
                _available = bool(s.tesseract_cmd or shutil.which("tesseract"))
                if _available:
                    pytesseract.get_tesseract_version()
            except Exception:  # noqa: BLE001
                _available = False
    return _available


def words(jpeg: bytes) -> list[list] | None:
    """Return [[text, x0, y0, x1, y1, line_key, confidence], ...] with coordinates normalised to 0..1."""
    if not available():
        return None
    import pytesseract

    img = Image.open(io.BytesIO(jpeg))
    w, h = img.size
    langs = "eng+hin" if "hin" in _langs() else "eng"
    d = pytesseract.image_to_data(img, lang=langs, output_type=pytesseract.Output.DICT, config="--psm 3")
    out = []
    for i, text in enumerate(d["text"]):
        t = (text or "").strip()
        if not t or float(d["conf"][i]) < 0:
            continue
        x, y, bw, bh = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        key = f'{d["block_num"][i]}.{d["par_num"][i]}.{d["line_num"][i]}'
        out.append([t, round(x / w, 4), round(y / h, 4), round((x + bw) / w, 4), round((y + bh) / h, 4), key,
                    round(float(d["conf"][i]), 1)])
    return _reflow(out)


def _reflow(ws: list[list]) -> list[list]:
    """Re-assign line keys by geometry: Tesseract may split a label column and its value column into
    different blocks. Words are chained left-to-right by vertical overlap, which tolerates skewed scans."""
    lines: list[list[list]] = []
    for w in sorted(ws, key=lambda w: w[1]):
        cy, h = (w[2] + w[4]) / 2, max(w[4] - w[2], 0.004)
        best, best_d = None, None
        for line in lines:
            last = line[-1]
            lcy = (last[2] + last[4]) / 2
            d = abs(lcy - cy)
            if last[3] <= w[1] + 0.01 and d < 0.6 * max(h, last[4] - last[2]) and (best_d is None or d < best_d):
                best, best_d = line, d
        if best is None:
            lines.append([w])
        else:
            best.append(w)
    lines.sort(key=lambda l: (l[0][2] + l[0][4]) / 2)
    out = []
    for n, line in enumerate(lines):
        for w in line:
            out.append([w[0], w[1], w[2], w[3], w[4], f"L{n}", w[6]])
    return out


_lang_cache: list[str] | None = None


def _langs() -> list[str]:
    global _lang_cache
    if _lang_cache is None:
        try:
            import pytesseract

            _lang_cache = pytesseract.get_languages(config="")
        except Exception:  # noqa: BLE001
            _lang_cache = ["eng"]
    return _lang_cache


def lines_text(ws: list[list]) -> str:
    """Text in reading order, one visual line per line; a wide horizontal gap (a column boundary)
    becomes a double space so the parsers can tell label/value columns apart."""
    lines: dict[str, list] = {}
    order: list[str] = []
    for w in ws:
        if len(w) > 6 and 0 <= w[6] < 50 and len(w[0]) <= 2:
            continue  # speck/stray mark (e.g. a lone "2" at 27% before the real age): noise, not text
        if w[5] not in lines:
            order.append(w[5])
        lines.setdefault(w[5], []).append(w)
    out = []
    for key in order:
        ws_ = sorted(lines[key], key=lambda w: w[1])
        text = ws_[0][0]
        for prev, w in zip(ws_, ws_[1:]):
            text += ("  " if w[1] - prev[3] > 0.03 else " ") + w[0]
        out.append(text)
    return "\n".join(out)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def locate(ws: list[list] | None, value) -> list[float] | None:
    """Find the box of a field value on the page: best fuzzy match over runs of consecutive words."""
    if not ws or value in (None, ""):
        return None
    target = _norm(str(value))
    if isinstance(value, (int, float)):
        # amounts are printed as 1,08,000.00 / 108,000.00 ; match on the integer digits
        target = _norm(f"{int(round(float(value)))}")
    if len(target) < 2:
        return None
    best, best_box = 0.0, None
    n = len(ws)
    for i in range(n):
        acc = ""
        for j in range(i, min(i + 8, n)):
            if j > i and ws[j][5] != ws[i][5]:
                break  # stay on one text line
            acc += _norm(ws[j][0])
            cand = acc
            if isinstance(value, (int, float)):
                cand = re.sub(r"00$", "", acc) if acc.endswith("00") and len(acc) > len(target) else acc
            score = SequenceMatcher(None, target, cand).ratio()
            if score > best:
                best = score
                box = ws[i : j + 1]
                best_box = [min(b[1] for b in box), min(b[2] for b in box), max(b[3] for b in box), max(b[4] for b in box)]
            if len(acc) > len(target) + 6:
                break
    return best_box if best >= 0.8 else None
