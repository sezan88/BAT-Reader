"""Reading time and page-visit tracker backed by StorageManager."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from db.storage import StorageManager

logger = logging.getLogger("pdf_studio.tracker")


def format_duration(seconds: int) -> str:
    """Format seconds as human-readable HH:MM:SS or MM:SS."""
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m:02d}m {s:02d}s"


class ReadingTracker:
    """Tracks time spent reading each PDF, visited pages, and per-file zoom."""

    def __init__(self, storage: StorageManager) -> None:
        self.storage = storage
        self._active_hash: Optional[str] = None
        self._active_page: int = 0
        self._active_zoom: float = 1.0
        self._pending_seconds: int = 0
        self._session_seconds: int = 0

    @property
    def session_seconds(self) -> int:
        return self._session_seconds

    def set_active_document(
        self,
        file_hash: Optional[str],
        file_path: str = "",
        file_name: str = "",
        page_num: int = 0,
        zoom: float = 1.0,
    ) -> Optional[Dict[str, Any]]:
        """Switch active tracked PDF and flush any pending seconds."""
        self.flush()
        self._active_hash = file_hash
        self._active_page = page_num
        self._active_zoom = zoom
        self._session_seconds = 0
        if file_hash:
            return self.storage.record_file_opened(
                file_hash=file_hash,
                file_path=file_path,
                file_name=file_name,
                page_num=page_num,
                default_zoom=zoom,
            )
        return None

    def tick(self) -> None:
        """Advance active reading timer by 1 second."""
        if not self._active_hash:
            return
        self._pending_seconds += 1
        self._session_seconds += 1
        if self._pending_seconds >= 10:
            self.flush()

    def update_position(self, page_num: int, zoom: float) -> None:
        self._active_page = page_num
        self._active_zoom = zoom
        if self._active_hash:
            self.storage.add_reading_seconds(
                self._active_hash, 0, current_page=page_num, zoom=zoom
            )

    def flush(self) -> None:
        if self._active_hash and self._pending_seconds > 0:
            secs = self._pending_seconds
            self._pending_seconds = 0
            try:
                self.storage.add_reading_seconds(
                    self._active_hash,
                    secs,
                    current_page=self._active_page,
                    zoom=self._active_zoom,
                )
            except Exception as exc:
                logger.warning("Failed flushing reading stats: %s", exc)

    def get_stats(self, file_hash: str) -> Optional[Dict[str, Any]]:
        self.flush()
        return self.storage.get_reading_stats(file_hash)
