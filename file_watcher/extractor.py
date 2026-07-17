"""ExtractionService: Step 2 of the pipeline.

Takes FileEvents from the folder watcher (Step 1) and produces
ExtractionResults for the classifier (Step 3). Never raises out of
process()/submit() -- any per-file failure is captured in the result's
status/errors instead of crashing the service.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Callable, Optional

from .config import WatcherConfig
from .dependency_check import DependencyAvailability, check_dependencies, log_dependency_report
from .extraction_cache import ExtractionCache
from .extractors import docx_extractor, doc_legacy_extractor, odt_extractor, pdf_extractor, rtf_extractor, text_extractor
from .models import EventType, ExtractionMethod, ExtractionOutcome, ExtractionResult, ExtractionStatus, FileEvent

logger = logging.getLogger("file_watcher.extractor")

ResultCallback = Callable[[ExtractionResult], None]

# A confirmed BrokenProcessPool (the pool itself reports it can no longer be
# used -- e.g. a worker's IPC pipe to a frozen parent process died) is an
# unambiguous, severe signal: open the circuit immediately rather than
# waiting for repeated occurrences. A generic submit failure (which could be
# a one-off) still gets the more lenient threshold below.
_CIRCUIT_BREAKER_THRESHOLD = 2
_CIRCUIT_BREAKER_WINDOW_SECONDS = 60.0
_CIRCUIT_BREAKER_COOLDOWN_SECONDS = 600.0

# How long to wait for a broken pool's worker processes to exit on their own
# before forcibly killing them. A cooperative `shutdown(wait=True)` alone is
# NOT sufficient here: if the pool is broken because its IPC pipe is dead,
# workers may never receive the shutdown sentinel and would otherwise sit
# around as unreaped zombie processes forever -- every recycle piling on
# more of them. This is the actual mechanism behind reports of memory usage
# climbing into the tens/hundreds of GB: not one leaked pool, but every
# single one ever created, never confirmed dead.
_WORKER_KILL_GRACE_SECONDS = 5.0
_WORKER_KILL_JOIN_TIMEOUT_SECONDS = 3.0

_EXTRACTOR_MAP = {
    ".txt": text_extractor.extract,
    ".md": text_extractor.extract,
    ".rtf": rtf_extractor.extract,
    ".docx": docx_extractor.extract,
    ".odt": odt_extractor.extract,
    ".doc": doc_legacy_extractor.extract,
    ".pdf": pdf_extractor.extract,
}


def run_extraction(path_str: str, extension: str, content_hash: str | None, config: WatcherConfig, availability: DependencyAvailability) -> ExtractionResult:
    """Module-level (not a method) so it stays picklable for ProcessPoolExecutor."""
    start = time.monotonic()
    handler = _EXTRACTOR_MAP.get(extension.lower())

    if handler is None:
        outcome = ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.NONE, errors=[f"Unsupported extension: {extension}"])
    else:
        try:
            outcome = handler(Path(path_str), config, availability)
        except Exception as exc:  # noqa: BLE001 -- a bug in one format must not take down the pipeline
            logger.exception("Unhandled extractor error for %s", path_str)
            outcome = ExtractionOutcome(status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.NONE, errors=[f"Unhandled extractor exception: {exc}"])

    elapsed = time.monotonic() - start
    word_count = len(outcome.text.split()) if outcome.text else 0

    return ExtractionResult(
        source_path=path_str,
        content_hash=content_hash,
        status=outcome.status,
        extraction_method=outcome.extraction_method,
        text=outcome.text,
        quality=outcome.quality,
        ocr_confidence=outcome.ocr_confidence,
        page_count=outcome.page_count,
        word_count=word_count,
        warnings=outcome.warnings,
        errors=outcome.errors,
        processing_time_seconds=round(elapsed, 3),
    )


class ExtractionService:
    """Usage:
        service = ExtractionService(config)
        service.on_result(lambda result: print(result))
        service.submit(file_event)   # async, worker-pool backed
        ...
        service.shutdown()

    Or synchronously: `result = service.process(file_event)`.
    """

    def __init__(self, config: WatcherConfig, cache: Optional[ExtractionCache] = None) -> None:
        self.config = config
        self.availability = check_dependencies()
        log_dependency_report(self.availability, logger)

        self.cache = cache or ExtractionCache(config.resolved_extraction_cache_file(), max_entries=config.extraction_cache_max_entries)
        self._callbacks: list[ResultCallback] = []
        self._lock = threading.Lock()
        self._executor: concurrent.futures.ProcessPoolExecutor | None = None
        self._recycle_timestamps: list[float] = []
        self._circuit_open_until: float = 0.0

    def on_result(self, callback: ResultCallback) -> None:
        self._callbacks.append(callback)

    def process(self, file_event: FileEvent) -> Optional[ExtractionResult]:
        """Synchronous single-file extraction -- no worker pool involved."""
        if file_event.event_type == EventType.DELETED:
            logger.info("Skipping extraction for deleted file: %s", file_event.path)
            return None

        cached = self.cache.get(file_event.content_hash)
        if cached is not None:
            logger.info("Cache hit, skipping re-extraction: %s", file_event.path)
            return cached

        result = run_extraction(file_event.path, file_event.extension, file_event.content_hash, self.config, self.availability)
        if result.content_hash and result.status == ExtractionStatus.SUCCESS:
            self.cache.set(result.content_hash, result)
        return result

    def submit(self, file_event: FileEvent) -> None:
        """Async: enqueue on the worker pool and dispatch to callbacks when done."""
        if file_event.event_type == EventType.DELETED:
            logger.info("Skipping extraction for deleted file: %s", file_event.path)
            return

        cached = self.cache.get(file_event.content_hash)
        if cached is not None:
            logger.info("Cache hit, skipping re-extraction: %s", file_event.path)
            self._dispatch(cached)
            return

        if time.monotonic() < self._circuit_open_until:
            logger.warning(
                "Extraction worker pool circuit is open (repeated recent failures); skipping %s until it cools down",
                file_event.path,
            )
            self._dispatch(
                ExtractionResult(
                    source_path=file_event.path,
                    content_hash=file_event.content_hash,
                    status=ExtractionStatus.FAILED,
                    extraction_method=ExtractionMethod.NONE,
                    errors=["Extraction temporarily paused after repeated worker-pool failures; will resume automatically"],
                )
            )
            return

        try:
            executor = self._get_executor()
            future = executor.submit(run_extraction, file_event.path, file_event.extension, file_event.content_hash, self.config, self.availability)
            future.add_done_callback(lambda f, path=file_event.path: self._on_future_done(f, path))
        except BrokenProcessPool as exc:
            # Unambiguous: the pool itself confirms it can never be used
            # again. Open the circuit immediately rather than waiting for
            # repeats -- see the module-level comment on why waiting here
            # is how zombie workers accumulate into a severe memory leak.
            logger.error("Extraction worker pool confirmed broken for %s; recycling and pausing new pool creation", file_event.path)
            self._recycle_executor(confirmed_broken=True)
            self._dispatch(
                ExtractionResult(
                    source_path=file_event.path,
                    content_hash=file_event.content_hash,
                    status=ExtractionStatus.FAILED,
                    extraction_method=ExtractionMethod.NONE,
                    errors=[f"Extraction worker pool broken: {exc}"],
                )
            )
        except Exception as exc:  # noqa: BLE001 -- a broken pool must not silently leak a new worker on every retry
            logger.exception("Failed to submit extraction job for %s; recycling the worker pool", file_event.path)
            self._recycle_executor()
            self._dispatch(
                ExtractionResult(
                    source_path=file_event.path,
                    content_hash=file_event.content_hash,
                    status=ExtractionStatus.FAILED,
                    extraction_method=ExtractionMethod.NONE,
                    errors=[f"Could not submit extraction job: {exc}"],
                )
            )

    def _get_executor(self) -> concurrent.futures.ProcessPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = concurrent.futures.ProcessPoolExecutor(max_workers=self.config.extraction_workers)
            return self._executor

    def _recycle_executor(self, confirmed_broken: bool = False) -> None:
        """Tears down a broken worker pool so the next submit() starts a
        fresh one, instead of retrying against the same broken pool forever
        -- which otherwise leaks a new half-started worker process on every
        single subsequent file event.

        `confirmed_broken=True` (a `BrokenProcessPool` was actually raised,
        an unambiguous signal) opens the circuit breaker immediately instead
        of waiting for repeats. Either way, the actual worker-process
        cleanup happens in `_shutdown_broken_pool` on a background thread,
        which force-kills stragglers rather than trusting cooperative
        shutdown alone -- see that method's docstring.
        """
        with self._lock:
            broken, self._executor = self._executor, None

        now = time.monotonic()
        if confirmed_broken:
            self._circuit_open_until = now + _CIRCUIT_BREAKER_COOLDOWN_SECONDS
            self._recycle_timestamps = []
            logger.error(
                "Extraction worker pool confirmed broken; pausing new pool creation for %.0fs",
                _CIRCUIT_BREAKER_COOLDOWN_SECONDS,
            )
        else:
            self._recycle_timestamps = [t for t in self._recycle_timestamps if now - t < _CIRCUIT_BREAKER_WINDOW_SECONDS]
            self._recycle_timestamps.append(now)
            if len(self._recycle_timestamps) >= _CIRCUIT_BREAKER_THRESHOLD:
                self._circuit_open_until = now + _CIRCUIT_BREAKER_COOLDOWN_SECONDS
                logger.error(
                    "Extraction worker pool failed %d times in the last %.0fs; pausing new pool creation for %.0fs "
                    "instead of continuing to spawn/discard worker processes",
                    len(self._recycle_timestamps), _CIRCUIT_BREAKER_WINDOW_SECONDS, _CIRCUIT_BREAKER_COOLDOWN_SECONDS,
                )

        if broken is not None:
            threading.Thread(target=self._shutdown_broken_pool, args=(broken,), daemon=True, name="extraction-pool-shutdown").start()

    def _shutdown_broken_pool(self, pool: concurrent.futures.ProcessPoolExecutor) -> None:
        """Runs off the calling thread so a slow/hung shutdown can't block
        submit(). Grabs the pool's worker `Process` handles *before*
        requesting shutdown, waits a bounded grace period for them to exit
        on their own, then force-kills (SIGKILL) any still alive.

        This is the actual fix for reports of memory ballooning into the
        tens/hundreds of GB: a cooperative `shutdown(wait=True)` alone
        assumes workers will receive and act on a shutdown sentinel sent
        over the pool's IPC queue -- but the whole reason this pool needed
        recycling is that its IPC is broken. Workers that never receive
        that sentinel don't exit; without forcing the issue, every single
        recycle leaves its full batch of worker processes running forever,
        and the circuit breaker only stops *new* pools from being created,
        it doesn't clean up ones already leaked this way.
        """
        processes = list(getattr(pool, "_processes", {}).values())
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001 -- pool is already broken and being discarded either way
            logger.exception("Error requesting shutdown of broken worker pool (continuing to check for stragglers)")

        if not processes:
            return

        deadline = time.monotonic() + _WORKER_KILL_GRACE_SECONDS
        while time.monotonic() < deadline and any(p.is_alive() for p in processes):
            time.sleep(0.1)

        for p in processes:
            if not p.is_alive():
                continue
            logger.warning("Extraction worker process (pid=%s) did not exit on its own; force-killing", p.pid)
            try:
                p.kill()
                p.join(timeout=_WORKER_KILL_JOIN_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 -- best-effort; nothing else to do if even kill() fails
                logger.exception("Failed to force-kill worker process pid=%s", p.pid)

    def _on_future_done(self, future: concurrent.futures.Future, path: str) -> None:
        try:
            result = future.result()
        except BrokenProcessPool as exc:
            logger.error("Extraction worker pool confirmed broken while processing %s; recycling and pausing new pool creation", path)
            self._recycle_executor(confirmed_broken=True)
            result = ExtractionResult(source_path=path, status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.NONE, errors=[f"Worker pool broken: {exc}"])
        except Exception as exc:  # noqa: BLE001 -- a worker crash must not take down the service
            logger.exception("Extraction worker crashed for %s", path)
            result = ExtractionResult(source_path=path, status=ExtractionStatus.FAILED, extraction_method=ExtractionMethod.NONE, errors=[f"Worker crashed: {exc}"])

        if result.content_hash and result.status == ExtractionStatus.SUCCESS:
            self.cache.set(result.content_hash, result)
        self._dispatch(result)

    def _dispatch(self, result: ExtractionResult) -> None:
        for callback in self._callbacks:
            try:
                callback(result)
            except Exception:
                logger.exception("Result callback raised for %s", result.source_path)

    def shutdown(self, wait: bool = True) -> None:
        with self._lock:
            if self._executor is not None:
                self._executor.shutdown(wait=wait)
                self._executor = None
