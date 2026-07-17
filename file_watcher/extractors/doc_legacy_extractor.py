"""Handles legacy binary .doc: no reliable pure-Python parser exists, so this
shells out to LibreOffice headless (preferred) or antiword (fallback).
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from ..models import ExtractionMethod, ExtractionOutcome, ExtractionStatus
from ..text_cleaning import normalize_whitespace


def _extract_via_libreoffice(path: Path, config, libreoffice_path: str) -> ExtractionOutcome | None:
    """Returns None (not an ExtractionOutcome) if LibreOffice itself couldn't
    be run at all, so the caller can fall through to antiword.
    """
    with tempfile.TemporaryDirectory() as outdir:
        cmd = [libreoffice_path, "--headless", "--norestore", "--convert-to", "txt:Text", "--outdir", outdir, str(path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=config.subprocess_timeout_seconds, text=True)
        except subprocess.TimeoutExpired:
            return ExtractionOutcome(
                status=ExtractionStatus.FAILED,
                extraction_method=ExtractionMethod.DOC_LIBREOFFICE,
                errors=[f"LibreOffice conversion timed out after {config.subprocess_timeout_seconds}s"],
            )
        except OSError:
            return None  # binary vanished/unusable mid-run -- let caller try antiword

        out_file = Path(outdir) / (path.stem + ".txt")
        if proc.returncode != 0 or not out_file.exists():
            stderr_snippet = (proc.stderr or "").strip()[:300]
            return ExtractionOutcome(
                status=ExtractionStatus.FAILED,
                extraction_method=ExtractionMethod.DOC_LIBREOFFICE,
                errors=[f"LibreOffice conversion failed (exit code {proc.returncode}): {stderr_snippet}"],
            )

        raw = out_file.read_text(encoding="utf-8-sig", errors="replace")  # LibreOffice's txt export leads with a BOM

    text = normalize_whitespace(raw)
    if not text.strip():
        return ExtractionOutcome(
            status=ExtractionStatus.FAILED,
            extraction_method=ExtractionMethod.DOC_LIBREOFFICE,
            errors=["LibreOffice produced empty output (possibly password-protected, corrupt, or an empty document)"],
        )
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.DOC_LIBREOFFICE)


def _extract_via_antiword(path: Path, config) -> ExtractionOutcome | None:
    try:
        proc = subprocess.run(["antiword", str(path)], capture_output=True, timeout=config.subprocess_timeout_seconds, text=True)
    except subprocess.TimeoutExpired:
        return ExtractionOutcome(
            status=ExtractionStatus.FAILED,
            extraction_method=ExtractionMethod.DOC_ANTIWORD,
            errors=[f"antiword timed out after {config.subprocess_timeout_seconds}s"],
        )
    except OSError:
        return None

    if proc.returncode != 0:
        stderr_snippet = (proc.stderr or "").strip()[:300]
        return ExtractionOutcome(
            status=ExtractionStatus.FAILED,
            extraction_method=ExtractionMethod.DOC_ANTIWORD,
            errors=[f"antiword failed (exit code {proc.returncode}): {stderr_snippet}"],
        )

    text = normalize_whitespace(proc.stdout)
    if not text.strip():
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.DOC_ANTIWORD, errors=["antiword produced empty output"])
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.DOC_ANTIWORD)


def extract(path: Path, config, availability) -> ExtractionOutcome:
    if not availability.doc_conversion_available:
        return ExtractionOutcome(
            status=ExtractionStatus.UNAVAILABLE,
            extraction_method=ExtractionMethod.NONE,
            errors=["No .doc extractor available: install LibreOffice (`brew install --cask libreoffice`) or antiword"],
        )

    if availability.libreoffice:
        outcome = _extract_via_libreoffice(path, config, availability.libreoffice_path)
        if outcome is not None:
            return outcome  # LibreOffice ran (successfully or not) -- trust its verdict

    if availability.antiword:
        outcome = _extract_via_antiword(path, config)
        if outcome is not None:
            return outcome

    return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.NONE, errors=["All available .doc extraction methods failed to run"])
