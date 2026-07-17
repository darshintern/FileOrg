import errno

import pytest

from file_watcher.app_db import AppDatabase
from file_watcher.config import WatcherConfig
from file_watcher.models import ClassificationResult, DecisionPath, MoveStatus
from file_watcher.mover import FileMoverService
from file_watcher.taxonomy import Category


class FakeTaxonomy:
    """Minimal stand-in for TaxonomyManager -- just name -> Category lookup."""

    def __init__(self, categories: dict):
        self._categories = categories

    def get(self, name):
        return self._categories.get(name)


def _make_config(tmp_path, **overrides) -> WatcherConfig:
    defaults = dict(
        organized_root=str(tmp_path / "organized"),
        lock_retry_attempts=2,
        lock_retry_delay_seconds=0.0,
    )
    defaults.update(overrides)
    return WatcherConfig(**defaults)


def _make_db(tmp_path) -> AppDatabase:
    return AppDatabase(tmp_path / "app.sqlite3")


def _classification(source_path, category=None, decision_path=DecisionPath.AUTO_FILED) -> ClassificationResult:
    return ClassificationResult(source_path=str(source_path), category=category, decision_path=decision_path)


def _write(path, content="hello"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


# -- basic auto-file / staging routing ---------------------------------------


def test_auto_filed_moves_into_nested_category_path(tmp_path):
    src = _write(tmp_path / "inbox" / "invoice.txt")
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    taxonomy = FakeTaxonomy({"Invoices": Category(name="Invoices", path="Finance/Invoices")})
    mover = FileMoverService(config, db, taxonomy=taxonomy)

    result = mover.move(_classification(src, category="Invoices"))

    expected_dest = tmp_path / "organized" / "Finance" / "Invoices" / "invoice.txt"
    assert result.status == MoveStatus.MOVED
    assert result.dest_path == str(expected_dest)
    assert result.final_filename == "invoice.txt"
    assert expected_dest.read_text() == "hello"
    assert not src.exists()
    assert result.move_id is not None

    entry = db.get_undo_entry(result.move_id)
    assert entry["original_path"] == str(src)
    assert entry["dest_path"] == str(expected_dest)
    assert entry["category"] == "Invoices"


def test_review_decision_routes_to_staging_folder(tmp_path):
    src = _write(tmp_path / "inbox" / "mystery.txt")
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    result = mover.move(_classification(src, category=None, decision_path=DecisionPath.REVIEW_LOW_CONFIDENCE))

    expected_dest = tmp_path / "organized" / "_Needs Review" / "mystery.txt"
    assert result.status == MoveStatus.MOVED
    assert result.dest_path == str(expected_dest)
    assert expected_dest.exists()


def test_unknown_category_falls_back_to_raw_name_as_path(tmp_path):
    src = _write(tmp_path / "inbox" / "doc.txt")
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db, taxonomy=FakeTaxonomy({}))

    result = mover.move(_classification(src, category="Ghost"))

    assert result.status == MoveStatus.MOVED
    assert result.dest_path == str(tmp_path / "organized" / "Ghost" / "doc.txt")


def test_missing_source_returns_failed_other(tmp_path):
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    result = mover.move(_classification(tmp_path / "inbox" / "gone.txt", category="Invoices"))

    assert result.status == MoveStatus.FAILED_OTHER
    assert "no longer exists" in result.error
    assert result.move_id is None


# -- naming collisions / duplicates -------------------------------------------


def test_naming_collision_gets_disambiguating_suffix(tmp_path):
    dest_dir = tmp_path / "organized" / "Invoices"
    _write(dest_dir / "doc.txt", "existing, different content")
    src = _write(tmp_path / "inbox" / "doc.txt", "new content")
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    result = mover.move(_classification(src, category="Invoices"))

    assert result.status == MoveStatus.COLLISION_RENAMED
    assert result.final_filename == "doc (1).txt"
    assert (dest_dir / "doc.txt").read_text() == "existing, different content"
    assert (dest_dir / "doc (1).txt").read_text() == "new content"


def test_byte_identical_duplicate_is_skipped_and_source_left_by_default(tmp_path):
    dest_dir = tmp_path / "organized" / "Invoices"
    _write(dest_dir / "doc.txt", "identical content")
    src = _write(tmp_path / "inbox" / "doc.txt", "identical content")
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    result = mover.move(_classification(src, category="Invoices"))

    assert result.status == MoveStatus.DUPLICATE_SKIPPED
    assert result.move_id is None
    assert src.exists()  # left in place, not silently deleted
    assert len(db.list_undo_log()) == 0


def test_duplicate_deleted_when_configured_to_delete_source(tmp_path):
    dest_dir = tmp_path / "organized" / "Invoices"
    _write(dest_dir / "doc.txt", "identical content")
    src = _write(tmp_path / "inbox" / "doc.txt", "identical content")
    config = _make_config(tmp_path, duplicate_file_behavior="delete_source")
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    result = mover.move(_classification(src, category="Invoices"))

    assert result.status == MoveStatus.DUPLICATE_SKIPPED
    assert not src.exists()


# -- locked files --------------------------------------------------------


def test_locked_file_retries_then_succeeds(tmp_path, monkeypatch):
    src = _write(tmp_path / "inbox" / "doc.txt")
    config = _make_config(tmp_path, lock_retry_attempts=3, lock_retry_delay_seconds=0.0)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    call_count = {"n": 0}

    def fake_is_locked(path):
        call_count["n"] += 1
        return call_count["n"] <= 2  # locked twice, free on the 3rd check

    sleeps = []
    monkeypatch.setattr("file_watcher.mover.is_file_locked", fake_is_locked)
    monkeypatch.setattr("file_watcher.mover.time.sleep", lambda s: sleeps.append(s))

    result = mover.move(_classification(src, category="Invoices"))

    assert result.status == MoveStatus.MOVED
    assert len(sleeps) == 2


def test_locked_file_gives_up_after_max_retries(tmp_path, monkeypatch):
    src = _write(tmp_path / "inbox" / "doc.txt")
    config = _make_config(tmp_path, lock_retry_attempts=2, lock_retry_delay_seconds=0.0)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    monkeypatch.setattr("file_watcher.mover.is_file_locked", lambda path: True)
    monkeypatch.setattr("file_watcher.mover.time.sleep", lambda s: None)

    result = mover.move(_classification(src, category="Invoices"))

    assert result.status == MoveStatus.FAILED_LOCKED
    assert src.exists()  # left in place
    assert result.move_id is None


# -- cross-volume copy-verify-delete -------------------------------------


def test_force_copy_verify_still_moves_the_file_correctly(tmp_path):
    src = _write(tmp_path / "inbox" / "doc.txt", "cross-volume content")
    config = _make_config(tmp_path, force_copy_verify=True)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    result = mover.move(_classification(src, category="Invoices"))

    dest = tmp_path / "organized" / "Invoices" / "doc.txt"
    assert result.status == MoveStatus.MOVED
    assert dest.read_text() == "cross-volume content"
    assert not src.exists()


def test_copy_verification_failure_does_not_delete_source(tmp_path, monkeypatch):
    src = _write(tmp_path / "inbox" / "doc.txt", "original content")
    config = _make_config(tmp_path, force_copy_verify=True)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    # Simulate a copy that silently corrupts content (hash mismatch after copy).
    def bad_copy(src_path, dest_path):
        with open(dest_path, "w") as f:
            f.write("corrupted")

    monkeypatch.setattr("file_watcher.mover.shutil.copy2", bad_copy)

    result = mover.move(_classification(src, category="Invoices"))

    assert result.status == MoveStatus.FAILED_OTHER
    assert src.exists()
    assert src.read_text() == "original content"
    dest = tmp_path / "organized" / "Invoices" / "doc.txt"
    assert not dest.exists()  # partial/corrupt copy cleaned up, not left behind


# -- disk full / permission errors --------------------------------------


def test_disk_full_during_copy_halts_further_moves(tmp_path, monkeypatch):
    src1 = _write(tmp_path / "inbox" / "doc1.txt")
    src2 = _write(tmp_path / "inbox" / "doc2.txt")
    config = _make_config(tmp_path, force_copy_verify=True)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    call_count = {"n": 0}

    def failing_copy(src_path, dest_path):
        call_count["n"] += 1
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("file_watcher.mover.shutil.copy2", failing_copy)

    result1 = mover.move(_classification(src1, category="Invoices"))
    assert result1.status == MoveStatus.FAILED_DISK_FULL
    assert mover.halted is True
    assert src1.exists()

    # A second file must not even attempt the OS operation again.
    result2 = mover.move(_classification(src2, category="Invoices"))
    assert result2.status == MoveStatus.FAILED_DISK_FULL
    assert "halted" in result2.error.lower()
    assert call_count["n"] == 1  # no second attempt against the full disk
    assert src2.exists()


def test_permission_error_does_not_halt_subsequent_moves(tmp_path, monkeypatch):
    src1 = _write(tmp_path / "inbox" / "doc1.txt")
    src2 = _write(tmp_path / "inbox" / "doc2.txt")
    config = _make_config(tmp_path, force_copy_verify=True)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db)

    def failing_then_ok(src_path, dest_path):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr("file_watcher.mover.shutil.copy2", failing_then_ok)
    result1 = mover.move(_classification(src1, category="Invoices"))
    assert result1.status == MoveStatus.FAILED_PERMISSION
    assert mover.halted is False
    assert src1.exists()

    # Remove the patch: the mover should still be usable for the next file.
    monkeypatch.undo()
    result2 = mover.move(_classification(src2, category="Invoices"))
    assert result2.status == MoveStatus.MOVED


# -- new-category handling -----------------------------------------------


def test_first_file_in_new_category_triggers_callback_once(tmp_path):
    seen = []
    config = _make_config(tmp_path)
    db = _make_db(tmp_path)
    mover = FileMoverService(config, db, on_first_file_in_category=seen.append)

    src1 = _write(tmp_path / "inbox" / "doc1.txt", "one")
    src2 = _write(tmp_path / "inbox" / "doc2.txt", "two")

    mover.move(_classification(src1, category="NewCat"))
    mover.move(_classification(src2, category="NewCat"))

    assert seen == ["NewCat"]
