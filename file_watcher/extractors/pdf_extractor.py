"""Handles .pdf: text-layer extraction first (PyMuPDF), OCR fallback for
scanned/image-only pages (PyMuPDF page rendering + pytesseract).
"""

from __future__ import annotations

import io
from pathlib import Path

from ..models import ExtractionMethod, ExtractionOutcome, ExtractionStatus
from ..text_cleaning import normalize_whitespace, strip_repeated_headers_footers


def _text_layer_outcome(pages: list[str], page_count: int) -> ExtractionOutcome:
    cleaned_pages = strip_repeated_headers_footers(pages)
    text = normalize_whitespace("\n\n".join(cleaned_pages))
    if not text.strip():
        return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.PDF_TEXT_LAYER, page_count=page_count, warnings=["Text layer present but empty after cleaning"])
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.PDF_TEXT_LAYER, page_count=page_count, quality="clean")


def _ocr_outcome(doc, page_count: int, config) -> ExtractionOutcome:
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        return ExtractionOutcome(status=ExtractionStatus.UNAVAILABLE, extraction_method=ExtractionMethod.NONE, page_count=page_count, errors=["pytesseract/Pillow not installed; OCR unavailable"])

    warnings: list[str] = []
    pages_to_ocr = min(page_count, config.max_ocr_pages)
    if pages_to_ocr < page_count:
        warnings.append(f"OCR truncated to first {pages_to_ocr} of {page_count} pages (max_ocr_pages={config.max_ocr_pages})")

    ocr_pages: list[str] = []
    confidences: list[float] = []

    for i in range(pages_to_ocr):
        page = doc[i]
        pix = page.get_pixmap(dpi=200)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        try:
            page_text = pytesseract.image_to_string(img, timeout=config.subprocess_timeout_seconds)
            data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, timeout=config.subprocess_timeout_seconds)
        except RuntimeError as exc:
            warnings.append(f"OCR timed out on page {i + 1}: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 -- tesseract can raise various errors on bad images
            warnings.append(f"OCR failed on page {i + 1}: {exc}")
            continue

        ocr_pages.append(page_text)
        confidences.extend(float(conf) for conf, word in zip(data["conf"], data["text"]) if word.strip() and float(conf) >= 0)

    cleaned_pages = strip_repeated_headers_footers(ocr_pages)
    text = normalize_whitespace("\n\n".join(cleaned_pages))
    avg_confidence = round(sum(confidences) / len(confidences), 1) if confidences else 0.0
    quality = "ocr_low_confidence" if avg_confidence < config.ocr_confidence_threshold else "ocr"

    if not text.strip():
        return ExtractionOutcome(
            status=ExtractionStatus.PARTIAL,
            extraction_method=ExtractionMethod.PDF_OCR,
            page_count=page_count,
            ocr_confidence=avg_confidence,
            warnings=warnings + ["OCR produced no text"],
        )
    return ExtractionOutcome(
        text=text,
        status=ExtractionStatus.SUCCESS,
        extraction_method=ExtractionMethod.PDF_OCR,
        page_count=page_count,
        quality=quality,
        ocr_confidence=avg_confidence,
        warnings=warnings,
    )


def extract(path: Path, config, availability) -> ExtractionOutcome:
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return ExtractionOutcome(status=ExtractionStatus.UNAVAILABLE, extraction_method=ExtractionMethod.NONE, errors=["PyMuPDF (fitz) is not installed"])

    try:
        doc = fitz.open(str(path))
    except Exception as exc:  # noqa: BLE001 -- fitz raises its own RuntimeError/fitz.FileDataError variants
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.NONE, errors=[f"Failed to open PDF: {exc}"])

    try:
        if doc.is_encrypted and not doc.authenticate(""):
            return ExtractionOutcome(status=ExtractionStatus.PROTECTED, extraction_method=ExtractionMethod.NONE, errors=["Password-protected PDF"])

        page_count = doc.page_count
        if page_count == 0:
            return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.NONE, page_count=0, warnings=["PDF has no pages"])

        per_page_text = [page.get_text("text") for page in doc]
        total_chars = sum(len(p.strip()) for p in per_page_text)
        avg_chars_per_page = total_chars / page_count

        if avg_chars_per_page >= config.pdf_min_chars_per_page:
            return _text_layer_outcome(per_page_text, page_count)

        if not config.ocr_enabled:
            return ExtractionOutcome(
                status=ExtractionStatus.UNAVAILABLE,
                extraction_method=ExtractionMethod.NONE,
                page_count=page_count,
                errors=["PDF appears scanned/image-based and OCR is disabled in settings"],
            )

        if not availability.tesseract:
            return ExtractionOutcome(
                status=ExtractionStatus.UNAVAILABLE,
                extraction_method=ExtractionMethod.NONE,
                page_count=page_count,
                errors=["PDF appears scanned/image-based (little to no text layer) and tesseract is not installed; OCR unavailable"],
            )

        return _ocr_outcome(doc, page_count, config)
    finally:
        doc.close()
