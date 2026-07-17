import pytest

from file_watcher.file_mover import move_file, undo_move


def test_move_file_creates_dest_dir_and_moves(tmp_path):
    src = tmp_path / "doc.txt"
    src.write_text("hello")
    dest_dir = tmp_path / "Finance" / "Invoices"

    result = move_file(src, dest_dir)

    assert result == dest_dir / "doc.txt"
    assert result.exists()
    assert not src.exists()
    assert result.read_text() == "hello"


def test_move_file_renames_on_collision(tmp_path):
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()
    (dest_dir / "doc.txt").write_text("existing")

    src = tmp_path / "doc.txt"
    src.write_text("new content")

    result = move_file(src, dest_dir)

    assert result == dest_dir / "doc (1).txt"
    assert result.read_text() == "new content"
    assert (dest_dir / "doc.txt").read_text() == "existing"


def test_move_file_missing_source_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        move_file(tmp_path / "does_not_exist.txt", tmp_path / "dest")


def test_undo_move_restores_original_location(tmp_path):
    original = tmp_path / "inbox" / "doc.txt"
    original.parent.mkdir()
    original.write_text("content")

    moved = move_file(original, tmp_path / "Finance" / "Invoices")
    restored = undo_move(moved, original)

    assert restored == original
    assert restored.exists()
    assert restored.read_text() == "content"
    assert not moved.exists()


def test_undo_move_renames_if_original_slot_reoccupied(tmp_path):
    original = tmp_path / "inbox" / "doc.txt"
    original.parent.mkdir()
    original.write_text("content")
    moved = move_file(original, tmp_path / "Finance" / "Invoices")

    # Something else now occupies the original path.
    original.write_text("a different file")

    restored = undo_move(moved, original)
    assert restored == tmp_path / "inbox" / "doc (1).txt"
    assert restored.read_text() == "content"
    assert original.read_text() == "a different file"
