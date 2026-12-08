"""Page text extraction: PDF text layer when present, otherwise local OCR.

Everything runs on this machine (PyMuPDF + RapidOCR/ONNX with bundled models).
Each page becomes a list of lines with a normalised bounding box (0..1) so
field extraction can pair labels with values by position.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pymupdf

log = logging.getLogger("docs")

TEXT_MIN_CHARS = 50          # below this the page is treated as an image
OCR_DPI, OCR_RETRY_DPI = 150, 300
LOW_CONF = 0.85
TITLE_WORDS = ("BILL OF LADING", "COMMERCIAL INVOICE", "PACKING LIST", "CUSTOMS DECLARATION",
               "DELIVERY ORDER", "PERMIT", "NOTICE", "KAD PENGENALAN", "MYKAD")


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]  # x0, y0, x1, y1 normalised to page size
    conf: float = 1.0


@dataclass
class PageText:
    page_no: int
    method: str                # "text" | "ocr"
    rotation: int = 0          # degrees applied before OCR
    dpi: int | None = None
    lines: list[Line] = field(default_factory=list)
    preprocess: str = "none"   # image enhancement used for OCR (redaction must re-apply rotation/dpi)

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    @property
    def mean_conf(self) -> float:
        return float(np.mean([l.conf for l in self.lines])) if self.lines else 0.0

    def to_json(self) -> dict:
        d = asdict(self)
        d["mean_conf"] = round(self.mean_conf, 4)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "PageText":
        lines = [Line(l["text"], tuple(l["bbox"]), l.get("conf", 1.0)) for l in d["lines"]]
        return cls(d["page_no"], d["method"], d.get("rotation", 0), d.get("dpi"), lines,
                   d.get("preprocess", "none"))


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- text layer -------------------------------------------------------------
def _text_layer(page: pymupdf.Page) -> list[Line]:
    w, h = page.rect.width, page.rect.height
    out = []
    for block in page.get_text("dict")["blocks"]:
        for ln in block.get("lines", []):
            txt = " ".join(s["text"] for s in ln["spans"]).strip()
            if txt:
                x0, y0, x1, y1 = ln["bbox"]
                out.append(Line(txt, (x0 / w, y0 / h, x1 / w, y1 / h)))
    return sorted(out, key=lambda l: (round(l.bbox[1], 3), l.bbox[0]))


# --- OCR --------------------------------------------------------------------
_engine = None


def _ocr_engine():
    global _engine
    if _engine is None:
        logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        from rapidocr import RapidOCR
        _engine = RapidOCR()
    return _engine


def render(page: pymupdf.Page, dpi: int) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, 3).copy()


def _ocr_lines(img: np.ndarray) -> list[Line]:
    r = _ocr_engine()(img)
    if r.boxes is None or r.txts is None:
        return []
    h, w = img.shape[:2]
    out = []
    for box, txt, sc in zip(r.boxes, r.txts, r.scores):
        xs, ys = box[:, 0], box[:, 1]
        out.append(Line(str(txt).strip(), (float(xs.min() / w), float(ys.min() / h),
                                           float(xs.max() / w), float(ys.max() / h)), float(sc)))
    return sorted([l for l in out if l.text], key=lambda l: (round(l.bbox[1], 2), l.bbox[0]))


def _score(lines: list[Line]) -> float:
    return sum(l.conf * len(l.text) for l in lines)


def _tall_ratio(lines: list[Line]) -> float:
    if not lines:
        return 0.0
    tall = sum(1 for l in lines if (l.bbox[3] - l.bbox[1]) > 1.5 * (l.bbox[2] - l.bbox[0]))
    return tall / len(lines)


def _title_at_bottom(lines: list[Line]) -> bool:
    for l in lines:
        if any(t in l.text.upper() for t in TITLE_WORDS):
            return l.bbox[1] > 0.6
    return False


def _title_at_top(lines: list[Line]) -> bool:
    return any(l.bbox[1] <= 0.3 and any(t in l.text.upper() for t in TITLE_WORDS) for l in lines)


def ocr_page(page: pymupdf.Page, page_no: int) -> PageText:
    """OCR with orientation handling: 90/270 via text-box shape, 180 via title position."""
    dpi = OCR_DPI
    img = render(page, dpi)
    lines, rot = _ocr_lines(img), 0
    # Try other orientations when the page looks sideways (tall boxes), upside down (title at
    # the bottom) or has no recognisable title at the top (upside-down text often reads as noise).
    if not lines or _tall_ratio(lines) > 0.3 or _title_at_bottom(lines) or not _title_at_top(lines):
        def rank(c):
            # upright = title at the top AND mostly horizontal text boxes (the OCR model can read
            # sideways text, so a title alone does not prove the orientation - eval finding)
            return (_title_at_top(c) and _tall_ratio(c) <= 0.3, _tall_ratio(c) <= 0.3,
                    -1 if _title_at_bottom(c) else _score(c))
        best = (rank(lines), 0, lines)
        for k in (1, 2, 3):  # np.rot90 counter-clockwise by 90*k
            cand = _ocr_lines(np.ascontiguousarray(np.rot90(img, k)))
            if rank(cand) > best[0]:
                best = (rank(cand), k * 90, cand)
        _, rot, lines = best
    preprocess = "none"
    if lines and np.mean([l.conf for l in lines]) < LOW_CONF:
        # Poor scans: retry at higher resolution. (Otsu/CLAHE were tested and rejected:
        # higher confidence but they dropped ~85% of lines and every valid identifier.)
        retry = _ocr_lines(np.ascontiguousarray(np.rot90(render(page, OCR_RETRY_DPI), rot // 90)))
        if _score(retry) > _score(lines):
            lines, dpi, preprocess = retry, OCR_RETRY_DPI, "dpi300"
    return PageText(page_no, "ocr", rot, dpi, lines, preprocess)


def extract_pdf(path: Path) -> list[PageText]:
    pages = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            if len(page.get_text().strip()) >= TEXT_MIN_CHARS:
                pages.append(PageText(i, "text", 0, None, _text_layer(page)))
            else:
                pages.append(ocr_page(page, i))
    return pages
