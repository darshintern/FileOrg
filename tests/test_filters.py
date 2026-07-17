from file_watcher.filters import (
    compute_file_hash,
    exceeds_max_size,
    get_file_id,
    is_allowed_extension,
    is_ignored,
)

IGNORED = ["*.tmp", "*.crdownload", "*.part", "~$*.doc*", ".DS_Store", "Thumbs.db"]
ALLOWED = [".txt", ".md", ".rtf", ".doc", ".docx", ".odt", ".pdf"]


def test_ignores_transient_patterns():
    assert is_ignored("draft.tmp", IGNORED)
    assert is_ignored("movie.crdownload", IGNORED)
    assert is_ignored("download.part", IGNORED)
    assert is_ignored("~$report.docx", IGNORED)
    assert is_ignored(".DS_Store", IGNORED)
    assert is_ignored("Thumbs.db", IGNORED)
    assert not is_ignored("report.docx", IGNORED)


def test_extension_allowlist():
    assert is_allowed_extension("report.docx", ALLOWED)
    assert is_allowed_extension("REPORT.PDF", ALLOWED)  # case-insensitive
    assert not is_allowed_extension("image.png", ALLOWED)
    assert not is_allowed_extension("archive.zip", ALLOWED)


def test_oversized_detection():
    assert exceeds_max_size(300 * 1024 * 1024, max_file_size_mb=200)
    assert not exceeds_max_size(50 * 1024 * 1024, max_file_size_mb=200)


def test_hash_matches_content_not_path(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("hello world")
    b.write_text("hello world")
    assert compute_file_hash(a) == compute_file_hash(b)

    a.write_text("different content")
    assert compute_file_hash(a) != compute_file_hash(b)


def test_file_id_differs_across_distinct_files(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("x")
    b.write_text("x")
    assert get_file_id(a) != get_file_id(b)
