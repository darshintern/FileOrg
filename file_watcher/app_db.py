"""GUI-level persistence: the activity feed, the review queue, and the
undo log (all SQLite), plus app-level settings (JSON) -- onboarding state,
where sorted/staged files go, notification toggles, pause flag. Distinct
from the pipeline's own state (Steps 1-3) since these are concerns of the
app shell, not the pipeline itself.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

logger = logging.getLogger("file_watcher.app_db")


class AppDatabase:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    file_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    category TEXT,
                    decision_path TEXT NOT NULL,
                    auto_filed INTEGER NOT NULL,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS review_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    staged_path TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    extension TEXT,
                    text_snippet TEXT,
                    candidates_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    error TEXT,
                    content_hash TEXT
                );

                CREATE TABLE IF NOT EXISTS undo_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    original_path TEXT NOT NULL,
                    dest_path TEXT NOT NULL,
                    category TEXT NOT NULL,
                    undone INTEGER NOT NULL DEFAULT 0,
                    content_hash TEXT
                );

                CREATE TABLE IF NOT EXISTS file_index (
                    content_hash TEXT PRIMARY KEY,
                    current_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    extension TEXT,
                    size_bytes INTEGER,
                    category TEXT,
                    status TEXT NOT NULL,
                    topic_heading TEXT,
                    topic_keywords_json TEXT NOT NULL DEFAULT '[]',
                    text_preview TEXT,
                    error TEXT,
                    first_seen_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ignored_files (
                    content_hash TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    reason TEXT,
                    timestamp REAL NOT NULL
                );
                """
            )
            self._conn.commit()
        self._migrate()

    def _migrate(self) -> None:
        """Hand-rolled, idempotent ALTER TABLEs for columns added after a
        table already existed in shipped installs -- `CREATE TABLE IF NOT
        EXISTS` above only helps on a brand new database file.
        """
        with self._lock:
            existing_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(review_queue)")}
            if "snoozed_until" not in existing_columns:
                self._conn.execute("ALTER TABLE review_queue ADD COLUMN snoozed_until REAL")

            file_index_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(file_index)")}
            if "project" not in file_index_columns:
                self._conn.execute("ALTER TABLE file_index ADD COLUMN project TEXT")

            self._conn.commit()

    # -- activity ---------------------------------------------------------

    def add_activity(
        self,
        file_path: str,
        filename: str,
        decision_path: str,
        auto_filed: bool,
        category: str | None = None,
        error: str | None = None,
        timestamp: float | None = None,
    ) -> int:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO activity (timestamp, file_path, filename, category, decision_path, auto_filed, error) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ts, file_path, filename, category, decision_path, int(auto_filed), error),
            )
            self._conn.commit()
            return cur.lastrowid

    def recent_activity(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM activity ORDER BY timestamp DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def count_activity_since(self, since_timestamp: float) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM activity WHERE timestamp >= ?", (since_timestamp,)).fetchone()
        return row["n"] if row else 0

    def stats(self, trend_days: int = 14) -> dict:
        """Dashboard aggregates: category breakdown reflects where files
        currently live (from `file_index`, one row per known file), while
        the daily trend and auto-file rate come from `activity` (one row
        per processing event, so a file corrected/moved multiple times
        counts each time it was actually processed).
        """
        with self._lock:
            category_rows = self._conn.execute(
                "SELECT category, COUNT(*) AS n FROM file_index WHERE category IS NOT NULL GROUP BY category ORDER BY n DESC"
            ).fetchall()
            total_organized = self._conn.execute("SELECT COUNT(*) AS n FROM file_index WHERE category IS NOT NULL").fetchone()["n"]

            since = time.time() - trend_days * 86400
            trend_rows = self._conn.execute(
                "SELECT date(timestamp, 'unixepoch', 'localtime') AS day, COUNT(*) AS n "
                "FROM activity WHERE timestamp >= ? GROUP BY day ORDER BY day",
                (since,),
            ).fetchall()

            total_activity = self._conn.execute("SELECT COUNT(*) AS n FROM activity").fetchone()["n"]
            auto_filed_count = self._conn.execute("SELECT COUNT(*) AS n FROM activity WHERE auto_filed = 1").fetchone()["n"]

        return {
            "total_organized": total_organized,
            "category_breakdown": [{"category": r["category"], "count": r["n"]} for r in category_rows],
            "daily_trend": [{"date": r["day"], "count": r["n"]} for r in trend_rows],
            "total_activity": total_activity,
            "auto_filed_count": auto_filed_count,
        }

    # -- review queue -------------------------------------------------------

    def add_review_item(
        self,
        staged_path: str,
        original_path: str,
        filename: str,
        extension: str | None,
        text_snippet: str,
        candidates: list[dict],
        reason: str,
        error: str | None = None,
        content_hash: str | None = None,
        timestamp: float | None = None,
    ) -> int:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO review_queue (timestamp, staged_path, original_path, filename, extension, text_snippet, candidates_json, reason, error, content_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ts, staged_path, original_path, filename, extension, text_snippet, json.dumps(candidates), reason, error, content_hash),
            )
            self._conn.commit()
            return cur.lastrowid

    def list_review_queue(self) -> list[dict]:
        """Every review item NOT currently snoozed, oldest first. Snoozes
        whose time has passed are cleared (so the item reappears here) as
        a side effect of calling this -- the same behavior a periodic
        background sweep would give, without needing one.
        """
        self.clear_expired_snoozes()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM review_queue WHERE snoozed_until IS NULL ORDER BY timestamp ASC"
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["candidates"] = json.loads(item.pop("candidates_json"))
            items.append(item)
        return items

    def list_snoozed_items(self) -> list[dict]:
        """Currently-snoozed review items, soonest-to-reappear first."""
        self.clear_expired_snoozes()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM review_queue WHERE snoozed_until IS NOT NULL ORDER BY snoozed_until ASC"
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["candidates"] = json.loads(item.pop("candidates_json"))
            items.append(item)
        return items

    def set_snooze(self, item_id: int, until_timestamp: float) -> None:
        with self._lock:
            self._conn.execute("UPDATE review_queue SET snoozed_until = ? WHERE id = ?", (until_timestamp, item_id))
            self._conn.commit()

    def clear_expired_snoozes(self, now: float | None = None) -> None:
        cutoff = now if now is not None else time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE review_queue SET snoozed_until = NULL WHERE snoozed_until IS NOT NULL AND snoozed_until <= ?",
                (cutoff,),
            )
            self._conn.commit()

    def clear_all_snoozes(self) -> None:
        """Unsnoozes every item regardless of timer -- called once when the
        pipeline starts, so snoozed items reappear "on next app launch" per
        spec, independent of how much time has actually passed."""
        with self._lock:
            self._conn.execute("UPDATE review_queue SET snoozed_until = NULL WHERE snoozed_until IS NOT NULL")
            self._conn.commit()

    def get_review_item(self, item_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM review_queue WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["candidates"] = json.loads(item.pop("candidates_json"))
        return item

    def remove_review_item(self, item_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM review_queue WHERE id = ?", (item_id,))
            self._conn.commit()

    def count_review_queue(self) -> int:
        """Count of items actually awaiting review right now -- excludes
        snoozed items, consistent with `list_review_queue()`."""
        self.clear_expired_snoozes()
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM review_queue WHERE snoozed_until IS NULL").fetchone()
        return row["n"] if row else 0

    # -- undo log -----------------------------------------------------------

    def add_undo_entry(
        self, original_path: str, dest_path: str, category: str, content_hash: str | None = None, timestamp: float | None = None
    ) -> int:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO undo_log (timestamp, original_path, dest_path, category, undone, content_hash) VALUES (?, ?, ?, ?, 0, ?)",
                (ts, original_path, dest_path, category, content_hash),
            )
            self._conn.commit()
            return cur.lastrowid

    def list_undo_log(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM undo_log ORDER BY timestamp DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def get_undo_entry(self, entry_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM undo_log WHERE id = ?", (entry_id,)).fetchone()
        return dict(row) if row else None

    def get_undo_entry_by_dest_path(self, dest_path: str) -> dict | None:
        """Most recent undo-log row for a given destination path -- lets a
        caller that already has a moved-to path (but not the row's id)
        look up its undo entry, e.g. to support "undo the confirm I just
        did" from the UI without threading the id through every call site.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM undo_log WHERE dest_path = ? ORDER BY id DESC LIMIT 1", (dest_path,)
            ).fetchone()
        return dict(row) if row else None

    def mark_undo_done(self, entry_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE undo_log SET undone = 1 WHERE id = ?", (entry_id,))
            self._conn.commit()

    # -- file index (every file the pipeline has ever touched) --------------

    def upsert_file_index(
        self,
        content_hash: str,
        current_path: str,
        filename: str,
        status: str,
        extension: str | None = None,
        size_bytes: int | None = None,
        category: str | None = None,
        topic_heading: str | None = None,
        topic_keywords: list[str] | None = None,
        text_preview: str | None = None,
        error: str | None = None,
        timestamp: float | None = None,
        project: str | None = None,
    ) -> None:
        """Inserts or updates the single row tracking this file's current
        location/status, keyed by content hash so it survives being moved
        (auto-filed, confirmed, undone -- all update the same row).

        `project` is an orthogonal, manual grouping (Projects tab) separate
        from the ML-assigned `category` -- callers that aren't moving a file
        into/out of a project should pass through the row's existing value
        (e.g. `entry.get("project")`) rather than omitting it, or a
        reclassify/undo call would silently clear it.
        """
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO file_index (
                    content_hash, current_path, filename, extension, size_bytes,
                    category, status, topic_heading, topic_keywords_json, text_preview,
                    error, first_seen_at, updated_at, project
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(content_hash) DO UPDATE SET
                    current_path=excluded.current_path,
                    filename=excluded.filename,
                    extension=excluded.extension,
                    size_bytes=excluded.size_bytes,
                    category=excluded.category,
                    status=excluded.status,
                    topic_heading=excluded.topic_heading,
                    topic_keywords_json=excluded.topic_keywords_json,
                    text_preview=excluded.text_preview,
                    error=excluded.error,
                    updated_at=excluded.updated_at,
                    project=excluded.project
                """,
                (
                    content_hash, current_path, filename, extension, size_bytes,
                    category, status, topic_heading, json.dumps(topic_keywords or []), text_preview,
                    error, ts, ts, project,
                ),
            )
            self._conn.commit()

    def list_file_index(self, limit: int = 1000) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM file_index ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["topic_keywords"] = json.loads(item.pop("topic_keywords_json"))
            items.append(item)
        return items

    def get_file_index_entry(self, content_hash: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM file_index WHERE content_hash = ?", (content_hash,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["topic_keywords"] = json.loads(item.pop("topic_keywords_json"))
        return item

    # -- ignore list (files permanently excluded from processing) -----------

    def add_ignored_file(
        self, content_hash: str, filename: str, original_path: str, reason: str | None = None, timestamp: float | None = None
    ) -> None:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO ignored_files (content_hash, filename, original_path, reason, timestamp) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(content_hash) DO UPDATE SET filename=excluded.filename, original_path=excluded.original_path, "
                "reason=excluded.reason, timestamp=excluded.timestamp",
                (content_hash, filename, original_path, reason, ts),
            )
            self._conn.commit()

    def is_ignored(self, content_hash: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM ignored_files WHERE content_hash = ?", (content_hash,)).fetchone()
        return row is not None

    def list_ignored_files(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ignored_files ORDER BY timestamp DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def remove_ignored_file(self, content_hash: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM ignored_files WHERE content_hash = ?", (content_hash,))
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


@dataclasses.dataclass
class GuiSettings:
    onboarding_complete: bool = False
    organized_root: str | None = None  # base folder under which category subfolders are created
    pending_staging_folder: str | None = None  # where files awaiting review are physically kept
    projects_root: str | None = None  # base folder for manually-created Projects subfolders
    notify_auto_filed: bool = False  # off by default -- can get noisy
    notify_review_needed: bool = True  # on by default -- this needs user action
    paused: bool = False

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def load_gui_settings(path: str | Path) -> GuiSettings:
    settings_path = Path(path)
    if not settings_path.exists():
        return GuiSettings()
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read GUI settings %s (%s); using defaults", settings_path, exc)
        return GuiSettings()
    known_fields = {f.name for f in dataclasses.fields(GuiSettings)}
    return GuiSettings(**{k: v for k, v in data.items() if k in known_fields})


def save_gui_settings(settings: GuiSettings, path: str | Path) -> None:
    settings_path = Path(path)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = settings_path.with_suffix(settings_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(settings.to_dict(), indent=2), encoding="utf-8")
    tmp_path.replace(settings_path)
