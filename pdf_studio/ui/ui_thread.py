"""Thread-safe main-thread UI callback queue for Tkinter."""

from __future__ import annotations

import logging
import queue
import tkinter as tk
from typing import Callable

logger = logging.getLogger("pdf_studio.ui_thread")


class UIThreadQueue:
    """Queues callables from worker threads and drains them on the Tk main thread."""

    def __init__(self, root: tk.Misc, interval_ms: int = 50) -> None:
        self._root = root
        self._interval_ms = interval_ms
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._running = True
        self._root.after(self._interval_ms, self._drain)

    def post(self, fn: Callable[[], None]) -> None:
        if self._running:
            self._queue.put(fn)

    def stop(self) -> None:
        self._running = False

    def _drain(self) -> None:
        if not self._running:
            return
        try:
            while not self._queue.empty():
                fn = self._queue.get_nowait()
                try:
                    fn()
                except Exception as exc:
                    logger.warning("UIThreadQueue callback failed: %s", exc, exc_info=True)
        finally:
            if self._running:
                try:
                    if self._root.winfo_exists():
                        self._root.after(self._interval_ms, self._drain)
                except tk.TclError:
                    self._running = False
