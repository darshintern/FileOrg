"""Lightweight, dependency-free "what does this file contain" derivation for
the GUI's file browser: a heading (title/first line) plus a few keyword
phrases via term-frequency. Deliberately not an LLM summary -- consistent
with the no-LLM, fully-local design used everywhere else in this app.
"""

from __future__ import annotations

import re
from collections import Counter

_MAX_HEADING_LEN = 100
_MAX_HEADING_WORDS = 8  # longer than this reads as a specific sentence, not a broad title -- prefer keywords instead
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]{2,}")

# Strips leading list/section markers ("1.", "2)", "Chapter 3:", "Section II -")
# so a heading reads as a general title rather than a narrow enumerated point.
_LEADING_MARKER_RE = re.compile(
    r"^\s*(?:(?:chapter|section|part)\s+[ivxlcdm\d]+|[ivxlcdm]+|\d+|[a-z])\s*[.\):\-]\s*",
    re.IGNORECASE,
)

# Small, hand-picked stopword list -- good enough for surfacing a few
# salient nouns/terms from typical documents without a real NLP dependency.
_STOPWORDS = frozenset(
    """
    the a an and or but if then else when while for with without within
    this that these those there here where which who whom whose what why
    how all any both each few more most other some such no nor not only
    own same so than too very can will just should now also into onto
    from into your you they them their his her its our ours yours mine
    have has had having do does did doing would could should shall must
    about above after again against below between during before above
    once under over out off on in at by to of as is are was were be
    been being it its itself we us our ours ourselves you your yours
    yourself yourselves he him himself she her herself they them
    themselves i me my myself please thank thanks dear regards sincerely
    """.split()
)


def derive_heading(text: str, max_len: int = _MAX_HEADING_LEN, max_words: int = _MAX_HEADING_WORDS) -> str | None:
    """The document's title: the first non-empty line, with any leading
    list/section numbering stripped, if short enough (both in characters
    and in word count) to plausibly be a broad title rather than a specific
    sentence of body text. Returns None if the first line doesn't qualify.
    """
    for line in text.splitlines():
        stripped = line.strip().strip("#*-_= \t")
        if not stripped:
            continue
        stripped = _LEADING_MARKER_RE.sub("", stripped).strip(" \t-:")
        if not stripped:
            return None
        if len(stripped) <= max_len and len(stripped.split()) <= max_words:
            return stripped
        return None
    return None


def derive_keywords(text: str, count: int = 7) -> list[str]:
    """Top `count` most frequent significant words, lowercased, stopwords
    and short words excluded. Simple term-frequency, not TF-IDF -- fine for
    a single short document rather than a corpus.
    """
    words = [w.lower() for w in _WORD_RE.findall(text) if len(w) > 3]
    significant = [w for w in words if w not in _STOPWORDS]
    counts = Counter(significant)
    return [word for word, _ in counts.most_common(count)]


def derive_topic(text: str, keyword_count: int = 7) -> dict:
    """Combines heading + keywords into the topic info stored per file.
    `label` is a single display-ready string for list views.
    """
    heading = derive_heading(text)
    keywords = derive_keywords(text, keyword_count)
    if heading:
        label = heading
    elif keywords:
        label = ", ".join(keywords[:3])
    else:
        label = None
    return {"heading": heading, "keywords": keywords, "label": label}
