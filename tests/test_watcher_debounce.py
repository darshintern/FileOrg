"""Debounce/filtering tests that drive FolderWatcher's internal handlers
directly, without starting a real watchdog Observer -- no real file-system
watching needed to exercise this logic.
"""

import queue

import pytest

from file_watcher.config import WatcherConfig
from file_watcher.watcher import FolderWatcher


def _make_watcher(tmp_path, **overrides):
    kwargs = dict(
        watch_paths=[str(tmp_path)],
        state_file=str(tmp_path / "state.json"),
        debounce_seconds=0.1,
    )
    kwargs.update(overrides)
    return FolderWatcher(WatcherConfig(**kwargs))


def _drain_pending_timers(watcher):
    for pending in list(watcher._pending.values()):
        pending.timer.cancel()


def test_debounce_emits_once_after_staged_writes(tmp_path):
    watcher = _make_watcher(tmp_path, debounce_seconds=0.1)
    target = tmp_path / "report.docx"

    target.write_text("part1")
    watcher._handle_fs_event(str(target))

    target.write_text("part1-part2")
    watcher._handle_fs_event(str(target))  # should push the settle window out

    target.write_text("part1-part2-final")
    watcher._handle_fs_event(str(target))

    event = watcher._queue.get(timeout=2)
    assert event.event_type.value == "created"
    assert event.size_bytes == len("part1-part2-final")

    with pytest.raises(queue.Empty):
        watcher._queue.get_nowait()  # exactly one event, no duplicates

    _drain_pending_timers(watcher)


def test_debounce_does_not_fire_before_settle_time(tmp_path):
    watcher = _make_watcher(tmp_path, debounce_seconds=0.3)
    target = tmp_path / "note.txt"
    target.write_text("hello")
    watcher._handle_fs_event(str(target))

    with pytest.raises(queue.Empty):
        watcher._queue.get(timeout=0.1)  # too soon -- still mid-debounce

    event = watcher._queue.get(timeout=2)
    assert event.event_type.value == "created"

    _drain_pending_timers(watcher)


def test_ignored_and_disallowed_extensions_are_skipped(tmp_path):
    watcher = _make_watcher(tmp_path)

    tmp_file = tmp_path / "draft.tmp"
    tmp_file.write_text("x")
    watcher._handle_fs_event(str(tmp_file))

    png_file = tmp_path / "image.png"
    png_file.write_text("x")
    watcher._handle_fs_event(str(png_file))

    assert watcher._pending == {}
    with pytest.raises(queue.Empty):
        watcher._queue.get_nowait()


def test_oversized_file_is_skipped_and_warned(tmp_path, caplog):
    watcher = _make_watcher(tmp_path, max_file_size_mb=0.0001)  # ~104 byte limit
    big = tmp_path / "big.txt"
    big.write_bytes(b"0" * 1024)

    with caplog.at_level("WARNING"):
        watcher._handle_fs_event(str(big))

    assert watcher._pending == {}
    assert any("oversized" in record.message for record in caplog.records)


def test_identical_content_rewrite_is_not_reemitted(tmp_path):
    watcher = _make_watcher(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("same content")
    watcher._handle_fs_event(str(target))

    first = watcher._queue.get(timeout=2)
    assert first.event_type.value == "created"

    target.write_text("same content")  # rewritten, but bytes are identical
    watcher._handle_fs_event(str(target))

    with pytest.raises(queue.Empty):
        watcher._queue.get(timeout=0.3)

    _drain_pending_timers(watcher)


def test_modified_content_emits_modified_event(tmp_path):
    watcher = _make_watcher(tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("v1")
    watcher._handle_fs_event(str(target))
    first = watcher._queue.get(timeout=2)
    assert first.event_type.value == "created"

    target.write_text("v2 with different content")
    watcher._handle_fs_event(str(target))
    second = watcher._queue.get(timeout=2)
    assert second.event_type.value == "modified"
    assert second.content_hash != first.content_hash
