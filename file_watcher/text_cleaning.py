"""Text-cleaning helpers shared by every format extractor.

Deliberately conservative: this only collapses whitespace and strips lines
that are literally repeated across most pages (headers/footers/page
numbers). It never rewrites words or "fixes" OCR errors -- that's left to
the classifier stage, which needs to know the text is OCR-derived.
"""

from __future__ import annotations

import re
from collections import Counter

_DIGIT_RUN_RE = re.compile(r"\d+")


def normalize_whitespace(text: str) -> str:
    """Collapse runs of blank lines and trailing spaces while keeping paragraph breaks."""
    lines = [line.rstrip() for line in text.splitlines()]
    cleaned: list[str] = []
    blank_run = 0
    for line in lines:
        if line == "":
            blank_run += 1
            if blank_run <= 1:
                cleaned.append(line)
        else:
            blank_run = 0
            cleaned.append(line)
    return "\n".join(cleaned).strip("\n")


def _repetition_key(line: str) -> str:
    """Normalize a line for repeat-detection so 'Page 3 of 10' matches 'Page 4 of 10'."""
    return _DIGIT_RUN_RE.sub("#", line.strip())


def strip_repeated_headers_footers(pages: list[str], threshold: float = 0.5, max_line_len: int = 80) -> list[str]:
    """Drop short lines that recur (allowing for differing page numbers) on
    more than `threshold` fraction of pages -- a best-effort running
    header/footer/page-number stripper. No-op for a single page.
    """
    total_pages = len(pages)
    if total_pages < 2:
        return pages

    per_page_lines = [page.splitlines() for page in pages]

    counts: Counter[str] = Counter()
    for lines in per_page_lines:
        seen_keys = {
            _repetition_key(line)
            for line in lines
            if line.strip() and len(line.strip()) <= max_line_len
        }
        counts.update(seen_keys)

    repeated_keys = {key for key, count in counts.items() if count / total_pages > threshold}
    if not repeated_keys:
        return pages

    cleaned_pages = []
    for lines in per_page_lines:
        kept = [line for line in lines if not (line.strip() and _repetition_key(line.strip()) in repeated_keys)]
        cleaned_pages.append("\n".join(kept))
    return cleaned_pages
