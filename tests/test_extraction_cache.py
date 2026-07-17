from file_watcher.extraction_cache import ExtractionCache
from file_watcher.models import ExtractionMethod, ExtractionResult, ExtractionStatus


def _result(source_path: str, text: str = "some text") -> ExtractionResult:
    return ExtractionResult(
        source_path=source_path,
        status=ExtractionStatus.SUCCESS,
        extraction_method=ExtractionMethod.PLAIN_TEXT,
        text=text,
        content_hash=f"hash-{source_path}",
    )


def test_get_set_roundtrip(tmp_path):
    cache = ExtractionCache(tmp_path / "cache.json", max_entries=10)
    cache.set("hash1", _result("/a.txt", "hello world"))

    cached = cache.get("hash1")
    assert cached is not None
    assert cached.text == "hello world"
    assert cache.get("nonexistent") is None
    assert cache.get(None) is None


def test_persists_to_disk_and_reloads(tmp_path):
    cache_file = tmp_path / "cache.json"
    cache = ExtractionCache(cache_file, max_entries=10)
    cache.set("hash1", _result("/a.txt"))

    assert cache_file.exists()
    reloaded = ExtractionCache(cache_file, max_entries=10)
    assert reloaded.get("hash1") is not None


def test_evicts_least_recently_used_once_over_cap(tmp_path):
    cache = ExtractionCache(tmp_path / "cache.json", max_entries=3)
    for i in range(3):
        cache.set(f"hash{i}", _result(f"/{i}.txt"))

    # Touch hash0 so it's the most-recently-used, not the next eviction candidate.
    cache.get("hash0")

    # Adding a 4th entry should evict the least-recently-used (hash1, since
    # hash0 was just touched and hash2 was the most recently *set*).
    cache.set("hash3", _result("/3.txt"))

    assert cache.get("hash1") is None  # evicted
    assert cache.get("hash0") is not None
    assert cache.get("hash2") is not None
    assert cache.get("hash3") is not None


def test_cap_holds_over_many_inserts(tmp_path):
    cache = ExtractionCache(tmp_path / "cache.json", max_entries=5)
    for i in range(200):
        cache.set(f"hash{i}", _result(f"/{i}.txt"))

    assert len(cache._data) == 5
    # Only the most recent 5 should survive.
    for i in range(195, 200):
        assert cache.get(f"hash{i}") is not None


def test_loading_an_oversized_existing_cache_file_trims_on_init(tmp_path):
    cache_file = tmp_path / "cache.json"
    big_cache = ExtractionCache(cache_file, max_entries=1000)
    for i in range(50):
        big_cache.set(f"hash{i}", _result(f"/{i}.txt"))

    # Simulate the cap shrinking (e.g. after a config change) -- opening
    # with a smaller max_entries should trim immediately, not wait for a
    # future set() call.
    reopened = ExtractionCache(cache_file, max_entries=10)
    assert len(reopened._data) == 10
