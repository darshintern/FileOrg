"""Local HTTP API wrapping Steps 1-3 for the desktop GUI shell.

Binds to 127.0.0.1 on an OS-assigned free port and prints `PORT=<n>` as the
first line of stdout so the Tauri shell can capture it and pass it to the
frontend. The frontend never touches the file system or the pipeline
directly -- everything goes through this API, so all pipeline logic stays
in one place (the existing file_watcher package).
"""

from __future__ import annotations

import multiprocessing

# CRITICAL, must be the first thing that runs, before any other import or
# module-level statement below (including `state = AppState()`).
#
# When frozen (PyInstaller), every multiprocessing worker this process ever
# spawns re-invokes THIS EXACT EXECUTABLE with a `--multiprocessing-fork`
# marker as its command line -- there's no separate module file a worker can
# selectively re-import the way an unfrozen script's workers do, so it's
# always this whole api.py running top to bottom again, unconditionally.
# `freeze_support()` is a no-op unless that marker is present, in which case
# it runs the worker's actual target function and calls sys.exit() --
# but only for code that comes AFTER it. Previously this call lived inside
# `if __name__ == "__main__":` at the bottom of the file, which meant every
# single line above it -- `state = AppState()`, loading the full embedding
# model, starting the pipeline runtime, which itself watches folders and can
# submit its own extraction jobs to its own worker pool -- had *already run*
# in every worker before freeze_support() ever got a chance to intercept it.
# That's what caused unbounded recursive memory growth (reported: 147GB+,
# crashed the machine): every worker fully re-bootstrapped the entire app,
# and each of those nested bootstraps could itself spawn more workers that
# did the same thing again, with nothing to stop it.
multiprocessing.freeze_support()

import dataclasses
import logging
import socket
import sys
import time
from pathlib import Path
from typing import Optional

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from file_watcher.app_db import AppDatabase, GuiSettings, load_gui_settings, save_gui_settings
from file_watcher.config import WatcherConfig, default_state_dir, load_config, save_config
from file_watcher.pipeline_runtime import FileNotIndexed, PipelineRuntime, ReviewItemNotFound, UnknownCategory, sanitize_folder_name
from file_watcher.single_instance import acquire_or_replace
from file_watcher.watcher import FolderWatcher

STARTER_CATEGORIES = [
    {"name": "Invoices", "path": "Invoices", "description": "Bills, receipts, and payment confirmations from vendors", "keywords": ["invoice", "receipt", "amount due", "payment"]},
    {"name": "Contracts", "path": "Contracts", "description": "Signed agreements, NDAs, terms of service documents", "keywords": ["contract", "agreement", "terms and conditions"]},
    {"name": "Receipts", "path": "Receipts", "description": "Purchase receipts and order confirmations", "keywords": ["receipt", "order confirmation", "purchase"]},
    {"name": "Personal", "path": "Personal", "description": "Personal correspondence and documents not tied to work or finances", "keywords": []},
    {"name": "Reference", "path": "Reference", "description": "Instruction manuals, user guides, and technical how-to documentation for a specific product, tool, or piece of software", "keywords": ["manual", "user guide", "instructions", "how to", "setup guide", "quick start", "datasheet"]},
    {"name": "Research", "path": "Research", "description": "Original research notes, literature reviews, interview or field notes, and draft academic papers produced while personally investigating a topic in depth", "keywords": ["literature review", "hypothesis", "methodology", "field notes", "draft paper", "study findings", "survey results"]},
    {"name": "Information", "path": "Information", "description": "General-audience explainer articles or overviews written by someone else, for casual background reading rather than following instructions or reporting original findings", "keywords": ["explainer", "background reading", "FAQ", "did you know", "general overview"]},
]

APP_DATA_DIR = default_state_dir()
CONFIG_PATH = APP_DATA_DIR / "config.yaml"
TAXONOMY_PATH = APP_DATA_DIR / "categories.yaml"
GUI_SETTINGS_PATH = APP_DATA_DIR / "gui_settings.json"
APP_DB_PATH = APP_DATA_DIR / "app.sqlite3"
LOG_PATH = APP_DATA_DIR / "backend.log"

APP_DATA_DIR.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("file_watcher.api")

# Held for the lifetime of the process -- must not be closed or garbage
# collected. If a previous backend instance was left running (e.g. an
# ungracefully-quit sidecar orphaned by the desktop app), this reclaims the
# lock from it first so only one instance is ever watching the folder.
_SINGLE_INSTANCE_LOCK_FD = acquire_or_replace(APP_DATA_DIR / "backend.lock")


class AppState:
    """Everything the endpoints need, held in one place so it's easy to
    reset/retry without restarting the whole process.
    """

    def __init__(self) -> None:
        self.config: WatcherConfig = load_config(CONFIG_PATH)
        self.gui_settings: GuiSettings = load_gui_settings(GUI_SETTINGS_PATH)
        self.db = AppDatabase(APP_DB_PATH)
        self.runtime: Optional[PipelineRuntime] = None
        self.runtime_error: Optional[str] = None

        if self.gui_settings.onboarding_complete:
            self._start_runtime()

    def _start_runtime(self) -> None:
        try:
            if not self.config.taxonomy_file:
                self.config.taxonomy_file = str(TAXONOMY_PATH)
            runtime = PipelineRuntime(self.config, self.gui_settings, self.db)
            runtime.start()
            self.runtime = runtime
            self.runtime_error = None
        except Exception as exc:  # noqa: BLE001 -- surface to the UI instead of dying at import time
            logger.exception("Pipeline failed to start")
            self.runtime = None
            self.runtime_error = str(exc)

    def retry_start(self) -> None:
        if self.runtime is not None:
            return
        self._start_runtime()

    def persist_config(self) -> None:
        save_config(self.config, CONFIG_PATH)

    def persist_gui_settings(self) -> None:
        save_gui_settings(self.gui_settings, GUI_SETTINGS_PATH)


state = AppState()

app = FastAPI(title="File Organizer Backend")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # local-only API bound to 127.0.0.1; no real cross-origin risk
    allow_methods=["*"],
    allow_headers=["*"],
)


# -- error handling: turn known exceptions into clean 4xx responses instead of 500s ----

@app.exception_handler(ReviewItemNotFound)
async def _review_not_found_handler(request, exc):  # noqa: ANN001
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(UnknownCategory)
async def _unknown_category_handler(request, exc):  # noqa: ANN001
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(FileNotFoundError)
async def _file_not_found_handler(request, exc):  # noqa: ANN001
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(FileNotIndexed)
async def _file_not_indexed_handler(request, exc):  # noqa: ANN001
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=404, content={"detail": str(exc)})


def _require_runtime() -> PipelineRuntime:
    if state.runtime is None:
        raise HTTPException(status_code=503, detail=state.runtime_error or "Pipeline is not running")
    return state.runtime


def _is_subpath(candidate: str, parent: str) -> bool:
    """True if `candidate` is `parent` itself or nested inside it."""
    try:
        Path(candidate).expanduser().resolve().relative_to(Path(parent).expanduser().resolve())
        return True
    except ValueError:
        return False


# -- models ---------------------------------------------------------------

class OnboardingRequest(BaseModel):
    watch_folder: str
    recursive: bool = True
    organized_root: Optional[str] = None
    pending_staging_folder: Optional[str] = None
    categories: list[dict] = []


class ConfirmRequest(BaseModel):
    category: str
    new_category_description: Optional[str] = None
    new_category_keywords: Optional[list[str]] = None


class BulkConfirmRequest(BaseModel):
    item_ids: list[int]
    category: str


class SnoozeRequest(BaseModel):
    minutes: int


class ReclassifyRequest(BaseModel):
    category: str
    new_category_description: Optional[str] = None
    new_category_keywords: Optional[list[str]] = None


class CreateProjectRequest(BaseModel):
    name: str


class MoveToProjectRequest(BaseModel):
    project: str


class CategoryRequest(BaseModel):
    name: str
    path: str
    description: str = ""
    keywords: list[str] = []


class CategoryUpdateRequest(BaseModel):
    path: Optional[str] = None
    description: Optional[str] = None
    keywords: Optional[list[str]] = None


class SettingsUpdateRequest(BaseModel):
    auto_file_threshold: Optional[float] = None
    close_call_margin: Optional[float] = None
    uncategorized_floor: Optional[float] = None
    ocr_enabled: Optional[bool] = None
    organized_root: Optional[str] = None
    pending_staging_folder: Optional[str] = None
    notify_auto_filed: Optional[bool] = None
    notify_review_needed: Optional[bool] = None


class WatchedFolderRequest(BaseModel):
    path: str
    recursive: bool = True


# -- health / status --------------------------------------------------------

@app.get("/health")
def health():
    return {"ok": True}


@app.get("/status")
def get_status():
    now = time.time()
    today_start = now - (now % 86400)
    week_start = now - 7 * 86400

    watched_folders = [
        {"path": p, "recursive": state.config.recursive_overrides.get(p, state.config.recursive), "available": Path(p).is_dir()}
        for p in state.config.watch_paths
    ]

    return {
        "onboarding_complete": state.gui_settings.onboarding_complete,
        "pipeline_running": state.runtime is not None,
        "pipeline_error": state.runtime_error,
        "paused": state.runtime.paused if state.runtime else state.gui_settings.paused,
        "watched_folders": watched_folders,
        "unavailable_folders": state.runtime.unavailable_folders() if state.runtime else [],
        "unavailable_folders_detail": state.runtime.unavailable_folders_detail() if state.runtime else [],
        "review_queue_count": state.db.count_review_queue(),
        "processed_today": state.db.count_activity_since(today_start),
        "processed_this_week": state.db.count_activity_since(week_start),
    }


@app.post("/retry-start")
def retry_start():
    state.retry_start()
    return get_status()


@app.get("/logs")
def get_logs(lines: int = 200):
    if not LOG_PATH.exists():
        return {"lines": []}
    content = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": content[-lines:]}


# -- onboarding -------------------------------------------------------------

@app.get("/onboarding-status")
def onboarding_status():
    return {"complete": state.gui_settings.onboarding_complete}


@app.get("/onboarding/starter-categories")
def starter_categories():
    return STARTER_CATEGORIES


@app.post("/onboarding/complete")
def complete_onboarding(req: OnboardingRequest):
    watch_folder = str(Path(req.watch_folder).expanduser())
    if not Path(watch_folder).is_dir():
        raise HTTPException(status_code=400, detail=f"Not a valid folder: {watch_folder}")

    # Default to SIBLINGS of the watched folder, never nested inside it: if they
    # were inside a recursively-watched folder, moving a file into them would
    # immediately re-trigger the watcher on that same file (a reprocessing loop).
    organized_root = req.organized_root or str(Path(watch_folder).parent / "Organized")
    staging_folder = req.pending_staging_folder or str(Path(watch_folder).parent / "_PendingReview")
    for label, candidate in (("organized_root", organized_root), ("pending_staging_folder", staging_folder)):
        if _is_subpath(candidate, watch_folder):
            raise HTTPException(status_code=400, detail=f"{label} can't be inside the watched folder (would cause a reprocessing loop): {candidate}")
    Path(organized_root).mkdir(parents=True, exist_ok=True)
    Path(staging_folder).mkdir(parents=True, exist_ok=True)

    TAXONOMY_PATH.parent.mkdir(parents=True, exist_ok=True)
    TAXONOMY_PATH.write_text(yaml.safe_dump({"categories": req.categories}, sort_keys=False), encoding="utf-8")

    state.config.watch_paths = [watch_folder]
    state.config.recursive = req.recursive
    state.config.taxonomy_file = str(TAXONOMY_PATH)
    state.persist_config()

    state.gui_settings.onboarding_complete = True
    state.gui_settings.organized_root = organized_root
    state.gui_settings.pending_staging_folder = staging_folder
    state.persist_gui_settings()

    state.retry_start()
    return get_status()


@app.post("/onboarding/reset")
def reset_onboarding():
    state.gui_settings.onboarding_complete = False
    state.persist_gui_settings()
    return {"complete": False}


# -- activity / dashboard -----------------------------------------------------

@app.get("/activity")
def get_activity(limit: int = 50):
    return state.db.recent_activity(limit)


@app.get("/stats")
def get_stats(trend_days: int = 14):
    return state.db.stats(trend_days)


# -- file browser -------------------------------------------------------------

@app.get("/files")
def list_files(limit: int = 1000):
    """Every file the pipeline has ever touched, wherever it currently
    lives (organized folders, pending review, or restored via undo), with
    its topic (heading + keywords, no LLM -- see topic_extractor.py),
    category, and a text preview for the Files browser view.
    """
    return state.db.list_file_index(limit)


@app.post("/files/{content_hash}/reclassify")
def reclassify_file(content_hash: str, req: ReclassifyRequest):
    """Moves an already-processed file into a different category on demand
    from the Files browser -- not just at initial review time. Also records
    a correction for centroid drift, same as confirming a review item.
    """
    runtime = _require_runtime()
    moved_path = runtime.reclassify_file(content_hash, req.category, req.new_category_description, req.new_category_keywords)
    return {"moved_path": str(moved_path)}


# -- projects (manual subfolders, orthogonal to the ML category taxonomy) -----

def _resolved_projects_root() -> Path:
    """Defaults to a sibling of organized_root the first time it's needed
    (same anti-reprocessing-loop convention as organized_root/pending_staging_folder
    at onboarding), then persists that choice so it's stable across restarts.
    """
    if not state.gui_settings.projects_root:
        base = Path(state.gui_settings.organized_root).parent if state.gui_settings.organized_root else Path.home() / "Documents"
        default_path = str(base / "Projects")
        for watch_path in state.config.watch_paths:
            if _is_subpath(default_path, watch_path):
                raise HTTPException(status_code=400, detail=f"Default projects folder {default_path} is inside a watched folder; set one explicitly in Settings")
        state.gui_settings.projects_root = default_path
        state.persist_gui_settings()
    root = Path(state.gui_settings.projects_root)
    root.mkdir(parents=True, exist_ok=True)
    return root


@app.get("/projects")
def list_projects():
    root = _resolved_projects_root()
    projects = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        file_count = sum(1 for f in entry.iterdir() if f.is_file())
        projects.append({"name": entry.name, "path": str(entry), "file_count": file_count})
    return projects


@app.post("/projects")
def create_project(req: CreateProjectRequest):
    root = _resolved_projects_root()
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Project name is required")
    safe_name = sanitize_folder_name(name)
    dest = root / safe_name
    if dest.exists():
        raise HTTPException(status_code=400, detail=f"A project folder named '{safe_name}' already exists")
    dest.mkdir(parents=True)
    return {"name": safe_name, "path": str(dest), "file_count": 0}


@app.post("/files/{content_hash}/move-to-project")
def move_file_to_project(content_hash: str, req: MoveToProjectRequest):
    """Moves an already-processed file into a Projects subfolder -- manual,
    cross-cutting grouping (e.g. a specific renovation, case, or trip) that
    sits alongside the ML-assigned category rather than replacing it.
    """
    runtime = _require_runtime()
    _resolved_projects_root()  # ensure it exists / is defaulted before the move
    moved_path = runtime.move_file_to_project(content_hash, req.project)
    return {"moved_path": str(moved_path)}


# -- review queue -------------------------------------------------------------

@app.get("/review-queue")
def get_review_queue():
    return state.db.list_review_queue()


@app.post("/review-queue/{item_id}/confirm")
def confirm_review(item_id: int, req: ConfirmRequest):
    runtime = _require_runtime()
    moved_path = runtime.confirm_review_item(item_id, req.category, req.new_category_description, req.new_category_keywords)
    # Looked up rather than threaded through confirm_review_item's return
    # value, so that method's existing signature/tests stay untouched.
    undo_entry = state.db.get_undo_entry_by_dest_path(str(moved_path))
    return {"moved_path": str(moved_path), "undo_id": undo_entry["id"] if undo_entry else None}


@app.post("/review-queue/bulk-confirm")
def bulk_confirm_review(req: BulkConfirmRequest):
    runtime = _require_runtime()
    return runtime.bulk_confirm(req.item_ids, req.category)


@app.get("/review-queue/snoozed")
def get_snoozed_review_items():
    return state.db.list_snoozed_items()


@app.post("/review-queue/{item_id}/snooze")
def snooze_review_item(item_id: int, req: SnoozeRequest):
    runtime = _require_runtime()
    if req.minutes <= 0:
        raise HTTPException(status_code=400, detail="minutes must be > 0")
    runtime.snooze_review_item(item_id, time.time() + req.minutes * 60)
    return {"status": "ok"}


@app.post("/review-queue/{item_id}/unsnooze")
def unsnooze_review_item(item_id: int):
    runtime = _require_runtime()
    runtime.unsnooze_review_item(item_id)
    return {"status": "ok"}


@app.post("/review-queue/{item_id}/ignore")
def ignore_review_item(item_id: int):
    runtime = _require_runtime()
    restored_path = runtime.ignore_review_item(item_id)
    return {"restored_path": str(restored_path)}


@app.get("/review-queue/{item_id}/preview")
def preview_review_item(item_id: int):
    """Preview content for the review-queue side panel: PDFs are rendered
    by the frontend embedding `/review-queue/{item_id}/file` directly
    (native browser PDF viewer); everything else gets the extracted-text
    snippet already stored at processing time (no re-reading from disk).
    """
    item = state.db.get_review_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"No review item with id {item_id}")
    if (item.get("extension") or "").lower() == ".pdf":
        return {"kind": "pdf", "text": None}
    return {"kind": "text", "text": item.get("text_snippet") or ""}


@app.get("/review-queue/{item_id}/file")
def get_review_item_file(item_id: int):
    item = state.db.get_review_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"No review item with id {item_id}")
    path = Path(item["staged_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Staged file no longer exists")
    media_type = "application/pdf" if path.suffix.lower() == ".pdf" else "application/octet-stream"
    # "inline" (not the default "attachment") so the browser renders the PDF
    # in the preview pane's <iframe> instead of trying to download it.
    return FileResponse(path, media_type=media_type, filename=item["filename"], content_disposition_type="inline")


# -- ignore list ----------------------------------------------------------

@app.get("/ignored-files")
def list_ignored_files():
    return state.db.list_ignored_files()


@app.delete("/ignored-files/{content_hash}")
def unignore_file(content_hash: str):
    state.db.remove_ignored_file(content_hash)
    return {"status": "ok"}


# -- categories ---------------------------------------------------------------

@app.get("/categories")
def list_categories():
    runtime = _require_runtime()
    return [dataclasses.asdict(c) for c in runtime.taxonomy.categories()]


@app.post("/categories")
def create_category(req: CategoryRequest):
    runtime = _require_runtime()
    try:
        runtime.taxonomy.add_category(req.name, req.path, req.description, req.keywords)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "ok"}


@app.put("/categories/{name}")
def update_category(name: str, req: CategoryUpdateRequest):
    runtime = _require_runtime()
    changes = {k: v for k, v in req.model_dump().items() if v is not None}
    try:
        runtime.taxonomy.update_category(name, **changes)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"status": "ok", "note": "Editing the description changes this category's embedding and may affect future classification."}


@app.delete("/categories/{name}")
def delete_category(name: str):
    runtime = _require_runtime()
    try:
        runtime.taxonomy.remove_category(name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"status": "ok"}


# -- watched folders ----------------------------------------------------------

@app.get("/watched-folders")
def list_watched_folders():
    return [
        {"path": p, "recursive": state.config.recursive_overrides.get(p, state.config.recursive), "available": Path(p).is_dir()}
        for p in state.config.watch_paths
    ]


@app.post("/watched-folders")
def add_watched_folder(req: WatchedFolderRequest):
    path = str(Path(req.path).expanduser())
    if not Path(path).is_dir():
        raise HTTPException(status_code=400, detail=f"Not a valid folder: {path}")
    for label, folder in (("organized_root", state.gui_settings.organized_root), ("pending_staging_folder", state.gui_settings.pending_staging_folder)):
        if folder and _is_subpath(folder, path):
            raise HTTPException(status_code=400, detail=f"Can't watch {path}: it contains the app's {label} ({folder}), which would cause a reprocessing loop")
    if path not in state.config.watch_paths:
        state.config.watch_paths.append(path)
    state.config.recursive_overrides[path] = req.recursive
    state.persist_config()
    _restart_watcher_if_running()
    return list_watched_folders()


@app.put("/watched-folders")
def update_watched_folder(req: WatchedFolderRequest):
    path = str(Path(req.path).expanduser())
    if path not in state.config.watch_paths:
        raise HTTPException(status_code=404, detail=f"Not a watched folder: {path}")
    state.config.recursive_overrides[path] = req.recursive
    state.persist_config()
    _restart_watcher_if_running()
    return list_watched_folders()


@app.delete("/watched-folders")
def remove_watched_folder(path: str):
    normalized = str(Path(path).expanduser())
    if normalized not in state.config.watch_paths:
        raise HTTPException(status_code=404, detail=f"Not a watched folder: {normalized}")
    state.config.watch_paths.remove(normalized)
    state.config.recursive_overrides.pop(normalized, None)
    state.persist_config()
    _restart_watcher_if_running()
    return list_watched_folders()


def _restart_watcher_if_running() -> None:
    if state.runtime is None:
        return
    state.runtime.watcher.stop()
    state.runtime.watcher = FolderWatcher(state.config)
    state.runtime.watcher.on_event(state.runtime._on_watch_event)
    state.runtime.watcher.start()


# -- settings -------------------------------------------------------------

@app.get("/settings")
def get_settings():
    return {
        "auto_file_threshold": state.config.auto_file_threshold,
        "close_call_margin": state.config.close_call_margin,
        "uncategorized_floor": state.config.uncategorized_floor,
        "ocr_enabled": state.config.ocr_enabled,
        "organized_root": state.gui_settings.organized_root,
        "pending_staging_folder": state.gui_settings.pending_staging_folder,
        "notify_auto_filed": state.gui_settings.notify_auto_filed,
        "notify_review_needed": state.gui_settings.notify_review_needed,
    }


@app.put("/settings")
def update_settings(req: SettingsUpdateRequest):
    changes = req.model_dump(exclude_none=True)

    for label in ("organized_root", "pending_staging_folder"):
        if label in changes:
            for watch_path in state.config.watch_paths:
                if _is_subpath(changes[label], watch_path):
                    raise HTTPException(status_code=400, detail=f"{label} can't be inside a watched folder (would cause a reprocessing loop): {changes[label]}")

    for key in ("auto_file_threshold", "close_call_margin", "uncategorized_floor", "ocr_enabled"):
        if key in changes:
            setattr(state.config, key, changes[key])
    for key in ("organized_root", "pending_staging_folder", "notify_auto_filed", "notify_review_needed"):
        if key in changes:
            setattr(state.gui_settings, key, changes[key])

    try:
        # Re-validates thresholds via WatcherConfig.__post_init__'s invariants.
        state.config.__post_init__()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    state.persist_config()
    state.persist_gui_settings()
    return get_settings()


# -- undo log ---------------------------------------------------------------

@app.get("/undo-log")
def get_undo_log(limit: int = 20):
    return state.db.list_undo_log(limit)


@app.post("/undo-log/{entry_id}/undo")
def undo_entry(entry_id: int):
    runtime = _require_runtime()
    try:
        restored_path = runtime.undo(entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"restored_path": str(restored_path)}


# -- pause / resume -----------------------------------------------------------

@app.post("/pause")
def pause_pipeline():
    runtime = _require_runtime()
    runtime.pause()
    state.gui_settings.paused = True
    state.persist_gui_settings()
    return {"paused": True}


@app.post("/resume")
def resume_pipeline():
    runtime = _require_runtime()
    runtime.resume()
    state.gui_settings.paused = False
    state.persist_gui_settings()
    return {"paused": False}


def _bind_free_port() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stderr), logging.FileHandler(LOG_PATH)],
    )

    sock = _bind_free_port()
    port = sock.getsockname()[1]
    print(f"PORT={port}", flush=True)

    config = uvicorn.Config(app, log_level="info")
    server = uvicorn.Server(config)
    server.run(sockets=[sock])


if __name__ == "__main__":
    # The actual freeze_support() call now lives at the very top of this
    # file, before any module-level code -- see the comment there for why.
    # A worker process never reaches this far: multiprocessing.freeze_support()
    # already called sys.exit() for it long before this point.
    main()
