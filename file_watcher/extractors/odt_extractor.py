"""Handles .odt via manual zip+XML parsing (no odfpy dependency needed)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from ..models import ExtractionMethod, ExtractionOutcome, ExtractionStatus
from ..text_cleaning import normalize_whitespace

_NS_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_NS_MANIFEST = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"


def extract(path: Path, config, availability) -> ExtractionOutcome:
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())

            if "META-INF/manifest.xml" in names:
                manifest_root = ET.fromstring(zf.read("META-INF/manifest.xml"))
                if any(True for _ in manifest_root.iter(f"{_NS_MANIFEST}encryption-data")):
                    return ExtractionOutcome(status=ExtractionStatus.PROTECTED, extraction_method=ExtractionMethod.ODT_NATIVE, errors=["Password-protected .odt"])

            if "content.xml" not in names:
                return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.ODT_NATIVE, errors=["Not a valid .odt: missing content.xml"])

            content_root = ET.fromstring(zf.read("content.xml"))
    except zipfile.BadZipFile:
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.ODT_NATIVE, errors=["Not a valid .odt (corrupt zip container)"])
    except ET.ParseError as exc:
        return ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.ODT_NATIVE, errors=[f"Corrupt .odt XML: {exc}"])

    paragraphs = [
        "".join(elem.itertext())
        for elem in content_root.iter()
        if elem.tag in (f"{_NS_TEXT}p", f"{_NS_TEXT}h")
    ]

    text = normalize_whitespace("\n".join(paragraphs))
    if not text.strip():
        return ExtractionOutcome(status=ExtractionStatus.PARTIAL, extraction_method=ExtractionMethod.ODT_NATIVE, warnings=["No text content found in .odt"])
    return ExtractionOutcome(text=text, status=ExtractionStatus.SUCCESS, extraction_method=ExtractionMethod.ODT_NATIVE)
