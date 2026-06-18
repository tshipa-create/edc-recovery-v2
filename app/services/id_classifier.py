"""
ID Document Classifier — page-level extraction.

For a given file (PDF or image), identifies pages that are South African
identity documents (ID card, passport, driver's licence) and returns ONLY
those pages as a new PDF.

Handles:
  - Digital PDFs (selectable text)  → pdfplumber per page
  - Scanned / image-based PDFs      → pypdfium2 renders each page → PaddleOCR
  - Single images (jpg, png, etc.)  → PaddleOCR directly
  - Combined PDFs with mixed docs   → extracts only the ID page(s)
  - Rotated scans                   → PaddleOCR angle classifier handles automatically

OCR strategy (in order):
  1. PaddleOCR (primary) — handles scanned/low-quality docs, built-in rotation correction
  2. Tesseract (fallback) — used if PaddleOCR is unavailable or raises an exception

POPIA: only identified ID pages leave this function. All other pages in a
combined PDF are discarded before the document reaches Mobalyz.

Docker image must include:
  apt-get install -y libgomp1 libglib2.0-0

Python deps:
  paddlepaddle, paddleocr, pytesseract (fallback), pdfplumber, pypdfium2, pypdf, Pillow
"""
import io
import re
from typing import List, Optional

from app.utils.logging_config import CustomLogger

logger = CustomLogger('IDClassifier')

# ── PaddleOCR lazy singleton ──────────────────────────────────────────────────
# Initialised once on first use so import-time is fast. PaddleOCR downloads
# ~150 MB of model weights on first run; in Docker these are pre-baked during
# image build (see Dockerfile RUN python -c "from paddleocr import PaddleOCR…").
_paddle_ocr = None

def _get_paddle_ocr():
    global _paddle_ocr
    if _paddle_ocr is None:
        try:
            from paddleocr import PaddleOCR
            # use_angle_cls=True — built-in 0°/180° classifier (replaces manual rotation loop)
            # det+rec models handle skew, low-contrast, and textured backgrounds far better
            # than Tesseract on scanned documents.
            _paddle_ocr = PaddleOCR(
                use_angle_cls=True,   # built-in 0°/180° rotation classifier
                lang='en',
                use_gpu=False,
                show_log=False,
            )
            logger.log_info("PaddleOCR initialised")
        except Exception as e:
            logger.log_warning("PaddleOCR unavailable, will fall back to Tesseract", error=str(e))
    return _paddle_ocr

# ── SA identity document text patterns ───────────────────────────────────────
_PATTERNS = [
    re.compile(r'\b\d{13}\b'),                                # 13-digit SA ID number
    re.compile(r'republic\s+of\s+south\s+africa', re.I),
    re.compile(r'republiek\s+van\s+suid.afrika', re.I),
    re.compile(r'identity\s+doc(ument)?', re.I),
    re.compile(r'identiteitsdokument', re.I),
    re.compile(r'\bpassport\b', re.I),
    re.compile(r'\bpaspoort\b', re.I),
    re.compile(r"driver'?s?\s+licen[cs]e", re.I),
    re.compile(r'\bdriving\s+licen[cs]e?\b', re.I),
    re.compile(r'bestuurslisensie', re.I),
    re.compile(r'\bdepartment\s+of\s+home\s+affairs\b', re.I),
    re.compile(r'\bdepartement\s+van\s+binnelandse\s+sake\b', re.I),
    re.compile(r'\bdepartment\s+of\s+transport\b', re.I),       # driver's licence issuer
    re.compile(r'\bnational\s+traffic\s+information\s+system\b', re.I),
    re.compile(r'\bnatIS\b'),                                    # NaTIS acronym on DL
    re.compile(r'\bid\s+number\b', re.I),
    re.compile(r'\bidentity\s+number\b', re.I),
    re.compile(r'\bsurname\b.*\bforenames?\b', re.I | re.S),    # typical ID card layout
]

_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.webp'}

# Minimum chars for OCR to be considered "found something"
_MIN_TEXT_CHARS = 30


def _ext(filename: str) -> str:
    return ('.' + filename.rsplit('.', 1)[-1]).lower() if '.' in filename else ''


def _is_id_text(text: str) -> bool:
    return any(p.search(text) for p in _PATTERNS)


def _ocr_image_bytes(image_bytes: bytes) -> str:
    """
    Run OCR on raw image bytes.

    Primary: PaddleOCR
      - Built-in angle classifier handles rotated scans automatically.
      - Detection + recognition pipeline is significantly more robust on
        scanned SA documents (green ID book background, laminated smart ID
        card, low-DPI scans) than Tesseract.
      - Returns as soon as any text is extracted.

    Fallback: Tesseract (if PaddleOCR is unavailable or raises an exception)
      - Tries 4 rotations × 2 PSM configs as before.
    """
    # ── Primary: PaddleOCR ────────────────────────────────────────────────────
    # PaddleOCR's built-in angle classifier (cls=True) handles 0° vs 180° only.
    # To cover all four orientations we run two passes:
    #   Pass 1 — original orientation  → cls covers 0° and 180°
    #   Pass 2 — pre-rotated 90°       → cls covers 90° and 270°
    # We return as soon as a pass produces ID text, so the second pass only
    # runs when the first finds nothing.
    ocr = _get_paddle_ocr()
    if ocr is not None:
        try:
            import numpy as np
            from PIL import Image

            base_img = Image.open(io.BytesIO(image_bytes)).convert('RGB')

            for pre_rotate in (0, 90):
                img = base_img.rotate(pre_rotate, expand=True) if pre_rotate else base_img
                img_array = np.array(img)

                result = ocr.ocr(img_array, cls=True)

                # result structure: list of pages → list of boxes → [bbox, (text, score)]
                # PaddleOCR returns None (or [None]) when nothing is detected.
                texts: List[str] = []
                if result:
                    for page in result:
                        if not page:
                            continue
                        for line in page:
                            try:
                                texts.append(line[1][0])
                            except (IndexError, TypeError):
                                pass

                extracted = ' '.join(texts)
                if _is_id_text(extracted):
                    if pre_rotate:
                        logger.log_info("PaddleOCR: ID found after pre-rotate", angle=pre_rotate)
                    return extracted

            # Neither pass matched ID patterns — return whatever the last pass got
            logger.log_info("PaddleOCR found no ID text on this page", chars=len(extracted))
            return extracted

        except Exception as e:
            logger.log_warning("PaddleOCR failed, falling back to Tesseract", error=str(e))

    # ── Fallback: Tesseract ───────────────────────────────────────────────────
    try:
        import pytesseract
        from PIL import Image, ImageEnhance

        img = Image.open(io.BytesIO(image_bytes)).convert('L')
        img = ImageEnhance.Contrast(img).enhance(1.8)

        best = ''
        for angle in (0, 90, 180, 270):
            rotated = img.rotate(angle, expand=True) if angle else img
            for config in ('--oem 3 --psm 3', '--oem 3 --psm 11'):
                try:
                    text = pytesseract.image_to_string(rotated, lang='eng+afr', config=config)
                    if _is_id_text(text):
                        logger.log_info("Tesseract fallback: ID found", angle=angle, config=config)
                        return text
                    if len(text.strip()) > len(best.strip()):
                        best = text
                except Exception:
                    pass
        return best

    except Exception as e:
        logger.log_warning("Tesseract fallback also failed", error=str(e))
        return ''


def _render_pdf_page_to_image(pdf_bytes: bytes, page_index: int) -> Optional[bytes]:
    """Render a single PDF page to PNG bytes using pypdfium2."""
    try:
        import pypdfium2 as pdfium
        doc    = pdfium.PdfDocument(pdf_bytes)
        page   = doc[page_index]
        bitmap = page.render(scale=3.0)           # ~216 DPI — better OCR quality
        buf    = io.BytesIO()
        bitmap.to_pil().save(buf, format='PNG')
        return buf.getvalue()
    except Exception as e:
        logger.log_warning("PDF page render failed", page=page_index, error=str(e))
        return None


def _text_for_pdf_page(pdf_bytes: bytes, page_index: int) -> str:
    """
    Extract text from a single PDF page.
    First tries pdfplumber (fast, no OCR).
    If no text found or pdfplumber can't read this page (e.g. scanned PDF that
    pdfplumber opens with 0 pages), falls back to pypdfium2 render + Tesseract.
    """
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            if page_index < len(pdf.pages):
                text = pdf.pages[page_index].extract_text() or ''
                if text.strip():
                    return text
    except Exception as e:
        logger.log_warning("pdfplumber failed", page=page_index, error=str(e))

    # Scanned page or pdfplumber couldn't enumerate pages — render and OCR
    img_bytes = _render_pdf_page_to_image(pdf_bytes, page_index)
    if img_bytes:
        return _ocr_image_bytes(img_bytes)
    return ''


def _page_count(pdf_bytes: bytes) -> int:
    """
    Return the number of pages in a PDF.

    Tries pdfplumber first. If pdfplumber opens the file but reports 0 pages
    (happens with some scanned PDFs it can't parse), falls back to pypdfium2.
    """
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            n = len(pdf.pages)
            if n > 0:
                return n
    except Exception:
        pass

    try:
        import pypdfium2 as pdfium
        return len(pdfium.PdfDocument(pdf_bytes))
    except Exception:
        return 0


def _extract_pages(pdf_bytes: bytes, page_indices: List[int]) -> bytes:
    """
    Build a new PDF containing only the specified pages (0-indexed).
    Uses pypdf for page extraction.
    """
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    for i in page_indices:
        if i < len(reader.pages):
            writer.add_page(reader.pages[i])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


# ── Public API ────────────────────────────────────────────────────────────────

def extract_id_pages(raw_bytes: bytes, filename: str) -> Optional[bytes]:
    """
    Given a file (PDF or image), find all pages that are SA identity documents
    and return them as a new PDF containing only those pages.

    Returns:
      bytes — a PDF of the identified ID page(s) only
      None  — no ID pages found in this file
    """
    ext = _ext(filename)

    # ── Image file ────────────────────────────────────────────────────────────
    if ext in _IMAGE_EXTENSIONS:
        text = _ocr_image_bytes(raw_bytes)
        if _is_id_text(text):
            logger.log_info("Image identified as ID document", filename=filename)
            return _image_to_single_page_pdf(raw_bytes, filename)
        logger.log_info("Image not identified as ID document", filename=filename)
        return None

    # ── PDF file ──────────────────────────────────────────────────────────────
    if ext == '.pdf':
        total_pages = _page_count(raw_bytes)
        if total_pages == 0:
            logger.log_warning("Could not determine PDF page count", filename=filename)
            return None

        id_pages: List[int] = []
        for i in range(total_pages):
            text = _text_for_pdf_page(raw_bytes, i)
            if _is_id_text(text):
                id_pages.append(i)
                logger.log_info(
                    "ID page found",
                    filename=filename,
                    page=i + 1,
                    total=total_pages,
                )

        if not id_pages:
            logger.log_info("No ID pages found in PDF", filename=filename, pages=total_pages)
            return None

        if len(id_pages) == total_pages:
            logger.log_info("Entire PDF is ID document", filename=filename)
            return raw_bytes

        extracted = _extract_pages(raw_bytes, id_pages)
        logger.log_info(
            "Extracted ID pages from combined PDF",
            filename=filename,
            id_pages=[p + 1 for p in id_pages],
            total_pages=total_pages,
            extracted_size=len(extracted),
        )
        return extracted

    logger.log_warning("Unsupported file type", filename=filename, ext=ext)
    return None


def _image_to_single_page_pdf(image_bytes: bytes, filename: str) -> bytes:
    """Convert an image file to a single-page PDF."""
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4

    buf = io.BytesIO()
    c   = canvas.Canvas(buf, pagesize=A4)
    pw, ph = A4
    margin = 20

    try:
        from PIL import Image as PILImage
        img    = PILImage.open(io.BytesIO(image_bytes))
        iw, ih = img.size
        scale  = min((pw - 2 * margin) / iw, (ph - 2 * margin) / ih)
        dw, dh = iw * scale, ih * scale
        x      = (pw - dw) / 2
        y      = (ph - dh) / 2
        c.drawImage(io.BytesIO(image_bytes), x, y, width=dw, height=dh,
                    preserveAspectRatio=True, mask='auto')
    except Exception:
        c.setFont("Helvetica", 12)
        c.drawString(margin, ph / 2, f"[Image: {filename}]")

    c.showPage()
    c.save()
    return buf.getvalue()
