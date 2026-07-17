"""Handles .docx via python-docx: paragraphs, table cells, headers/footers."""

from __future__ import annotations

import zipfile
from pathlib import Path

from ..models import ExtractionMethod, ExtractionOutcome, ExtractionStatus
from ..text_cleaning import normalize_whitespace

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _is_ole_encrypted(path: Path) -> bool:
    """A modern .docx is a zip (starts with 'PK'). Office marks a
    password-protected file by wrapping it in an OLE/CFB container instead --
    a reliable, format-level signal that doesn't depend on exception text.
    """
    try:
        with open(path, "rb") as f:
            return f.read(8) == _OLE_MAGIC
    except OSError:
        return False


def extract(path: Path, config, availability) -> ExtractionOutcome:
    if _is_ole_encrypted(path):
        return ExtractionOutcome(status=ExtractionStatus.PROTECTED, extraction_method=ExtractionMethod.DOCX_NATIVE, errors=["Password-protected .docx"])

    try:
        import docx
    except ImportError:
        return ExtractionOutcome(status=ExtractionStatus.UNAVAILABLE, extraction_method=ExtractionMethod.DOCX_NATIVE, errors=["python-docx is not installed"])

    try:
        document = docx.Document(str(path))
    except (zipfile.BadZipFile, KeyError) as exc:
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.DOCX_NATIVE, errors=[f"Not a valid .docx (corrupt or wrong format): {exc}"])
    except Exception as exc:  # noqa: BLE001 -- python-docx surfaces various opc exceptions
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.DOCX_NATIVE, errors=[f"Failed to open .docx: {exc}"])

    parts: list[str] = [para.text for para in document.paragraphs]

    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    parts.append(cell.text)

    for section in document.sections:
        for part in (section.header, section.footer):
            if part is None:
                continue
            for para in part.paragraphs:
                if para.text.strip():
                    parts.append(para.text)

    text = normalize_whitespace("\n".join(parts))
    if not text.strip():
        return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.DOCX_NATIVE, warnings=["No text content found in .docx"])
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.DOCX_NATIVE)
