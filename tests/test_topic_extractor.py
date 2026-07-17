from file_watcher.topic_extractor import derive_heading, derive_keywords, derive_topic


def test_derive_heading_uses_first_short_line():
    text = "Invoice Number 8842\n\nBody text follows here with more details."
    assert derive_heading(text) == "Invoice Number 8842"


def test_derive_heading_strips_markdown_style_markers():
    text = "## Quarterly Report\nSome content"
    assert derive_heading(text) == "Quarterly Report"


def test_derive_heading_none_when_first_line_too_long():
    long_line = "This is a very long opening sentence that goes on and on and clearly is not a title at all, it is a full paragraph of body text exceeding the max heading length by a wide margin."
    assert derive_heading(long_line) is None


def test_derive_heading_none_for_empty_text():
    assert derive_heading("") is None
    assert derive_heading("   \n\n  ") is None


def test_derive_heading_strips_leading_numbered_list_markers():
    assert derive_heading("1. The Importance of Public Parks\nBody text follows.") == "The Importance of Public Parks"
    assert derive_heading("2) Quarterly Sales Overview\nBody.") == "Quarterly Sales Overview"
    assert derive_heading("Chapter 3: Early History\nBody.") == "Early History"
    assert derive_heading("Section II - Methodology\nBody.") == "Methodology"
    assert derive_heading("A. Background\nBody.") == "Background"


def test_derive_heading_falls_back_when_too_many_words():
    # Short in characters but reads as a full sentence rather than a broad title.
    text = "This document explains why public parks matter so much to city residents today"
    assert derive_heading(text) is None


def test_derive_keywords_excludes_stopwords_and_short_words():
    text = "The invoice includes payment terms and the payment amount due for the vendor payment."
    keywords = derive_keywords(text, count=3)
    assert "payment" in keywords
    assert "the" not in keywords
    assert "and" not in keywords


def test_derive_keywords_ranks_by_frequency():
    text = "apple apple apple banana banana cherry"
    keywords = derive_keywords(text, count=2)
    assert keywords == ["apple", "banana"]


def test_derive_keywords_empty_for_no_significant_words():
    assert derive_keywords("the and or but if") == []


def test_derive_topic_prefers_heading_over_keywords():
    text = "Invoice Number 8842\nAmount due payment vendor invoice terms."
    topic = derive_topic(text)
    assert topic["heading"] == "Invoice Number 8842"
    assert topic["label"] == "Invoice Number 8842"
    assert "invoice" in topic["keywords"] or "payment" in topic["keywords"]


def test_derive_topic_falls_back_to_keywords_when_no_heading():
    long_first_line = "x" * 200  # too long to be a heading
    text = f"{long_first_line}\npayment payment invoice invoice vendor vendor"
    topic = derive_topic(text)
    assert topic["heading"] is None
    assert topic["label"] is not None
    assert "payment" in topic["label"]


def test_derive_topic_label_none_when_nothing_usable():
    topic = derive_topic("")
    assert topic["heading"] is None
    assert topic["keywords"] == []
    assert topic["label"] is None
