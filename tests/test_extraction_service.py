import threading
import time

from file_watcher.config import WatcherConfig
from file_watcher.extractor import ExtractionService
from file_watcher.models import EventType, ExtractionStatus, FileEvent
from tests.fixture_builders import make_docx


class _BrokenExecutor:
    """Simulates a worker pool whose stdout pipe to a frozen parent process
    broke -- every submit() raises, as real ProcessPoolExecutor does when it
    can't spawn a replacement worker (BrokenPipeError from _adjust_process_count).
    """

    def submit(self, *args, **kwargs):
        raise BrokenPipeError("[Errno 32] Broken pipe")

    def shutdown(self, wait=True, cancel_futures=False):
        pass


def _make_event(path, content_hash="hash1", event_type=EventType.CREATED):
    return FileEvent(
        path=str(path),
        event_type=event_type,
        extension=path.suffix.lower(),
        size_bytes=path.stat().st_size if path.exists() else 0,
        created_at=time.time(),
        modified_at=time.time(),
        file_id="id1",
        content_hash=content_hash,
    )


def test_process_docx_end_to_end(tmp_path):
    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"))
    service = ExtractionService(config)

    result = service.process(_make_event(path))
    assert result.status == ExtractionStatus.SUCCESS
    assert "First paragraph" in result.text
    assert result.word_count > 0
    assert result.processing_time_seconds >= 0


def test_deleted_event_is_skipped(tmp_path):
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"))
    service = ExtractionService(config)
    event = _make_event(tmp_path / "gone.docx", content_hash=None, event_type=EventType.DELETED)
    assert service.process(event) is None


def test_cache_hit_skips_reextraction(tmp_path, monkeypatch):
    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"))
    service = ExtractionService(config)
    event = _make_event(path, content_hash="stable-hash")

    first = service.process(event)
    assert first.status == ExtractionStatus.SUCCESS

    import file_watcher.extractor as extractor_module

    original = extractor_module.run_extraction
    calls = []

    def spy(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(extractor_module, "run_extraction", spy)

    second = service.process(event)
    assert second.text == first.text
    assert calls == []  # cache hit -- run_extraction never called on the second pass


def test_submit_async_via_worker_pool(tmp_path):
    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"), extraction_workers=1)
    service = ExtractionService(config)

    results = []
    done = threading.Event()

    def on_result(result):
        results.append(result)
        done.set()

    service.on_result(on_result)
    service.submit(_make_event(path, content_hash="async-hash"))

    try:
        assert done.wait(timeout=20)
        assert results[0].status == ExtractionStatus.SUCCESS
        assert "First paragraph" in results[0].text
    finally:
        service.shutdown()


def test_broken_worker_pool_is_recycled_not_retried_forever(tmp_path):
    """Regression test: a pool that can't spawn workers (e.g. its stdout
    pipe to a frozen parent process broke) must be torn down and replaced,
    not left in place -- otherwise every subsequent submit() leaks a new
    half-started worker process without ever succeeding.
    """
    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"), extraction_workers=1)
    service = ExtractionService(config)
    service._executor = _BrokenExecutor()  # pretend a real pool already broke

    results = []
    service.on_result(results.append)

    service.submit(_make_event(path, content_hash="broken-hash"))

    assert len(results) == 1
    assert results[0].status == ExtractionStatus.FAILED
    assert "Could not submit extraction job" in results[0].errors[0]
    assert service._executor is None  # recycled, not left broken

    try:
        # A subsequent submit() must get a fresh, working pool rather than
        # reusing (or endlessly failing against) the broken one.
        results.clear()
        done = threading.Event()
        service.on_result(lambda r: done.set())
        service.submit(_make_event(path, content_hash="recovered-hash"))
        assert done.wait(timeout=20)
        assert results[-1].status == ExtractionStatus.SUCCESS
    finally:
        service.shutdown()


def test_repeated_breakage_trips_circuit_breaker(tmp_path):
    """A persistently broken pool (not just a one-off) must stop spawning
    and discarding fresh worker-process batches -- that churn, left
    unchecked, is a real source of sudden memory spikes.
    """
    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"), extraction_workers=1)
    service = ExtractionService(config)

    results = []
    service.on_result(results.append)

    from file_watcher.extractor import _CIRCUIT_BREAKER_THRESHOLD

    for i in range(_CIRCUIT_BREAKER_THRESHOLD):
        service._executor = _BrokenExecutor()
        service.submit(_make_event(path, content_hash=f"broken-{i}"))

    assert len(results) == _CIRCUIT_BREAKER_THRESHOLD
    assert all(r.status == ExtractionStatus.FAILED for r in results)
    assert service._circuit_open_until > time.monotonic()  # cooldown is active

    # While the circuit is open, a submit must not touch the executor at all --
    # not even attempt to create a fresh pool (service._executor stays None,
    # it was last reset to None by _recycle_executor and _get_executor() is
    # never reached while the circuit is open).
    assert service._executor is None
    results.clear()
    service.submit(_make_event(path, content_hash="during-cooldown"))

    assert len(results) == 1
    assert results[0].status == ExtractionStatus.FAILED
    assert "temporarily paused" in results[0].errors[0]
    assert service._executor is None  # still never created

    service.shutdown()


def test_broken_pool_shutdown_runs_in_background_without_blocking_submit(tmp_path):
    """Shutdown of a broken pool must happen off-thread and non-blocking
    (`wait=False`) -- cooperative `wait=True` alone is NOT safe here: if the
    pool's IPC is broken, workers may never receive the shutdown sentinel
    and would hang forever, which is exactly what force-killing stragglers
    (tested separately below) exists to guard against."""
    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"), extraction_workers=1)
    service = ExtractionService(config)

    shutdown_calls = []
    shutdown_started = threading.Event()

    class _SlowBrokenExecutor(_BrokenExecutor):
        def shutdown(self, wait=True, cancel_futures=False):
            shutdown_calls.append({"wait": wait, "cancel_futures": cancel_futures})
            shutdown_started.set()

    service._executor = _SlowBrokenExecutor()
    results = []
    service.on_result(results.append)

    start = time.monotonic()
    service.submit(_make_event(path, content_hash="broken-bg"))
    elapsed = time.monotonic() - start

    assert len(results) == 1  # submit() itself returned promptly
    assert elapsed < 2.0  # not blocked on the background shutdown
    assert shutdown_started.wait(timeout=5)
    assert shutdown_calls[0]["wait"] is False
    service.shutdown()


class _FakeWorkerProcess:
    """Stands in for a `multiprocessing.Process` handle inside a broken
    pool's `_processes` dict. `dies_after=None` means it never exits on its
    own -- simulating a worker whose IPC pipe is broken and will never
    receive a cooperative shutdown sentinel.
    """

    def __init__(self, pid: int, dies_after=None):
        self.pid = pid
        self._dies_after = dies_after
        self._started = time.monotonic()
        self.killed = False
        self.joined = False

    def is_alive(self) -> bool:
        if self.killed:
            return False
        if self._dies_after is not None:
            return time.monotonic() - self._started < self._dies_after
        return True

    def kill(self) -> None:
        self.killed = True

    def join(self, timeout=None) -> None:
        self.joined = True


class _FakeBrokenPoolWithProcesses:
    def __init__(self, processes):
        self._processes = {p.pid: p for p in processes}
        self.shutdown_calls = []

    def submit(self, *args, **kwargs):
        raise BrokenPipeError("[Errno 32] Broken pipe")

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_calls.append({"wait": wait, "cancel_futures": cancel_futures})


def test_unresponsive_worker_is_force_killed_after_grace_period(tmp_path, monkeypatch):
    """The actual fix for memory ballooning into the tens/hundreds of GB:
    a worker that never exits on its own (broken IPC) must be force-killed
    rather than left running forever after every recycle.
    """
    import file_watcher.extractor as extractor_module

    monkeypatch.setattr(extractor_module, "_WORKER_KILL_GRACE_SECONDS", 0.1)
    monkeypatch.setattr(extractor_module, "_WORKER_KILL_JOIN_TIMEOUT_SECONDS", 0.5)

    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"), extraction_workers=1)
    service = ExtractionService(config)

    stuck_worker = _FakeWorkerProcess(pid=4242, dies_after=None)  # never exits on its own
    pool = _FakeBrokenPoolWithProcesses([stuck_worker])
    service._executor = pool

    results = []
    service.on_result(results.append)
    service.submit(_make_event(path, content_hash="stuck-worker-hash"))

    assert len(results) == 1
    assert results[0].status == ExtractionStatus.FAILED

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not stuck_worker.killed:
        time.sleep(0.05)

    assert stuck_worker.killed is True
    assert stuck_worker.joined is True
    assert pool.shutdown_calls == [{"wait": False, "cancel_futures": True}]
    service.shutdown()


def test_worker_that_exits_on_its_own_is_not_force_killed(tmp_path, monkeypatch):
    """A worker that responds to the cooperative shutdown within the grace
    period should be left alone -- force-killing is a fallback, not the
    default path."""
    import file_watcher.extractor as extractor_module

    monkeypatch.setattr(extractor_module, "_WORKER_KILL_GRACE_SECONDS", 2.0)
    monkeypatch.setattr(extractor_module, "_WORKER_KILL_JOIN_TIMEOUT_SECONDS", 0.5)

    path = make_docx(tmp_path / "report.docx")
    config = WatcherConfig(extraction_cache_file=str(tmp_path / "cache.json"), extraction_workers=1)
    service = ExtractionService(config)

    cooperative_worker = _FakeWorkerProcess(pid=99, dies_after=0.05)  # exits well within the grace period
    pool = _FakeBrokenPoolWithProcesses([cooperative_worker])
    service._executor = pool

    results = []
    service.on_result(results.append)
    service.submit(_make_event(path, content_hash="cooperative-hash"))

    time.sleep(0.5)  # comfortably past dies_after, still within the grace period

    assert cooperative_worker.killed is False
    assert cooperative_worker.joined is False
    service.shutdown()
