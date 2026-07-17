import pytest

from file_watcher.config import WatcherConfig
from file_watcher.dependency_check import DependencyAvailability
from file_watcher.extractors import pdf_extractor
from file_watcher.models import ExtractionMethod, ExtractionStatus
from tests.fixture_builders import make_corrupt, make_pdf_encrypted, make_pdf_scanned, make_pdf_text_layer

CONFIG = WatcherConfig()
WITH_TESSERACT = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=True)
NO_TESSERACT = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=False)


def test_text_layer_pdf_extracts_directly(tmp_path):
    path = make_pdf_text_layer(tmp_path / "doc.pdf", pages=3)
    outcome = pdf_extractor.extract(path, CONFIG, NO_TESSERACT)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.extraction_method == ExtractionMethod.PDF_TEXT_LAYER
    assert outcome.page_count == 3
    assert "body content of page 1" in outcome.text
    assert "body content of page 2" in outcome.text


def test_text_layer_pdf_strips_repeated_header_footer(tmp_path):
    path = make_pdf_text_layer(tmp_path / "doc.pdf", pages=4)
    outcome = pdf_extractor.extract(path, CONFIG, NO_TESSERACT)
    # "Running Header - Page N of 4" recurs on every page (digits normalized) -> stripped
    assert "Running Header" not in outcome.text
    assert "Confidential Footer Text" not in outcome.text
    assert "body content" in outcome.text


def test_scanned_pdf_without_tesseract_reports_unavailable(tmp_path):
    path = make_pdf_scanned(tmp_path / "scan.pdf", pages=1)
    outcome = pdf_extractor.extract(path, CONFIG, NO_TESSERACT)
    assert outcome.status == ExtractionStatus.UNAVAILABLE


def test_scanned_pdf_with_ocr_disabled_reports_unavailable_even_with_tesseract(tmp_path):
    path = make_pdf_scanned(tmp_path / "scan.pdf", pages=1)
    config = WatcherConfig(ocr_enabled=False)
    outcome = pdf_extractor.extract(path, config, WITH_TESSERACT)
    assert outcome.status == ExtractionStatus.UNAVAILABLE
    assert any("OCR is disabled" in e for e in outcome.errors)


def test_scanned_pdf_falls_back_to_ocr(tmp_path, monkeypatch):
    path = make_pdf_scanned(tmp_path / "scan.pdf", pages=2, text="SCANNED PAGE CONTENT")

    import pytesseract

    # Long, page-varying text -- realistic OCR body content, not a short
    # line that the running-header/footer heuristic would (correctly) strip.
    counter = {"n": 0}

    def fake_image_to_string(img, timeout=None):
        counter["n"] += 1
        return f"This scanned page contains unique body content that identifies it as page number {counter['n']} of the document.\n"

    monkeypatch.setattr(pytesseract, "image_to_string", fake_image_to_string)
    monkeypatch.setattr(
        pytesseract, "image_to_data", lambda img, output_type=None, timeout=None: {"text": ["SCANNED", "PAGE", "CONTENT"], "conf": [92, 88, 90]}
    )

    outcome = pdf_extractor.extract(path, CONFIG, WITH_TESSERACT)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.extraction_method == ExtractionMethod.PDF_OCR
    assert outcome.quality == "ocr"  # avg conf 90 >= default threshold 60
    assert outcome.ocr_confidence == pytest.approx(90.0, abs=0.1)
    assert "unique body content" in outcome.text


def test_scanned_pdf_low_ocr_confidence_is_flagged(tmp_path, monkeypatch):
    path = make_pdf_scanned(tmp_path / "scan.pdf", pages=1)

    import pytesseract

    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, timeout=None: "garbled text")
    monkeypatch.setattr(pytesseract, "image_to_data", lambda img, output_type=None, timeout=None: {"text": ["garbled", "text"], "conf": [20, 15]})

    outcome = pdf_extractor.extract(path, CONFIG, WITH_TESSERACT)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.quality == "ocr_low_confidence"


def test_scanned_pdf_ocr_page_cap_is_enforced(tmp_path, monkeypatch):
    path = make_pdf_scanned(tmp_path / "scan.pdf", pages=3)
    config = WatcherConfig(max_ocr_pages=1)

    import pytesseract

    monkeypatch.setattr(pytesseract, "image_to_string", lambda img, timeout=None: "page text")
    monkeypatch.setattr(pytesseract, "image_to_data", lambda img, output_type=None, timeout=None: {"text": ["page", "text"], "conf": [80, 80]})

    outcome = pdf_extractor.extract(path, config, WITH_TESSERACT)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert any("truncated" in w for w in outcome.warnings)


def test_password_protected_pdf_is_detected(tmp_path):
    path = make_pdf_encrypted(tmp_path / "locked.pdf")
    outcome = pdf_extractor.extract(path, CONFIG, NO_TESSERACT)
    assert outcome.status == ExtractionStatus.PROTECTED


def test_corrupt_pdf_fails_gracefully(tmp_path):
    path = make_corrupt(tmp_path / "corrupt.pdf")
    outcome = pdf_extractor.extract(path, CONFIG, NO_TESSERACT)
    assert outcome.status == ExtractionStatus.FAILED
    assert outcome.errors
