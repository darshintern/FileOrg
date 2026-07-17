from file_watcher.config import WatcherConfig
from file_watcher.dependency_check import DependencyAvailability
from file_watcher.extractors import rtf_extractor
from file_watcher.models import ExtractionStatus
from tests.fixture_builders import make_rtf

CONFIG = WatcherConfig()
NO_TOOLS = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=False)


def test_rtf_strips_control_codes(tmp_path):
    path = make_rtf(tmp_path / "note.rtf", "Hello RTF world.")
    outcome = rtf_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert "Hello RTF world." in outcome.text
    assert "\\rtf1" not in outcome.text


def test_garbage_input_does_not_crash(tmp_path):
    # striprtf has no strict grammar to validate against, so "corrupt" RTF
    # just comes out as near-verbatim text -- the bar here is "never raises".
    path = tmp_path / "bad.rtf"
    path.write_bytes(b"\x00\x01\x02\x03 not rtf at all \xff\xfe")
    outcome = rtf_extractor.extract(path, CONFIG, NO_TOOLS)
    assert outcome.status in (ExtractionStatus.SUCCESS, ExtractionStatus.FAILED, ExtractionStatus.PARTIAL)
