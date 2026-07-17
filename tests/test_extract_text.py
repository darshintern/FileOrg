from file_watcher.config import WatcherConfig
from file_watcher.dependency_check import DependencyAvailability
from file_watcher.extractors import text_extractor
from file_watcher.models import ExtractionMethod, ExtractionStatus
from tests.fixture_builders import make_md, make_txt_latin1

CONFIG = WatcherConfig()
NO_TOOLS = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=False)


def test_txt_non_utf8_encoding_is_recovered(tmp_path):
    path = make_txt_latin1(tmp_path / "note.txt", "Café résumé naïve")
    outcome = text_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.extraction_method == ExtractionMethod.PLAIN_TEXT
    assert "Caf" in outcome.text and "sum" in outcome.text


def test_md_reads_directly(tmp_path):
    path = make_md(tmp_path / "note.md")
    outcome = text_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert "markdown" in outcome.text


def test_empty_file_is_partial(tmp_path):
    path = tmp_path / "empty.txt"
    path.write_bytes(b"")
    outcome = text_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.PARTIAL
