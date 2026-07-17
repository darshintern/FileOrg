"""Handles .rtf via striprtf."""

from __future__ import annotations

from pathlib import Path

from ..models import ExtractionMethod, ExtractionOutcome, ExtractionStatus
from ..text_cleaning import normalize_whitespace


def extract(path: Path, config, availability) -> ExtractionOutcome:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.RTF, errors=[f"Could not read file: {exc}"])

    try:
        from striprtf.striprtf import rtf_to_text

        text = rtf_to_text(raw)
    except Exception as exc:  # noqa: BLE001 -- striprtf raises plain Exception on malformed input
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.RTF, errors=[f"Failed to parse RTF: {exc}"])

    text = normalize_whitespace(text)
    if not text.strip():
        return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.RTF, warnings=["No text content found in .rtf"])
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.RTF)
