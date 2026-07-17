"""Config loading/validation with sane defaults.

Accepts YAML (.yml/.yaml, requires PyYAML) or JSON (.json). Missing file ->
defaults. Missing keys in a present file -> defaults for those keys only.
"""

from __future__ import annotations

import json
import os
import platform
import sys
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ALLOWED_EXTENSIONS = [".txt", ".md", ".rtf", ".doc", ".docx", ".odt", ".pdf"]

DEFAULT_IGNORED_PATTERNS = [
    "*.tmp",
    "*.crdownload",
    "*.part",
    "~$*.doc*",
    ".DS_Store",
    "Thumbs.db",
]


def default_state_dir() -> Path:
    """Per-OS app-data directory, e.g. ~/Library/Application Support on macOS."""
    system = platform.system()
    if system == "Windows":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif system == "Darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "FileOrganizer"


@dataclass
class WatcherConfig:
    watch_paths: list[str] = field(default_factory=list)
    recursive: bool = True
    recursive_overrides: dict[str, bool] = field(default_factory=dict)  # per-path override of `recursive`, keyed by watch_paths entry
    debounce_seconds: float = 2.0
    allowed_extensions: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_EXTENSIONS))
    ignored_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_PATTERNS))
    max_file_size_mb: float = 200.0
    state_file: str | None = None
    log_level: str = "INFO"

    # -- Step 2: text extraction --------------------------------------
    ocr_confidence_threshold: float = 60.0  # tesseract's 0-100 avg-word-confidence scale
    max_ocr_pages: int = 50
    subprocess_timeout_seconds: float = 60.0
    pdf_min_chars_per_page: float = 50.0  # below this average, treat the PDF as scanned/image-based
    # Capped at 8 regardless of core count: extraction is I/O/subprocess-bound
    # (OCR, LibreOffice conversion), not CPU-parallel-friendly past a point,
    # and every worker is a full process -- capping bounds the worst case
    # if the pool ever needs to be recreated repeatedly (see extractor.py).
    extraction_workers: int = field(default_factory=lambda: min(os.cpu_count() or 4, 8))
    extraction_cache_file: str | None = None
    extraction_cache_max_entries: int = 500  # each entry holds a file's full extracted text -- kept bounded (LRU)
    ocr_enabled: bool = True  # if False, scanned/image-only PDFs are reported unavailable rather than OCR'd (OCR is the slow path)

    # -- Step 3: classification -----------------------------------------
    taxonomy_file: str | None = None  # human-edited category taxonomy YAML
    taxonomy_reload_interval_seconds: float = 2.0
    embedding_model_name: str = "all-MiniLM-L6-v2"
    classification_text_chars: int = 1200  # how much of the extracted text to embed
    min_classification_text_length: int = 20  # below this many chars, skip straight to review
    auto_file_threshold: float = 0.75
    close_call_margin: float = 0.05
    uncategorized_floor: float = 0.35
    centroid_drift_weight: float = 0.10  # weight given to a newly confirmed document in the centroid blend
    corrections_db_file: str | None = None
    max_corrections_per_category: int = 200  # older corrections' influence on the centroid is mathematically negligible past this

    # -- Step 4: file moving --------------------------------------------
    organized_root: str | None = None  # base folder category subfolders are created under
    review_staging_folder_name: str = "_Needs Review"  # sits under organized_root, keeps the watched folder clean
    duplicate_file_behavior: str = "skip"  # "skip" (leave source in place) | "delete_source"
    lock_retry_attempts: int = 5
    lock_retry_delay_seconds: float = 0.5
    force_copy_verify: bool = False  # force copy+verify+delete even for same-volume moves (some network drives lie about atomicity)

    def __post_init__(self) -> None:
        if not isinstance(self.watch_paths, list):
            raise ValueError("watch_paths must be a list of directory paths")
        self.watch_paths = [str(Path(p).expanduser()) for p in self.watch_paths]
        if not isinstance(self.recursive_overrides, dict):
            raise ValueError("recursive_overrides must be a mapping of path -> bool")
        # Re-key overrides through the same expanduser normalization as watch_paths.
        self.recursive_overrides = {
            str(Path(p).expanduser()): bool(v)
            for p, v in self.recursive_overrides.items()
        }
        if self.debounce_seconds < 0:
            raise ValueError("debounce_seconds must be >= 0")
        if self.max_file_size_mb <= 0:
            raise ValueError("max_file_size_mb must be > 0")
        if not isinstance(self.allowed_extensions, list) or not self.allowed_extensions:
            raise ValueError("allowed_extensions must be a non-empty list")
        self.allowed_extensions = [e if e.startswith(".") else f".{e}" for e in self.allowed_extensions]
        valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if self.log_level.upper() not in valid_levels:
            raise ValueError(f"log_level must be one of {valid_levels}")
        self.log_level = self.log_level.upper()

        if not 0 <= self.ocr_confidence_threshold <= 100:
            raise ValueError("ocr_confidence_threshold must be between 0 and 100")
        if self.max_ocr_pages <= 0:
            raise ValueError("max_ocr_pages must be > 0")
        if self.subprocess_timeout_seconds <= 0:
            raise ValueError("subprocess_timeout_seconds must be > 0")
        if self.pdf_min_chars_per_page < 0:
            raise ValueError("pdf_min_chars_per_page must be >= 0")
        if self.extraction_workers <= 0:
            raise ValueError("extraction_workers must be > 0")
        if self.extraction_cache_max_entries <= 0:
            raise ValueError("extraction_cache_max_entries must be > 0")

        if self.taxonomy_reload_interval_seconds <= 0:
            raise ValueError("taxonomy_reload_interval_seconds must be > 0")
        if self.classification_text_chars <= 0:
            raise ValueError("classification_text_chars must be > 0")
        if self.min_classification_text_length < 0:
            raise ValueError("min_classification_text_length must be >= 0")
        if not 0 <= self.uncategorized_floor <= self.auto_file_threshold <= 1:
            raise ValueError("must hold: 0 <= uncategorized_floor <= auto_file_threshold <= 1")
        if self.close_call_margin < 0:
            raise ValueError("close_call_margin must be >= 0")
        if not 0 < self.centroid_drift_weight <= 1:
            raise ValueError("centroid_drift_weight must be in (0, 1]")
        if self.max_corrections_per_category <= 0:
            raise ValueError("max_corrections_per_category must be > 0")

        if self.duplicate_file_behavior not in ("skip", "delete_source"):
            raise ValueError("duplicate_file_behavior must be 'skip' or 'delete_source'")
        if self.lock_retry_attempts < 0:
            raise ValueError("lock_retry_attempts must be >= 0")
        if self.lock_retry_delay_seconds < 0:
            raise ValueError("lock_retry_delay_seconds must be >= 0")
        if not self.review_staging_folder_name.strip():
            raise ValueError("review_staging_folder_name must not be empty")

    def resolved_state_file(self) -> Path:
        if self.state_file:
            return Path(self.state_file).expanduser()
        return default_state_dir() / "watcher_state.json"

    def resolved_extraction_cache_file(self) -> Path:
        if self.extraction_cache_file:
            return Path(self.extraction_cache_file).expanduser()
        return default_state_dir() / "extraction_cache.json"

    def resolved_taxonomy_file(self) -> Path:
        if self.taxonomy_file:
            return Path(self.taxonomy_file).expanduser()
        return Path("categories.yaml")

    def resolved_corrections_db_file(self) -> Path:
        if self.corrections_db_file:
            return Path(self.corrections_db_file).expanduser()
        return default_state_dir() / "corrections.sqlite3"

    def resolved_organized_root(self) -> Path:
        if self.organized_root:
            return Path(self.organized_root).expanduser()
        if self.watch_paths:
            return Path(self.watch_paths[0]).parent / "Organized"
        return default_state_dir() / "Organized"

    def resolved_review_staging_folder(self) -> Path:
        return self.resolved_organized_root() / self.review_staging_folder_name


def load_config(path: str | os.PathLike | None) -> WatcherConfig:
    """Load config from a YAML/JSON file, or return defaults if not given/missing."""
    if path is None:
        return WatcherConfig()

    config_path = Path(path).expanduser()
    if not config_path.exists():
        return WatcherConfig()

    suffix = config_path.suffix.lower()
    raw = config_path.read_text(encoding="utf-8")

    if suffix in (".yml", ".yaml"):
        try:
            import yaml
        except ImportError as exc:
            raise RuntimeError(
                "PyYAML is required to load a .yaml/.yml config file. "
                "Install it with `pip install pyyaml`, or use a .json config instead."
            ) from exc
        data = yaml.safe_load(raw) or {}
    elif suffix == ".json":
        data = json.loads(raw) if raw.strip() else {}
    else:
        raise ValueError(f"Unsupported config file extension: {suffix} (use .yaml or .json)")

    if not isinstance(data, dict):
        raise ValueError(f"Config file {config_path} must contain a top-level mapping")

    known_fields = {f for f in WatcherConfig.__dataclass_fields__}
    unknown = set(data) - known_fields
    if unknown:
        print(f"Warning: ignoring unknown config keys: {sorted(unknown)}", file=sys.stderr)
    filtered = {k: v for k, v in data.items() if k in known_fields}
    return WatcherConfig(**filtered)


def save_config(config: WatcherConfig, path: str | os.PathLike) -> None:
    """Persists a WatcherConfig back to a YAML file (used by the GUI's
    settings API so changes survive a restart)."""
    import dataclasses

    import yaml

    config_path = Path(path).expanduser()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    data = dataclasses.asdict(config)
    tmp_path = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    tmp_path.replace(config_path)
