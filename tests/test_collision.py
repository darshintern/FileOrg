from file_watcher.collision import find_duplicate, same_volume, unique_destination


def test_unique_destination_returns_plain_name_when_free(tmp_path):
    assert unique_destination(tmp_path, "doc.txt") == tmp_path / "doc.txt"


def test_unique_destination_increments_past_existing_collisions(tmp_path):
    (tmp_path / "doc.txt").write_text("a")
    (tmp_path / "doc (1).txt").write_text("b")

    result = unique_destination(tmp_path, "doc.txt")

    assert result == tmp_path / "doc (2).txt"


def test_find_duplicate_none_when_slot_free(tmp_path):
    assert find_duplicate(tmp_path, "doc.txt", "somehash") is None


def test_find_duplicate_none_when_content_differs(tmp_path):
    (tmp_path / "doc.txt").write_text("existing content")
    from file_watcher.filters import compute_file_hash

    incoming = tmp_path / "incoming.txt"
    incoming.write_text("different content")
    incoming_hash = compute_file_hash(incoming)

    assert find_duplicate(tmp_path, "doc.txt", incoming_hash) is None


def test_find_duplicate_found_when_content_identical(tmp_path):
    (tmp_path / "doc.txt").write_text("same bytes")
    from file_watcher.filters import compute_file_hash

    incoming = tmp_path / "incoming.txt"
    incoming.write_text("same bytes")
    incoming_hash = compute_file_hash(incoming)

    result = find_duplicate(tmp_path, "doc.txt", incoming_hash)

    assert result == tmp_path / "doc.txt"


def test_find_duplicate_none_when_source_hash_is_none(tmp_path):
    (tmp_path / "doc.txt").write_text("anything")
    assert find_duplicate(tmp_path, "doc.txt", None) is None


def test_same_volume_true_for_paths_under_the_same_tmp_dir(tmp_path):
    a = tmp_path / "a" / "file.txt"
    b = tmp_path / "b" / "file.txt"
    a.parent.mkdir()
    b.parent.mkdir()
    a.write_text("x")

    assert same_volume(a, b) is True


def test_same_volume_handles_destination_that_does_not_exist_yet(tmp_path):
    src = tmp_path / "src.txt"
    src.write_text("x")
    dest_dir = tmp_path / "brand_new_subdir"

    assert same_volume(src, dest_dir / "dest.txt") is True
