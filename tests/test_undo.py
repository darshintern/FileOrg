import shutil
from pathlib import Path

from file_watcher.app_db import AppDatabase
from file_watcher.config import WatcherConfig
from file_watcher.models import ClassificationResult, DecisionPath, UndoStatus
from file_watcher.mover import FileMoverService
from file_watcher.undo import get_recent_moves, undo_move


def _make_config(tmp_path, **overrides) -> WatcherConfig:
    defaults = dict(organized_root=str(tmp_path / "organized"), lock_retry_attempts=1, lock_retry_delay_seconds=0.0)
    defaults.update(overrides)
    return WatcherConfig(**defaults)


def _write(path, content="hello"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _do_move(tmp_path, db_path, filename="doc.txt", content="hello", category="Invoices"):
    """Moves a file through FileMoverService and returns (move_id, original_path, dest_path)."""
    src = _write(tmp_path / "inbox" / filename, content)
    config = _make_config(tmp_path)
    db = AppDatabase(db_path)
    mover = FileMoverService(config, db)
    classification = ClassificationResult(source_path=str(src), category=category, decision_path=DecisionPath.AUTO_FILED)
    result = mover.move(classification)
    db.close()
    return result.move_id, src, result.dest_path


def test_get_recent_moves_wraps_undo_log(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    db.add_undo_entry(original_path="/a", dest_path="/b", category="Invoices")
    db.add_undo_entry(original_path="/c", dest_path="/d", category="Contracts")

    moves = get_recent_moves(db, limit=10)

    assert len(moves) == 2
    assert {m["category"] for m in moves} == {"Invoices", "Contracts"}


def test_undo_restores_file_to_original_path(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)

    db = AppDatabase(db_path)
    config = _make_config(tmp_path)
    result = undo_move(db, move_id, config=config)

    assert result.status == UndoStatus.RESTORED
    assert result.restored_path == str(original)
    assert original.exists()
    assert original.read_text() == "hello"
    assert not Path(dest).exists()

    entry = db.get_undo_entry(move_id)
    assert entry["undone"] == 1


def test_undo_works_after_simulated_app_restart(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)

    # Simulate the app being fully restarted: a brand new AppDatabase
    # instance pointed at the same file, no shared in-memory state at all.
    fresh_db = AppDatabase(db_path)
    config = _make_config(tmp_path)

    result = undo_move(fresh_db, move_id, config=config)

    assert result.status == UndoStatus.RESTORED
    assert original.exists()
    assert original.read_text() == "hello"


def test_undo_not_found_for_unknown_move_id(tmp_path):
    db = AppDatabase(tmp_path / "app.sqlite3")
    result = undo_move(db, 12345)
    assert result.status == UndoStatus.NOT_FOUND


def test_undo_twice_reports_already_undone(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)
    db = AppDatabase(db_path)
    config = _make_config(tmp_path)

    first = undo_move(db, move_id, config=config)
    second = undo_move(db, move_id, config=config)

    assert first.status == UndoStatus.RESTORED
    assert second.status == UndoStatus.ALREADY_UNDONE


def test_undo_fails_gracefully_when_moved_file_is_gone(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)
    Path(dest).unlink()  # user deleted the filed copy directly

    db = AppDatabase(db_path)
    config = _make_config(tmp_path)
    result = undo_move(db, move_id, config=config)

    assert result.status == UndoStatus.FAILED_SOURCE_MISSING
    assert db.get_undo_entry(move_id)["undone"] == 0


def test_undo_fails_gracefully_when_original_folder_is_gone_without_confirmation(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)

    shutil.rmtree(original.parent)  # the whole watched "inbox" folder is gone

    db = AppDatabase(db_path)
    config = _make_config(tmp_path)
    result = undo_move(db, move_id, config=config)

    assert result.status == UndoStatus.FAILED_ORIGINAL_PARENT_MISSING
    assert not original.parent.exists()  # not silently recreated
    assert db.get_undo_entry(move_id)["undone"] == 0


def test_undo_recreates_original_folder_when_explicitly_confirmed(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)
    shutil.rmtree(original.parent)

    db = AppDatabase(db_path)
    config = _make_config(tmp_path)
    result = undo_move(db, move_id, config=config, confirm_recreate_missing_parent=True)

    assert result.status == UndoStatus.RESTORED
    assert original.exists()
    assert original.read_text() == "hello"


def test_undo_renames_on_collision_at_original_location(tmp_path):
    db_path = tmp_path / "app.sqlite3"
    move_id, original, dest = _do_move(tmp_path, db_path)

    # Something else now occupies the original path.
    original.write_text("a different file entirely")

    db = AppDatabase(db_path)
    config = _make_config(tmp_path)
    result = undo_move(db, move_id, config=config)

    assert result.status == UndoStatus.RESTORED
    restored = Path(result.restored_path)
    assert restored == original.parent / "doc (1).txt"
    assert restored.read_text() == "hello"
    assert original.read_text() == "a different file entirely"
