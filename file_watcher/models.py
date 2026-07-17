"""Data models shared across the pipeline: fs-watch events (Step 1),
text-extraction results (Step 2), and classification decisions (Step 3).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import Enum


class EventType(str, Enum):
    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"


@dataclass(frozen=True)
class FileEvent:
    """A single, settled file-system event ready for downstream processing.

    `file_id` is a stable identifier (inode/file-index based) used to track a
    path across renames. `content_hash` is None for delete events, since the
    content is no longer readable at that point.
    """

    path: str
    event_type: EventType
    extension: str
    size_bytes: int
    created_at: float
    modified_at: float
    file_id: str
    content_hash: str | None = None
    detected_at: float = 0.0

    def __post_init__(self) -> None:
        if not self.detected_at:
            object.__setattr__(self, "detected_at", time.time())

    def to_dict(self) -> dict:
        data = asdict(self)
        data["event_type"] = self.event_type.value
        return data


class ExtractionStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL = "partial"  # some text recovered from a corrupt/truncated file
    PROTECTED = "protected"  # password-protected, deliberately not opened
    UNAVAILABLE = "unavailable"  # a required external tool (LibreOffice/tesseract) is missing
    FAILED = "failed"  # extraction attempted and failed outright


class ExtractionMethod(str, Enum):
    NONE = "none"
    PLAIN_TEXT = "plain_text"
    RTF = "rtf"
    DOCX_NATIVE = "docx_native"
    ODT_NATIVE = "odt_native"
    DOC_LIBREOFFICE = "doc_libreoffice_fallback"
    DOC_ANTIWORD = "doc_antiword_fallback"
    PDF_TEXT_LAYER = "pdf_text_layer"
    PDF_OCR = "pdf_ocr"


@dataclass
class ExtractionOutcome:
    """What a single per-format extractor function returns.

    Deliberately excludes path/hash/timing -- those are added uniformly by
    the ExtractionService orchestrator so extractor modules stay decoupled
    from FileEvent and from each other.
    """

    text: str = ""
    status: ExtractionStatus = ExtractionStatus.SUCCESS
    extraction_method: ExtractionMethod = ExtractionMethod.NONE
    quality: str = "clean"  # "clean" | "ocr" | "ocr_low_confidence" | "unknown"
    ocr_confidence: float | None = None
    page_count: int | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class ExtractionResult:
    """Final Step 2 output: plain text + metadata, ready for the classifier."""

    source_path: str
    status: ExtractionStatus
    extraction_method: ExtractionMethod
    text: str = ""
    quality: str = "clean"
    ocr_confidence: float | None = None
    page_count: int | None = None
    word_count: int = 0
    content_hash: str | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    processing_time_seconds: float = 0.0

    def to_dict(self) -> dict:
        data = asdict(self)
        data["status"] = self.status.value
        data["extraction_method"] = self.extraction_method.value
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ExtractionResult":
        return cls(**{**data, "status": ExtractionStatus(data["status"]), "extraction_method": ExtractionMethod(data["extraction_method"])})


class DecisionPath(str, Enum):
    AUTO_FILED = "auto_filed"
    REVIEW_LOW_CONFIDENCE = "review_low_confidence"
    REVIEW_CLOSE_CALL = "review_close_call"
    REVIEW_UNCATEGORIZED = "review_uncategorized"
    REVIEW_INSUFFICIENT_TEXT = "review_insufficient_text"  # extracted text too short/empty to embed meaningfully


@dataclass
class ClassificationResult:
    """Final Step 3 output: a category decision (or a reason it was routed
    to manual review instead), ready for the file-mover.
    """

    source_path: str
    category: str | None  # set only when decision_path == AUTO_FILED
    decision_path: DecisionPath
    top_category: str | None = None
    top_score: float | None = None
    runner_up_category: str | None = None
    runner_up_score: float | None = None
    timestamp: float = 0.0
    processing_time_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.timestamp:
            self.timestamp = time.time()

    def to_dict(self) -> dict:
        data = asdict(self)
        data["decision_path"] = self.decision_path.value
        return data


class MoveStatus(str, Enum):
    MOVED = "moved"
    DUPLICATE_SKIPPED = "duplicate_skipped"
    COLLISION_RENAMED = "collision_renamed"
    FAILED_LOCKED = "failed_locked"
    FAILED_DISK_FULL = "failed_disk_full"
    FAILED_PERMISSION = "failed_permission"
    FAILED_OTHER = "failed_other"


@dataclass
class MoveResult:
    """Step 4 output: the outcome of a single attempt to physically move a
    classified file into place."""

    source_path: str
    status: MoveStatus
    move_id: int | None = None  # None when nothing was actually moved (duplicate/failed)
    dest_path: str | None = None
    final_filename: str | None = None  # relevant when status == collision_renamed
    category: str | None = None
    error: str | None = None
    timestamp: float = 0.0

    def __post_init__(self) -> None:
        if not self.timestamp:
            self.timestamp = time.time()

    def to_dict(self) -> dict:
        data = asdict(self)
        data["status"] = self.status.value
        return data


class UndoStatus(str, Enum):
    RESTORED = "restored"
    ALREADY_UNDONE = "already_undone"
    NOT_FOUND = "not_found"
    FAILED_SOURCE_MISSING = "failed_source_missing"  # the moved file itself is gone
    FAILED_ORIGINAL_PARENT_MISSING = "failed_original_parent_missing"
    FAILED_LOCKED = "failed_locked"
    FAILED_DISK_FULL = "failed_disk_full"
    FAILED_PERMISSION = "failed_permission"
    FAILED_OTHER = "failed_other"


@dataclass
class UndoResult:
    move_id: int
    status: UndoStatus
    restored_path: str | None = None
    error: str | None = None
    timestamp: float = 0.0

    def __post_init__(self) -> None:
        if not self.timestamp:
            self.timestamp = time.time()

    def to_dict(self) -> dict:
        data = asdict(self)
        data["status"] = self.status.value
        return data
