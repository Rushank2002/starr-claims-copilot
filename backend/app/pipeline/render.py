"""Turn uploaded files (PDF / JPEG / PNG / HEIC-as-JPEG) into normalised page images."""
import io
from dataclasses import dataclass

import imagehash
from PIL import Image, ImageOps

MAX_SIDE = 2000
PDF_DPI = 150


@dataclass
class RenderedPage:
    page_no: int
    jpeg: bytes
    width: int
    height: int
    phash: str


def sniff_type(data: bytes, filename: str = "") -> str:
    if data[:5] == b"%PDF-":
        return "application/pdf"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    name = filename.lower()
    if name.endswith(".pdf"):
        return "application/pdf"
    return "application/octet-stream"


def _normalise(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if max(img.size) > MAX_SIDE:
        img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    return img.convert("RGB")


def _to_page(img: Image.Image, page_no: int) -> RenderedPage:
    img = _normalise(img)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85, optimize=True)
    return RenderedPage(page_no, buf.getvalue(), img.width, img.height, str(imagehash.phash(img)))


def render(data: bytes, content_type: str) -> list[RenderedPage]:
    if content_type == "application/pdf":
        import pymupdf  # imported lazily: native library

        pages = []
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            for i, page in enumerate(doc, start=1):
                pix = page.get_pixmap(dpi=PDF_DPI)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                pages.append(_to_page(img, i))
        return pages
    img = Image.open(io.BytesIO(data))
    frames = []
    try:
        i = 0
        while True:
            img.seek(i)
            frames.append(_to_page(img.copy(), i + 1))
            i += 1
    except EOFError:
        pass
    return frames


def phash_distance(a: str, b: str) -> int:
    return imagehash.hex_to_hash(a) - imagehash.hex_to_hash(b)
