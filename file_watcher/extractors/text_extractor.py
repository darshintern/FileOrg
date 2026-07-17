"""Handles .txt and .md: read raw bytes, detect encoding, decode."""

from __future__ import annotations

from pathlib import Path

from ..models import ExtractionMethod, ExtractionOutcome, ExtractionStatus
from ..text_cleaning import normalize_whitespace

_FALLBACK_ENCODINGS = ("utf-8", "utf-16", "utf-8-sig", "latin-1", "cp1252")


def _decode(raw_bytes: bytes) -> str | None:
    try:
        import charset_normalizer

        best = charset_normalizer.from_bytes(raw_bytes).best()
        if best is not None:
            return str(best)
    except ImportError:
        pass

    for encoding in _FALLBACK_ENCODINGS:
        try:
            return raw_bytes.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def extract(path: Path, config, availability) -> ExtractionOutcome:
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.PLAIN_TEXT, errors=[f"Could not read file: {exc}"])

    if not raw_bytes:
        return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.PLAIN_TEXT, warnings=["File is empty"])

    decoded = _decode(raw_bytes)
    if decoded is None:
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.PLAIN_TEXT, errors=["Could not decode file with any known encoding"])

    text = normalize_whitespace(decoded)
    if not text.strip():
        return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.PLAIN_TEXT, warnings=["No text content after decoding"])
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.PLAIN_TEXT)
