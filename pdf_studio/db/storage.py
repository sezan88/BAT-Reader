"""Thread-safe SQLite storage for reading stats, recent files, settings, Pomodoro, and sync queue."""

from __future__ import annotations

import datetime
import json
import logging
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger("pdf_studio.storage")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "reading_mode": "dark",
    "default_zoom": 1.0,
    "pomodoro_work_min": 25,
    "pomodoro_short_min": 5,
    "pomodoro_long_min": 15,
    "auto_save_enabled": True,
    "auto_save_interval_min": 5,
    "auto_sync_enabled": False,
    "allow_external_services": False,
    "font_family": "Inter",
    "font_size": 13,
}


def _default_db_path() -> str:
    data_dir = os.path.join(os.path.expanduser("~"), ".pdf_studio")
    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, "pdf_studio.db")


class StorageManager:
    """Manages local SQLite persistence for PDF Studio."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or _default_db_path()
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        try:
            os.chmod(self.db_path, 0o600)
        except Exception:
            pass
        try:
            from core.security import _restrict_win_acl

            _restrict_win_acl(self.db_path, is_dir=False)
        except Exception:
            pass

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS reading_stats (
                    file_hash TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    total_seconds INTEGER NOT NULL DEFAULT 0,
                    first_opened TEXT NOT NULL,
                    last_opened TEXT NOT NULL,
                    pages_visited TEXT NOT NULL DEFAULT '[]',
                    last_page INTEGER NOT NULL DEFAULT 0,
                    last_zoom REAL NOT NULL DEFAULT 1.0
                );

                CREATE TABLE IF NOT EXISTS recent_files (
                    file_path TEXT PRIMARY KEY,
                    file_hash TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    last_opened TEXT NOT NULL,
                    page_count INTEGER NOT NULL DEFAULT 0,
                    thumbnail_png BLOB
                );

                CREATE TABLE IF NOT EXISTS pomodoro_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    completed_at TEXT NOT NULL,
                    date_str TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    duration_seconds INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    local_path TEXT NOT NULL,
                    drive_file_id TEXT DEFAULT '',
                    action TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    last_error TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> Dict[str, Any]:
        merged = dict(DEFAULT_SETTINGS)
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM app_settings").fetchall()
            for r in rows:
                try:
                    merged[r["key"]] = json.loads(r["value"])
                except Exception:
                    merged[r["key"]] = r["value"]
        return merged

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self.get_settings().get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def update_settings(self, updates: Dict[str, Any]) -> None:
        with self._lock:
            for k, v in updates.items():
                self._conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, json.dumps(v)),
                )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Reading Tracker & Zoom Memory
    # ------------------------------------------------------------------
    def record_file_opened(
        self,
        file_hash: str,
        file_path: str,
        file_name: str,
        page_num: int = 0,
        default_zoom: float = 1.0,
    ) -> Dict[str, Any]:
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM reading_stats WHERE file_hash = ?", (file_hash,)
            ).fetchone()
            if row is None:
                pages = [page_num]
                self._conn.execute(
                    """
                    INSERT INTO reading_stats
                        (file_hash, file_path, file_name, total_seconds, first_opened,
                         last_opened, pages_visited, last_page, last_zoom)
                    VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (file_hash, file_path, file_name, now, now, json.dumps(pages), page_num, default_zoom),
                )
                self._conn.commit()
                return {
                    "file_hash": file_hash,
                    "file_path": file_path,
                    "file_name": file_name,
                    "total_seconds": 0,
                    "first_opened": now,
                    "last_opened": now,
                    "pages_visited": pages,
                    "last_page": page_num,
                    "last_zoom": default_zoom,
                }
            else:
                pages = sorted(set(json.loads(row["pages_visited"]) + [page_num]))
                self._conn.execute(
                    """
                    UPDATE reading_stats
                    SET file_path = ?, file_name = ?, last_opened = ?, pages_visited = ?
                    WHERE file_hash = ?
                    """,
                    (file_path, file_name, now, json.dumps(pages), file_hash),
                )
                self._conn.commit()
                return {
                    "file_hash": file_hash,
                    "file_path": file_path,
                    "file_name": file_name,
                    "total_seconds": int(row["total_seconds"]),
                    "first_opened": row["first_opened"],
                    "last_opened": now,
                    "pages_visited": pages,
                    "last_page": int(row["last_page"]),
                    "last_zoom": float(row["last_zoom"]),
                }

    def add_reading_seconds(
        self, file_hash: str, seconds: int, current_page: Optional[int] = None, zoom: Optional[float] = None
    ) -> None:
        if seconds <= 0 and current_page is None and zoom is None:
            return
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute(
                "SELECT total_seconds, pages_visited, last_page, last_zoom FROM reading_stats WHERE file_hash = ?",
                (file_hash,),
            ).fetchone()
            if row is None:
                return
            total = int(row["total_seconds"]) + max(0, seconds)
            pages = set(json.loads(row["pages_visited"]))
            last_page = int(row["last_page"])
            if current_page is not None:
                pages.add(current_page)
                last_page = current_page
            last_zoom = float(zoom) if zoom is not None else float(row["last_zoom"])
            self._conn.execute(
                """
                UPDATE reading_stats
                SET total_seconds = ?, last_opened = ?, pages_visited = ?, last_page = ?, last_zoom = ?
                WHERE file_hash = ?
                """,
                (total, now, json.dumps(sorted(pages)), last_page, last_zoom, file_hash),
            )
            self._conn.commit()

    def get_reading_stats(self, file_hash: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM reading_stats WHERE file_hash = ?", (file_hash,)
            ).fetchone()
            if row is None:
                return None
            return {
                "file_hash": row["file_hash"],
                "file_path": row["file_path"],
                "file_name": row["file_name"],
                "total_seconds": int(row["total_seconds"]),
                "first_opened": row["first_opened"],
                "last_opened": row["last_opened"],
                "pages_visited": json.loads(row["pages_visited"]),
                "last_page": int(row["last_page"]),
                "last_zoom": float(row["last_zoom"]),
            }

    def get_saved_zoom(self, file_hash: str, default_zoom: float = 1.0) -> float:
        stats = self.get_reading_stats(file_hash)
        if stats:
            return float(stats.get("last_zoom", default_zoom))
        return default_zoom

    # ------------------------------------------------------------------
    # Recent Files (max 10)
    # ------------------------------------------------------------------
    def add_recent_file(
        self,
        file_path: str,
        file_hash: str,
        file_name: str,
        page_count: int,
        thumbnail_png: Optional[bytes] = None,
    ) -> None:
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO recent_files (file_path, file_hash, file_name, last_opened, page_count, thumbnail_png)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    file_hash = excluded.file_hash,
                    file_name = excluded.file_name,
                    last_opened = excluded.last_opened,
                    page_count = excluded.page_count,
                    thumbnail_png = COALESCE(excluded.thumbnail_png, recent_files.thumbnail_png)
                """,
                (file_path, file_hash, file_name, now, page_count, thumbnail_png),
            )
            # Keep only top 10 most recent
            self._conn.execute(
                """
                DELETE FROM recent_files
                WHERE file_path NOT IN (
                    SELECT file_path FROM recent_files ORDER BY last_opened DESC LIMIT 10
                )
                """
            )
            self._conn.commit()

    def get_recent_files(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recent_files ORDER BY last_opened DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                {
                    "file_path": r["file_path"],
                    "file_hash": r["file_hash"],
                    "file_name": r["file_name"],
                    "last_opened": r["last_opened"],
                    "page_count": int(r["page_count"]),
                    "thumbnail_png": r["thumbnail_png"],
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Pomodoro Sessions
    # ------------------------------------------------------------------
    def log_pomodoro_session(self, mode: str, duration_seconds: int) -> None:
        now = datetime.datetime.now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO pomodoro_sessions (completed_at, date_str, mode, duration_seconds)
                VALUES (?, ?, ?, ?)
                """,
                (now.isoformat(timespec="seconds"), now.strftime("%Y-%m-%d"), mode, duration_seconds),
            )
            self._conn.commit()

    def get_today_pomodoro_count(self) -> int:
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM pomodoro_sessions WHERE date_str = ? AND mode = 'work'",
                (today,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # ------------------------------------------------------------------
    # Google Drive Offline Sync Queue
    # ------------------------------------------------------------------
    def enqueue_sync(self, local_path: str, action: str = "upload", drive_file_id: str = "") -> int:
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO sync_queue (local_path, drive_file_id, action, created_at, status)
                VALUES (?, ?, ?, ?, 'pending')
                """,
                (local_path, drive_file_id, action, now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_pending_syncs(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sync_queue WHERE status = 'pending' ORDER BY id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_sync_done(self, queue_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sync_queue WHERE id = ?", (queue_id,))
            self._conn.commit()

    def mark_sync_error(self, queue_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sync_queue SET last_error = ? WHERE id = ?", (error[:300], queue_id)
            )
            self._conn.commit()
