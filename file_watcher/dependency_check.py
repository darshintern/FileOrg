"""One-time startup check for external tools the extractors depend on.

Run once when ExtractionService starts (not per-file) so a missing tool
produces exactly one clear log line, and the affected format handlers can
short-circuit to an "unavailable" status instead of repeating the same
failure for every file.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass


@dataclass(frozen=True)
class DependencyAvailability:
    libreoffice_path: str | None
    antiword: bool
    tesseract: bool

    @property
    def libreoffice(self) -> bool:
        return self.libreoffice_path is not None

    @property
    def doc_conversion_available(self) -> bool:
        return self.libreoffice or self.antiword


def check_dependencies() -> DependencyAvailability:
    return DependencyAvailability(
        libreoffice_path=shutil.which("soffice") or shutil.which("libreoffice"),
        antiword=shutil.which("antiword") is not None,
        tesseract=shutil.which("tesseract") is not None,
    )


def log_dependency_report(availability: DependencyAvailability, logger: logging.Logger) -> None:
    logger.info(
        "Dependency check: LibreOffice=%s, antiword=%s, tesseract=%s",
        availability.libreoffice_path or "not found",
        "found" if availability.antiword else "not found",
        "found" if availability.tesseract else "not found",
    )
    if not availability.doc_conversion_available:
        logger.error(
            ".doc extraction unavailable: neither LibreOffice (`soffice`) nor `antiword` found on PATH. "
            "Legacy .doc files will be reported with status=unavailable."
        )
    if not availability.tesseract:
        logger.error(
            "OCR unavailable: `tesseract` not found on PATH. Scanned/image-only PDFs will be reported "
            "with status=unavailable instead of falling back to OCR."
        )
