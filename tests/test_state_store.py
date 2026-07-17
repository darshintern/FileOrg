import os
import time

from file_watcher.state_store import StateStore

ALLOWED = [".txt", ".docx"]
IGNORED = ["*.tmp"]


def _reconcile(store, watch_dir, max_mb=200):
    return store.reconcile([str(watch_dir)], True, ALLOWED, IGNORED, max_mb)


def test_reconcile_respects_per_path_recursive_override(tmp_path):
    watch_dir = tmp_path / "inbox"
    (watch_dir / "sub").mkdir(parents=True)
    (watch_dir / "sub" / "nested.txt").write_text("nested")
    store = StateStore(tmp_path / "state.json")

    # Global recursive=True but this specific path overridden to non-recursive.
    events = store.reconcile([str(watch_dir)], {str(watch_dir): False}, ALLOWED, IGNORED, 200)
    assert events == []  # nested.txt not found -- non-recursive for this path

    store2 = StateStore(tmp_path / "state2.json")
    events2 = store2.reconcile([str(watch_dir)], {str(watch_dir): True}, ALLOWED, IGNORED, 200)
    assert len(events2) == 1
    assert events2[0].path.endswith("nested.txt")


def test_reconcile_detects_files_added_while_offline(tmp_path):
    watch_dir = tmp_path / "inbox"
    watch_dir.mkdir()
    store = StateStore(tmp_path / "state.json")

    assert _reconcile(store, watch_dir) == []  # nothing there yet

    (watch_dir / "report.txt").write_text("hello")  # dropped in while "offline"

    events = _reconcile(store, watch_dir)
    assert len(events) == 1
    assert events[0].event_type.value == "created"
    assert events[0].path.endswith("report.txt")

    assert _reconcile(store, watch_dir) == []  # no further changes -> nothing new


def test_reconcile_detects_deleted_files(tmp_path):
    watch_dir = tmp_path / "inbox"
    watch_dir.mkdir()
    store = StateStore(tmp_path / "state.json")

    f = watch_dir / "notes.txt"
    f.write_text("content")
    _reconcile(store, watch_dir)

    f.unlink()
    events = _reconcile(store, watch_dir)
    assert len(events) == 1
    assert events[0].event_type.value == "deleted"


def test_reconcile_dedupes_metadata_only_changes(tmp_path):
    watch_dir = tmp_path / "inbox"
    watch_dir.mkdir()
    store = StateStore(tmp_path / "state.json")

    f = watch_dir / "notes.txt"
    f.write_text("same content")
    _reconcile(store, watch_dir)

    later = time.time() + 5
    os.utime(f, (later, later))  # touch: mtime changes, content doesn't

    assert _reconcile(store, watch_dir) == []


def test_reconcile_ignores_transient_and_oversized(tmp_path):
    watch_dir = tmp_path / "inbox"
    watch_dir.mkdir()
    store = StateStore(tmp_path / "state.json")

    (watch_dir / "draft.tmp").write_text("x")
    (watch_dir / "huge.txt").write_bytes(b"0" * 1024)

    events = _reconcile(store, watch_dir, max_mb=0.0001)  # ~104 byte limit
    assert events == []
