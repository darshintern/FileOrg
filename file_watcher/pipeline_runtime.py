"""Wires Steps 1-3 (watcher, extractor, classifier) together with file
moving, the review queue, activity log, and undo log -- the glue the GUI's
API layer drives. This replaces main.py's procedural script with a
controllable, restartable runtime.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

from .app_db import AppDatabase, GuiSettings
from .classifier import ClassifierService
from .config import WatcherConfig
from .extractor import ExtractionService
from .file_mover import move_file, undo_move
from .models import DecisionPath, ExtractionResult
from .topic_extractor import derive_topic
from .watcher import FolderWatcher

logger = logging.getLogger("file_watcher.pipeline_runtime")

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9 _.\-]+")
_PREVIEW_TEXT_CHARS = 3000  # ~500 words -- stored so the review-queue preview pane has enough to show


def sanitize_folder_name(name: str) -> str:
    """Shared by category-folder creation and Projects subfolder creation
    (api.py) so both use identical filesystem-safe naming rules."""
    cleaned = _SAFE_NAME_RE.sub("", name).strip()
    return cleaned or "Uncategorized"


class ReviewItemNotFound(Exception):
    pass


class UnknownCategory(Exception):
    pass


class FileNotIndexed(Exception):
    pass


class PipelineRuntime:
    def __init__(
        self,
        config: WatcherConfig,
        gui_settings: GuiSettings,
        app_db: AppDatabase,
        watcher: Optional[FolderWatcher] = None,
        extraction_service: Optional[ExtractionService] = None,
        classifier_service: Optional[ClassifierService] = None,
    ) -> None:
        self.config = config
        self.gui_settings = gui_settings
        self.db = app_db

        self.watcher = watcher or FolderWatcher(config)
        self.extraction_service = extraction_service or ExtractionService(config)
        # Raises loudly if the embedding model fails to load -- no LLM fallback for this step.
        self.classifier_service = classifier_service or ClassifierService(config)

        self._paused = threading.Event()
        if gui_settings.paused:
            self._paused.set()
        self._started = False
        self._folder_unavailable_since: dict[str, float] = {}

    @property
    def taxonomy(self):
        return self.classifier_service.taxonomy

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self.db.clear_all_snoozes()  # snoozed items reappear on next app launch, per spec
        self.watcher.on_event(self._on_watch_event)
        self.extraction_service.on_result(self._on_extracted)
        self.watcher.start()
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        self.watcher.stop()
        self.extraction_service.shutdown()
        self.classifier_service.shutdown()
        self._started = False

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def unavailable_folders(self) -> list[str]:
        """Configured watch folders that don't currently exist (e.g. an
        external drive was unplugged, or the folder was deleted)."""
        return [p for p in self.config.watch_paths if not Path(p).is_dir()]

    def unavailable_folders_detail(self) -> list[dict]:
        """Like `unavailable_folders`, but also tracks how long each one has
        been unreachable -- called from `/status` on every poll, which is
        what samples the "since" timestamp. Used for the dashboard's
        "hasn't been reachable for N hours" banner."""
        now = time.time()
        currently_unavailable = set()
        result = []
        for path in self.config.watch_paths:
            if Path(path).is_dir():
                continue
            currently_unavailable.add(path)
            since = self._folder_unavailable_since.setdefault(path, now)
            result.append({"path": path, "unavailable_since": since})

        # Stop tracking anything that's reachable again.
        for path in list(self._folder_unavailable_since):
            if path not in currently_unavailable:
                del self._folder_unavailable_since[path]

        return result

    # -- file index (every file the pipeline has touched, for the Files browser) --

    def _upsert_file_index_raw(
        self,
        content_hash: Optional[str],
        current_path: Path,
        status: str,
        category: Optional[str] = None,
        error: Optional[str] = None,
        topic_heading: Optional[str] = None,
        topic_keywords: Optional[list] = None,
        text_preview: Optional[str] = None,
        project: Optional[str] = None,
    ) -> None:
        if not content_hash:
            return  # shouldn't normally happen, but nothing to key the index row on
        try:
            size_bytes = current_path.stat().st_size
        except OSError:
            size_bytes = None
        self.db.upsert_file_index(
            content_hash=content_hash,
            current_path=str(current_path),
            filename=current_path.name,
            status=status,
            extension=current_path.suffix.lower(),
            size_bytes=size_bytes,
            category=category,
            topic_heading=topic_heading,
            topic_keywords=topic_keywords or [],
            text_preview=text_preview,
            error=error,
            project=project,
        )

    def _index_processed_file(
        self,
        extraction: ExtractionResult,
        current_path: Path,
        status: str,
        category: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        topic = derive_topic(extraction.text) if extraction.text else {"heading": None, "keywords": []}
        text_preview = extraction.text[:300] if extraction.text else None
        self._upsert_file_index_raw(
            extraction.content_hash, current_path, status, category, error, topic["heading"], topic["keywords"], text_preview
        )

    # -- pipeline wiring ------------------------------------------------------

    def _on_watch_event(self, event) -> None:
        if self._paused.is_set():
            return
        self.extraction_service.submit(event)

    def _on_extracted(self, extraction: ExtractionResult) -> None:
        if self._paused.is_set():
            return
        if extraction.content_hash and self.db.is_ignored(extraction.content_hash):
            logger.info("Skipping permanently-ignored file: %s", extraction.source_path)
            return
        try:
            classification = self.classifier_service.classify(extraction)
        except Exception as exc:  # noqa: BLE001 -- one bad document must never stop the pipeline
            logger.exception("Unhandled classification error for %s", extraction.source_path)
            self._route_to_review(extraction, None, error=f"Classification crashed: {exc}")
            return

        if classification.decision_path == DecisionPath.AUTO_FILED:
            self._auto_file(extraction, classification)
        else:
            self._route_to_review(extraction, classification)

    def _auto_file(self, extraction: ExtractionResult, classification) -> None:
        category = self.taxonomy.get(classification.category)
        if category is None:
            self._route_to_review(extraction, classification, error=f"Category '{classification.category}' no longer exists in the taxonomy")
            return

        dest_dir = Path(self.gui_settings.organized_root) / category.path
        try:
            moved_path = move_file(extraction.source_path, dest_dir)
        except FileNotFoundError:
            logger.warning("File vanished before it could be auto-filed: %s", extraction.source_path)
            return
        except OSError as exc:
            logger.exception("Failed to auto-file %s", extraction.source_path)
            self._route_to_review(extraction, classification, error=f"Could not move file: {exc}")
            return

        self.db.add_activity(
            file_path=str(moved_path),
            filename=moved_path.name,
            category=classification.category,
            decision_path=DecisionPath.AUTO_FILED.value,
            auto_filed=True,
        )
        self.db.add_undo_entry(
            original_path=extraction.source_path, dest_path=str(moved_path), category=classification.category, content_hash=extraction.content_hash
        )
        self._index_processed_file(extraction, moved_path, status="auto_filed", category=classification.category)
        logger.info("Auto-filed %s -> %s", extraction.source_path, moved_path)

    def _route_to_review(self, extraction: ExtractionResult, classification, error: Optional[str] = None) -> None:
        staging_dir = Path(self.gui_settings.pending_staging_folder)
        try:
            staged_path = move_file(extraction.source_path, staging_dir)
        except FileNotFoundError:
            logger.warning("File vanished before it could be staged for review: %s", extraction.source_path)
            return
        except OSError as exc:
            logger.exception("Failed to stage %s for review", extraction.source_path)
            staged_path = Path(extraction.source_path)  # best effort: leave it where it is, still record the review item
            error = f"{error + '; ' if error else ''}Could not move to staging folder: {exc}"

        candidates = []
        reason = classification.decision_path.value if classification is not None else "processing_error"
        combined_errors = list(extraction.errors)
        if classification is not None:
            combined_errors += classification.errors
            if classification.top_category is not None:
                candidates.append({"category": classification.top_category, "score": classification.top_score})
            if classification.runner_up_category is not None:
                candidates.append({"category": classification.runner_up_category, "score": classification.runner_up_score})
        if error:
            combined_errors.append(error)

        classification_text = ""
        try:
            if extraction.text:
                classification_text = self.classifier_service.get_classification_text(extraction)
        except Exception:  # noqa: BLE001
            logger.exception("Could not build classification text preview for %s", extraction.source_path)

        error_summary = "; ".join(combined_errors) if combined_errors else None
        self.db.add_review_item(
            staged_path=str(staged_path),
            original_path=extraction.source_path,
            filename=Path(extraction.source_path).name,
            extension=Path(extraction.source_path).suffix.lower(),
            text_snippet=classification_text[:_PREVIEW_TEXT_CHARS] or extraction.text[:_PREVIEW_TEXT_CHARS],
            candidates=candidates,
            reason=reason,
            error=error_summary,
            content_hash=extraction.content_hash,
        )
        self._index_processed_file(extraction, staged_path, status="pending_review", error=error_summary)
        logger.info("Routed to review (%s): %s", reason, extraction.source_path)

    # -- review queue actions -------------------------------------------------

    def confirm_review_item(
        self,
        item_id: int,
        category_name: str,
        new_category_description: Optional[str] = None,
        new_category_keywords: Optional[list[str]] = None,
    ) -> Path:
        item = self.db.get_review_item(item_id)
        if item is None:
            raise ReviewItemNotFound(f"No review item with id {item_id}")

        category = self.taxonomy.get(category_name)
        if category is None:
            if new_category_description is None:
                raise UnknownCategory(f"Unknown category: {category_name}")
            self.taxonomy.add_category(
                name=category_name,
                path=sanitize_folder_name(category_name),
                description=new_category_description,
                keywords=new_category_keywords or [],
            )
            category = self.taxonomy.get(category_name)

        dest_dir = Path(self.gui_settings.organized_root) / category.path
        moved_path = move_file(item["staged_path"], dest_dir)

        self.classifier_service.record_correction(item["original_path"], category_name, item["text_snippet"])

        self.db.add_activity(
            file_path=str(moved_path),
            filename=item["filename"],
            category=category_name,
            decision_path="confirmed",
            auto_filed=False,
        )
        content_hash = item.get("content_hash")
        self.db.add_undo_entry(original_path=item["original_path"], dest_path=str(moved_path), category=category_name, content_hash=content_hash)
        self.db.remove_review_item(item_id)

        text_snippet = item.get("text_snippet") or ""
        topic = derive_topic(text_snippet) if text_snippet else {"heading": None, "keywords": []}
        self._upsert_file_index_raw(
            content_hash, moved_path, status="confirmed", category=category_name,
            topic_heading=topic["heading"], topic_keywords=topic["keywords"], text_preview=text_snippet[:300] or None,
        )
        return moved_path

    def bulk_confirm(self, item_ids: list[int], category_name: str) -> dict:
        succeeded, failed = [], []
        for item_id in item_ids:
            try:
                self.confirm_review_item(item_id, category_name)
                succeeded.append(item_id)
            except Exception as exc:  # noqa: BLE001 -- one failure must not stop the rest of the bulk action
                logger.exception("Bulk confirm failed for review item %s", item_id)
                failed.append({"id": item_id, "error": str(exc)})
        return {"succeeded": succeeded, "failed": failed}

    def snooze_review_item(self, item_id: int, until_timestamp: float) -> None:
        """Defers a review item without categorizing it -- it drops out of
        `list_review_queue()` until `until_timestamp` passes, or until the
        app is next started (`start()` unsnoozes everything unconditionally)."""
        item = self.db.get_review_item(item_id)
        if item is None:
            raise ReviewItemNotFound(f"No review item with id {item_id}")
        self.db.set_snooze(item_id, until_timestamp)

    def unsnooze_review_item(self, item_id: int) -> None:
        """Brings a snoozed item back into the review queue immediately."""
        item = self.db.get_review_item(item_id)
        if item is None:
            raise ReviewItemNotFound(f"No review item with id {item_id}")
        self.db.set_snooze(item_id, 0.0)

    def ignore_review_item(self, item_id: int) -> Path:
        """Permanently excludes a file from processing: moves it back to its
        original folder (collision-safe, same as an undo) and records it in
        the ignore list by content hash so it's never re-queued even if the
        watcher sees it again."""
        item = self.db.get_review_item(item_id)
        if item is None:
            raise ReviewItemNotFound(f"No review item with id {item_id}")

        restored_path = move_file(item["staged_path"], Path(item["original_path"]).parent)

        content_hash = item.get("content_hash")
        if content_hash:
            self.db.add_ignored_file(content_hash=content_hash, filename=item["filename"], original_path=item["original_path"])
        else:
            logger.warning(
                "Ignoring review item %s without a content hash -- it won't be automatically re-suppressed if seen again",
                item_id,
            )

        self.db.add_activity(
            file_path=str(restored_path), filename=item["filename"], category=None,
            decision_path="ignored", auto_filed=False,
        )
        self.db.remove_review_item(item_id)
        return restored_path

    def unignore_file(self, content_hash: str) -> None:
        """Removes a file from the ignore list so it can be processed again
        if it (or an identical copy) reappears in a watched folder."""
        self.db.remove_ignored_file(content_hash)

    # -- manual reclassification (Files browser) ------------------------------

    def reclassify_file(
        self,
        content_hash: str,
        category_name: str,
        new_category_description: Optional[str] = None,
        new_category_keywords: Optional[list[str]] = None,
    ) -> Path:
        """Moves an already-processed file (auto-filed, confirmed, or
        otherwise indexed) into a different category, on demand from the
        Files browser -- not just at initial review time. Also feeds the
        correction back into centroid drift, same as confirming a review item.
        """
        entry = self.db.get_file_index_entry(content_hash)
        if entry is None:
            raise FileNotIndexed(f"No indexed file with content hash {content_hash}")

        category = self.taxonomy.get(category_name)
        if category is None:
            if new_category_description is None:
                raise UnknownCategory(f"Unknown category: {category_name}")
            self.taxonomy.add_category(
                name=category_name,
                path=sanitize_folder_name(category_name),
                description=new_category_description,
                keywords=new_category_keywords or [],
            )
            category = self.taxonomy.get(category_name)

        previous_path = entry["current_path"]
        dest_dir = Path(self.gui_settings.organized_root) / category.path
        moved_path = move_file(previous_path, dest_dir)

        text_preview = entry.get("text_preview") or ""
        if text_preview:
            self.classifier_service.record_correction(previous_path, category_name, text_preview, content_hash=content_hash)

        self.db.add_activity(
            file_path=str(moved_path),
            filename=entry["filename"],
            category=category_name,
            decision_path="reclassified",
            auto_filed=False,
        )
        self.db.add_undo_entry(original_path=previous_path, dest_path=str(moved_path), category=category_name, content_hash=content_hash)

        # Content hasn't changed, only its category/location -- keep the existing topic.
        self._upsert_file_index_raw(
            content_hash, moved_path, status="confirmed", category=category_name,
            topic_heading=entry.get("topic_heading"), topic_keywords=entry.get("topic_keywords") or [],
            text_preview=entry.get("text_preview"),
        )
        return moved_path

    # -- projects (manual, non-ML grouping) ------------------------------------

    def move_file_to_project(self, content_hash: str, project_name: str) -> Path:
        """Moves an already-processed file into a Projects subfolder --
        manual, cross-cutting grouping orthogonal to the ML-assigned
        category (e.g. "Kitchen Renovation" spanning invoices, contracts,
        and reference docs alike). Does NOT feed centroid drift: a project
        is not a taxonomy category, and treating it as one would corrupt
        classification for the file's real category.
        """
        entry = self.db.get_file_index_entry(content_hash)
        if entry is None:
            raise FileNotIndexed(f"No indexed file with content hash {content_hash}")

        projects_root = Path(self.gui_settings.projects_root)
        dest_dir = projects_root / sanitize_folder_name(project_name)
        previous_path = entry["current_path"]
        moved_path = move_file(previous_path, dest_dir)

        self.db.add_activity(
            file_path=str(moved_path),
            filename=entry["filename"],
            category=entry.get("category"),
            decision_path="moved_to_project",
            auto_filed=False,
        )
        self.db.add_undo_entry(
            original_path=previous_path, dest_path=str(moved_path),
            category=entry.get("category") or "", content_hash=content_hash,
        )

        # Content and category are unchanged, only its physical location and
        # project grouping -- keep the existing topic/preview/category.
        self._upsert_file_index_raw(
            content_hash, moved_path, status=entry["status"], category=entry.get("category"),
            topic_heading=entry.get("topic_heading"), topic_keywords=entry.get("topic_keywords") or [],
            text_preview=entry.get("text_preview"), project=project_name,
        )
        return moved_path

    # -- undo -----------------------------------------------------------------

    def undo(self, entry_id: int) -> Path:
        entry = self.db.get_undo_entry(entry_id)
        if entry is None:
            raise ReviewItemNotFound(f"No undo entry with id {entry_id}")
        if entry["undone"]:
            raise ValueError(f"Undo entry {entry_id} was already undone")

        restored_path = undo_move(entry["dest_path"], entry["original_path"])
        self.db.mark_undo_done(entry_id)
        self.db.add_activity(
            file_path=str(restored_path),
            filename=restored_path.name,
            category=None,
            decision_path="undone",
            auto_filed=False,
        )

        content_hash = entry.get("content_hash")
        # Undo only moves the file back -- content is unchanged, so keep the
        # topic/preview already on record rather than blanking them out.
        existing = self.db.get_file_index_entry(content_hash) if content_hash else None
        self._upsert_file_index_raw(
            content_hash, restored_path, status="undone",
            topic_heading=existing["topic_heading"] if existing else None,
            topic_keywords=existing["topic_keywords"] if existing else [],
            text_preview=existing["text_preview"] if existing else None,
        )
        return restored_path
