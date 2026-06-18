"""
ID Classifier test suite.

Usage:
  # Synthetic tests only (no files needed)
  python -m pytest tests/test_id_classifier.py -v

  # Also test against a real file
  python tests/test_id_classifier.py path/to/document.pdf
  python tests/test_id_classifier.py path/to/scan.jpg
"""
import io
import sys
import os
import textwrap

# Allow running directly without installing the package
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from PIL import Image, ImageDraw, ImageFont
from app.services.id_classifier import extract_id_pages, _ocr_image_bytes, _is_id_text


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_text_image(text: str, size=(800, 600), angle: int = 0) -> bytes:
    """Create a white PNG with the given text drawn on it, optionally rotated."""
    img = Image.new('RGB', size, color='white')
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), text, fill='black')
    if angle:
        img = img.rotate(angle, expand=True)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _make_id_image(angle: int = 0) -> bytes:
    """Synthetic SA ID page image with key identifiers."""
    text = textwrap.dedent("""\
        REPUBLIC OF SOUTH AFRICA
        DEPARTMENT OF HOME AFFAIRS
        IDENTITY DOCUMENT

        Surname: DLAMINI
        Forenames: THABO SIPHO
        ID Number: 8501015800086
        Date of Birth: 1985-01-01
        Sex: M
        Citizenship: RSA
    """)
    return _make_text_image(text, angle=angle)


def _make_non_id_image() -> bytes:
    """Synthetic page that is clearly NOT an ID document."""
    text = textwrap.dedent("""\
        INSTALMENT SALE AGREEMENT
        Agreement Number: ISA-2024-00123
        Monthly Instalment: R 3,500.00
        Vehicle: Toyota Corolla 2022
        VIN: AHTEB58G507034521
    """)
    return _make_text_image(text)


def _make_pdf_from_images(*images: bytes) -> bytes:
    """Combine multiple PNG byte blobs into a single multi-page PDF."""
    from pypdf import PdfWriter, PdfReader
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader

    writer = PdfWriter()
    for img_bytes in images:
        buf = io.BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=A4)
        w, h = A4
        # ImageReader wraps BytesIO so reportlab doesn't try os.path.splitext on it
        c.drawImage(ImageReader(io.BytesIO(img_bytes)), 0, 0, width=w, height=h,
                    preserveAspectRatio=True)
        c.showPage()
        c.save()
        reader = PdfReader(io.BytesIO(buf.getvalue()))
        writer.add_page(reader.pages[0])

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestIsIdText:
    def test_sa_id_number(self):
        assert _is_id_text("8501015800086")

    def test_republic_of_south_africa(self):
        assert _is_id_text("Republic of South Africa")

    def test_department_home_affairs(self):
        assert _is_id_text("Department of Home Affairs")

    def test_identity_document(self):
        assert _is_id_text("IDENTITY DOCUMENT")

    def test_surname_forenames_layout(self):
        assert _is_id_text("Surname: DLAMINI\nForenames: THABO")

    def test_afrikaans_id(self):
        assert _is_id_text("Identiteitsdokument")

    def test_drivers_licence(self):
        assert _is_id_text("Driver's Licence")

    def test_non_id_text(self):
        assert not _is_id_text("Instalment Sale Agreement R3500 Toyota Corolla VIN 123")

    def test_empty_string(self):
        assert not _is_id_text("")


class TestOcrImageBytes:
    def test_detects_id_text_upright(self):
        img = _make_id_image(angle=0)
        text = _ocr_image_bytes(img)
        print(f"\n[OCR 0°] extracted: {text[:120]!r}")
        assert _is_id_text(text), f"Expected ID text, got: {text[:200]!r}"

    def test_detects_id_text_rotated_90(self):
        img = _make_id_image(angle=90)
        text = _ocr_image_bytes(img)
        print(f"\n[OCR 90°] extracted: {text[:120]!r}")
        assert _is_id_text(text), f"Expected ID text at 90°, got: {text[:200]!r}"

    def test_detects_id_text_rotated_180(self):
        img = _make_id_image(angle=180)
        text = _ocr_image_bytes(img)
        print(f"\n[OCR 180°] extracted: {text[:120]!r}")
        assert _is_id_text(text), f"Expected ID text at 180°, got: {text[:200]!r}"

    def test_detects_id_text_rotated_270(self):
        img = _make_id_image(angle=270)
        text = _ocr_image_bytes(img)
        print(f"\n[OCR 270°] extracted: {text[:120]!r}")
        assert _is_id_text(text), f"Expected ID text at 270°, got: {text[:200]!r}"

    def test_non_id_image_not_matched(self):
        img = _make_non_id_image()
        text = _ocr_image_bytes(img)
        print(f"\n[OCR non-ID] extracted: {text[:120]!r}")
        assert not _is_id_text(text), f"Non-ID page should not match, got: {text[:200]!r}"


class TestExtractIdPages:
    def test_single_page_id_image(self):
        img = _make_id_image()
        result = extract_id_pages(img, "id_scan.png")
        assert result is not None, "Should return a PDF for an ID image"

    def test_single_page_non_id_image(self):
        img = _make_non_id_image()
        result = extract_id_pages(img, "contract.png")
        assert result is None, "Should return None for a non-ID image"

    def test_combined_pdf_extracts_only_id_page(self):
        non_id = _make_non_id_image()
        id_page = _make_id_image()
        combined = _make_pdf_from_images(non_id, id_page, non_id)
        result = extract_id_pages(combined, "combined.pdf")
        assert result is not None, "Should find ID page in combined PDF"
        # Extracted PDF should be smaller than original (only 1 of 3 pages)
        assert len(result) < len(combined), "Extracted PDF should be smaller than source"

    def test_pure_non_id_pdf_returns_none(self):
        non_id = _make_non_id_image()
        pdf = _make_pdf_from_images(non_id, non_id)
        result = extract_id_pages(pdf, "contract.pdf")
        assert result is None, "Should return None when no ID pages found"

    def test_unsupported_extension_returns_none(self):
        result = extract_id_pages(b"dummy", "document.docx")
        assert result is None

    def test_rotated_id_in_pdf(self):
        """A scanned ID uploaded sideways should still be found."""
        id_rotated = _make_id_image(angle=90)
        non_id = _make_non_id_image()
        pdf = _make_pdf_from_images(non_id, id_rotated)
        result = extract_id_pages(pdf, "sideways_scan.pdf")
        assert result is not None, "Should find rotated ID page in PDF"


# ── CLI mode: test against a real file ───────────────────────────────────────

def _test_real_file(path: str):
    print(f"\n{'='*60}")
    print(f"Testing real file: {path}")
    print('='*60)

    with open(path, 'rb') as f:
        data = f.read()

    filename = os.path.basename(path)
    result = extract_id_pages(data, filename)

    if result is None:
        print("RESULT: No ID pages found")
    else:
        out_path = path + ".id_extracted.pdf"
        with open(out_path, 'wb') as f:
            f.write(result)
        print(f"RESULT: ID pages extracted → {out_path}  ({len(result):,} bytes)")


if __name__ == '__main__':
    if len(sys.argv) > 1:
        for arg in sys.argv[1:]:
            _test_real_file(arg)
    else:
        print("No file path given. Run with: python tests/test_id_classifier.py path/to/file.pdf")
        print("For automated tests run: python -m pytest tests/test_id_classifier.py -v")
