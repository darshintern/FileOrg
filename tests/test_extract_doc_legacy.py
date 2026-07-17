"""These tests drive the real subprocess call path with a small fake
"soffice"/"antiword" executable standing in for the real binary -- this
exercises the actual timeout/parsing/error-handling code, not a mock.
"""

import os
import stat

from file_watcher.config import WatcherConfig
from file_watcher.dependency_check import DependencyAvailability
from file_watcher.extractors import doc_legacy_extractor
from file_watcher.models import ExtractionMethod, ExtractionStatus

CONFIG = WatcherConfig(subprocess_timeout_seconds=2.0)


def _write_executable(path, body):
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _make_fake_soffice(tmp_path, behavior):
    bodies = {
        "success": '#!/bin/bash\noutdir="$6"\ninput="$7"\nstem=$(basename "$input")\nstem="${stem%.*}"\necho "Extracted legacy .doc content." > "$outdir/$stem.txt"\nexit 0\n',
        "fail": '#!/bin/bash\necho "conversion error" >&2\nexit 1\n',
        "timeout": "#!/bin/bash\nsleep 5\nexit 0\n",
        "empty": '#!/bin/bash\noutdir="$6"\ninput="$7"\nstem=$(basename "$input")\nstem="${stem%.*}"\ntouch "$outdir/$stem.txt"\nexit 0\n',
    }
    script = _write_executable(tmp_path / "fake_soffice.sh", bodies[behavior])
    return str(script)


def _make_doc_file(tmp_path):
    path = tmp_path / "legacy.doc"
    path.write_bytes(b"pretend legacy .doc bytes")
    return path


def test_libreoffice_success_path(tmp_path):
    fake = _make_fake_soffice(tmp_path, "success")
    availability = DependencyAvailability(libreoffice_path=fake, antiword=False, tesseract=False)
    outcome = doc_legacy_extractor.extract(_make_doc_file(tmp_path), CONFIG, availability)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.extraction_method == ExtractionMethod.DOC_LIBREOFFICE
    assert "Extracted legacy .doc content." in outcome.text


def test_libreoffice_nonzero_exit_fails_gracefully(tmp_path):
    fake = _make_fake_soffice(tmp_path, "fail")
    availability = DependencyAvailability(libreoffice_path=fake, antiword=False, tesseract=False)
    outcome = doc_legacy_extractor.extract(_make_doc_file(tmp_path), CONFIG, availability)
    assert outcome.status == ExtractionStatus.FAILED
    assert outcome.errors


def test_libreoffice_timeout_is_enforced(tmp_path):
    fake = _make_fake_soffice(tmp_path, "timeout")
    config = WatcherConfig(subprocess_timeout_seconds=0.5)
    availability = DependencyAvailability(libreoffice_path=fake, antiword=False, tesseract=False)
    outcome = doc_legacy_extractor.extract(_make_doc_file(tmp_path), config, availability)
    assert outcome.status == ExtractionStatus.FAILED
    assert any("timed out" in e for e in outcome.errors)


def test_libreoffice_empty_output_is_a_failure(tmp_path):
    fake = _make_fake_soffice(tmp_path, "empty")
    availability = DependencyAvailability(libreoffice_path=fake, antiword=False, tesseract=False)
    outcome = doc_legacy_extractor.extract(_make_doc_file(tmp_path), CONFIG, availability)
    assert outcome.status == ExtractionStatus.FAILED


def test_antiword_fallback_success(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(bin_dir / "antiword", '#!/bin/bash\necho "Legacy doc text via antiword."\nexit 0\n')
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])

    availability = DependencyAvailability(libreoffice_path=None, antiword=True, tesseract=False)
    outcome = doc_legacy_extractor.extract(_make_doc_file(tmp_path), CONFIG, availability)
    assert outcome.status == ExtractionStatus.SUCCESS
    assert outcome.extraction_method == ExtractionMethod.DOC_ANTIWORD
    assert "antiword" in outcome.text.lower()


def test_no_tools_available_reports_unavailable(tmp_path):
    availability = DependencyAvailability(libreoffice_path=None, antiword=False, tesseract=False)
    outcome = doc_legacy_extractor.extract(_make_doc_file(tmp_path), CONFIG, availability)
    assert outcome.status == ExtractionStatus.UNAVAILABLE
