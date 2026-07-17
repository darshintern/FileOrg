from file_watcher.config import WatcherConfig
from file_watcher.dependency_check import DependencyAvailability
from file_watcher.extractors import odt_extractor
from file_watcher.models import ExtractionStatus
from tests.fixture_builders import make_corrupt, make_odt

CONFIG = WatcherConfig()
NO_TOOLS = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=False)


def test_odt_extracts_paragraphs(tmp_path):
    path = make_odt(tmp_path / "notes.odt")
    outcome = odt_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert "First ODT paragraph" in outcome.text
    assert "Second ODT paragraph" in outcome.text


def test_odt_encryption_manifest_is_detected_as_protected(tmp_path):
    path = make_odt(tmp_path / "locked.odt", encrypted=True)
    outcome = odt_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.PROTECTED


def test_corrupt_odt_fails_gracefully(tmp_path):
    path = make_corrupt(tmp_path / "corrupt.odt")
    outcome = odt_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.FAILED
    assert outcome.errors
