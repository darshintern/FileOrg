from file_watcher.config import WatcherConfig
from file_watcher.dependency_check import DependencyAvailability
from file_watcher.extractors import docx_extractor
from file_watcher.models import ExtractionMethod, ExtractionStatus
from tests.fixture_builders import make_docx, make_docx_ole_encrypted

CONFIG = WatcherConfig()
NO_TOOLS = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=False)


def test_docx_extracts_paragraphs_tables_and_headers(tmp_path):
    path = make_docx(tmp_path / "report.docx")
    outcome = docx_extractor.extract(path, CONFIG, NO_TOOLS)

    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.extraction_method == ExtractionMethod.DOCX_NATIVE
    assert "First paragraph" in outcome.text
    assert "Second paragraph" in outcome.text
    assert "cell one" in outcome.text
    assert "cell two" in outcome.text
    assert "Running Header" in outcome.text
    assert "Running Footer" in outcome.text


def test_docx_paragraph_breaks_preserved(tmp_path):
    path = make_docx(tmp_path / "report.docx")
    outcome = docx_extractor.extract(path, CONFIG, NO_TOOLS)
    assert "\n" in outcome.text


def test_ole_wrapped_docx_is_detected_as_protected(tmp_path):
    path = make_docx_ole_encrypted(tmp_path / "locked.docx")
    outcome = docx_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.PROTECTED


def test_corrupt_docx_fails_gracefully(tmp_path):
    path = tmp_path / "corrupt.docx"
    path.write_bytes(b"not a real docx file at all" * 5)
    outcome = docx_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.FAILED
    assert outcome.errors
