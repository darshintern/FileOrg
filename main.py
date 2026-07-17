"""Standalone example: watch a folder (Step 1), extract text (Step 2),
classify into a category (Step 3), and physically file it (Step 4) --
printing all four stages to console.

Usage:
    python main.py [path/to/config.yaml]

If no config path is given, or the file doesn't exist, defaults are used
(watching the current directory non-recursively is NOT the default --
you must set watch_paths, see config.example.yaml). Categories come from
a separate taxonomy file -- see categories.example.yaml. Filed/staged
output goes under `organized_root` (defaults to an "Organized" folder next
to the first watched path) -- see config.example.yaml's Step 4 section.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading

from file_watcher import (
    ClassificationResult,
    ClassifierService,
    ExtractionResult,
    ExtractionService,
    FileEvent,
    FileMoverService,
    FolderWatcher,
    MoveResult,
    load_config,
)
from file_watcher.app_db import AppDatabase
from file_watcher.config import default_state_dir


def print_event(event: FileEvent) -> None:
    print(f"[WATCH]     {event.event_type.value.upper()} {event.path} "
          f"({event.size_bytes} bytes, ext={event.extension})")


def print_extraction(result: ExtractionResult) -> None:
    print(f"[EXTRACT]   {result.status.value.upper()} {result.source_path} "
          f"method={result.extraction_method.value} quality={result.quality} "
          f"words={result.word_count} pages={result.page_count} "
          f"time={result.processing_time_seconds}s")
    if result.warnings:
        print(f"            warnings: {result.warnings}")
    if result.errors:
        print(f"            errors: {result.errors}")


def print_classification(result: ClassificationResult) -> None:
    print(f"[CLASSIFY]  {result.decision_path.value.upper()} {result.source_path} "
          f"category={result.category} top={result.top_category}:{result.top_score} "
          f"runner_up={result.runner_up_category}:{result.runner_up_score} "
          f"time={result.processing_time_seconds}s")
    if result.errors:
        print(f"            errors: {result.errors}")


def print_move(result: MoveResult) -> None:
    print(f"[MOVE]      {result.status.value.upper()} {result.source_path} "
          f"-> {result.dest_path} category={result.category}")
    if result.error:
        print(f"            error: {result.error}")


def main() -> None:
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    config = load_config(config_path)

    logging.basicConfig(
        level=getattr(logging, config.log_level),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    if not config.watch_paths:
        print(f"No watch_paths configured (checked {config_path}). "
              "Add at least one directory to a config file and re-run.")
        sys.exit(1)

    watcher = FolderWatcher(config)
    extraction_service = ExtractionService(config)
    classifier_service = ClassifierService(config)  # loads the embedding model -- fails loudly if that fails
    app_db = AppDatabase(default_state_dir() / "app.sqlite3")
    mover = FileMoverService(config, app_db, taxonomy=classifier_service.taxonomy)

    watcher.on_event(print_event)
    watcher.on_event(extraction_service.submit)

    def on_extracted(result: ExtractionResult) -> None:
        print_extraction(result)
        classification = classifier_service.classify(result)
        print_classification(classification)
        print_move(mover.move(classification))

    extraction_service.on_result(on_extracted)

    stop_event = threading.Event()

    def handle_signal(signum, frame):
        stop_event.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    watcher.start()
    print(f"Watching {config.watch_paths} (recursive={config.recursive}). Press Ctrl+C to stop.")
    print(f"Filing into {config.resolved_organized_root()} "
          f"(review staging: {config.resolved_review_staging_folder()}).")
    stop_event.wait()

    print("Shutting down...")
    watcher.stop()
    extraction_service.shutdown()
    classifier_service.shutdown()
    app_db.close()


if __name__ == "__main__":
    main()
