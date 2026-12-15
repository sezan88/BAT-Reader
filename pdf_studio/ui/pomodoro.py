"""Collapsible Pomodoro timer widget with circular progress ring and pygame alarm."""

from __future__ import annotations

import logging
import math
import os
import threading
import time
import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from db.storage import StorageManager
from ui.icons import ICON_PRIMARY, ICON_RESTING, get_icon
from ui.themes import COLORS, font_body, font_heading, font_label

logger = logging.getLogger("pdf_studio.pomodoro")

DEFAULT_WORK_MIN = 50
DEFAULT_BREAK_MIN = 10
DEFAULT_LONG_MIN = 15
MAX_CYCLES = 20


class PomodoroController:
    """Deadline-based Pomodoro engine: Work -> auto Break, repeated for N cycles."""

    def __init__(self, storage: StorageManager) -> None:
        self.storage = storage
        self._settings: dict = self._load_settings()
        self.mode: str = "work"  # "work", "short_break", "long_break"
        self.running: bool = False
        self.target_cycles: int = 1
        self.current_cycle: int = 1
        self.plan_done: bool = False
        try:
            self.completed_today: int = storage.get_today_pomodoro_count()
        except Exception:
            self.completed_today = 0
        self.total_seconds: int = self._duration_for_mode("work")
        self.remaining_seconds: int = self.total_seconds
        self._deadline: Optional[float] = None
        self._listeners: list[Callable[[], None]] = []

    # ---- settings -------------------------------------------------
    def _load_settings(self) -> dict:
        s = dict(self.storage.get_settings())
        if not s.get("pomodoro_v2_applied"):
            self.storage.update_settings(
                {
                    "pomodoro_work_min": DEFAULT_WORK_MIN,
                    "pomodoro_short_min": DEFAULT_BREAK_MIN,
                    "pomodoro_v2_applied": True,
                }
            )
            s = dict(self.storage.get_settings())
        return s

    def _duration_for_mode(self, mode: str) -> int:
        s = self._settings
        if mode == "short_break":
            minutes = s.get("pomodoro_short_min", DEFAULT_BREAK_MIN)
        elif mode == "long_break":
            minutes = s.get("pomodoro_long_min", DEFAULT_LONG_MIN)
        else:
            minutes = s.get("pomodoro_work_min", DEFAULT_WORK_MIN)
        try:
            return max(1, int(minutes)) * 60
        except (TypeError, ValueError):
            return (DEFAULT_WORK_MIN if mode == "work" else DEFAULT_BREAK_MIN) * 60

    def reload_intervals(self) -> None:
        self._settings = dict(self.storage.get_settings())
        if not self.running:
            self.total_seconds = self._duration_for_mode(self.mode)
            self.remaining_seconds = self.total_seconds
            self._notify()

    # ---- listeners -------------------------------------------------
    def add_listener(self, cb: Callable[[], None]) -> None:
        if cb not in self._listeners:
            self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        if cb in self._listeners:
            self._listeners.remove(cb)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                logger.warning("Pomodoro listener failed", exc_info=True)

    # ---- controls --------------------------------------------------
    def set_target_cycles(self, n) -> None:
        """Set number of cycles (1..MAX_CYCLES). Invalid input -> 1. Ignored while running."""
        if self.running:
            return
        try:
            n = int(n)
        except (TypeError, ValueError):
            n = 1
        n = max(1, min(MAX_CYCLES, n))
        self.target_cycles = n
        if self.current_cycle > n:
            self.current_cycle = n
        self._notify()

    def set_mode(self, mode: str) -> None:
        self.running = False
        self._deadline = None
        self.mode = mode
        self.plan_done = False
        self.total_seconds = self._duration_for_mode(mode)
        self.remaining_seconds = self.total_seconds
        self._notify()

    def toggle_start_pause(self) -> None:
        if self.running:
            self._sync_remaining()
            self._deadline = None
            self.running = False
        else:
            if self.remaining_seconds <= 0:
                self.remaining_seconds = self.total_seconds
            self.plan_done = False
            self._deadline = time.monotonic() + self.remaining_seconds
            self.running = True
        self._notify()

    def reset(self) -> None:
        """Restart the whole plan: cycle 1, Work, stopped."""
        self.running = False
        self._deadline = None
        self.mode = "work"
        self.current_cycle = 1
        self.plan_done = False
        self.total_seconds = self._duration_for_mode("work")
        self.remaining_seconds = self.total_seconds
        self._notify()

    # ---- clock -----------------------------------------------------
    def _sync_remaining(self) -> bool:
        """remaining = max(0, ceil(deadline - now)). Returns True if the shown second changed."""
        if self._deadline is None:
            return False
        new_rem = max(0, math.ceil(self._deadline - time.monotonic()))
        changed = new_rem != self.remaining_seconds
        self.remaining_seconds = new_rem
        return changed

    def tick(self) -> Optional[str]:
        """Call ~4x per second. Returns the finished mode name when a phase just ended."""
        if not self.running or self._deadline is None:
            return None
        changed = self._sync_remaining()
        if self.remaining_seconds > 0:
            if changed:
                self._notify()
            return None
        return self._finish_phase()  # at most ONE phase end per tick

    def _finish_phase(self) -> str:
        finished = self.mode
        try:
            self.storage.log_pomodoro_session(finished, self.total_seconds)
        except Exception:
            logger.warning("Could not log Pomodoro session", exc_info=True)

        keep_running = True
        if finished == "work":
            try:
                self.completed_today = self.storage.get_today_pomodoro_count()
            except Exception:
                self.completed_today += 1
            next_mode = "short_break"
        elif self.current_cycle < self.target_cycles:
            self.current_cycle += 1
            next_mode = "work"
        else:  # last break of the last cycle -> plan complete
            next_mode = "work"
            keep_running = False
            self.plan_done = True
            self.current_cycle = 1

        self.play_alarm()  # rings at the end of EVERY phase
        self.mode = next_mode
        self.total_seconds = self._duration_for_mode(next_mode)
        self.remaining_seconds = self.total_seconds
        if keep_running:
            self._deadline = time.monotonic() + self.total_seconds
            self.running = True
        else:
            self._deadline = None
            self.running = False
        self._notify()
        return finished

    def play_alarm(self) -> None:
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sound_path = os.path.join(base_dir, "assets", "sounds", "alarm.mp3")
        if not os.path.isfile(sound_path):
            return

        def worker() -> None:
            try:
                import pygame

                if not pygame.mixer.get_init():
                    pygame.mixer.init()
                pygame.mixer.music.load(sound_path)
                pygame.mixer.music.play()
            except Exception as exc:
                logger.warning("Failed playing Pomodoro alarm: %s", exc)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-Alarm").start()

    @property
    def formatted_time(self) -> str:
        m, s = divmod(max(0, self.remaining_seconds), 60)
        return f"{m:02d}:{s:02d}"

    @property
    def progress(self) -> float:
        if self.total_seconds <= 0:
            return 0.0
        return 1.0 - (self.remaining_seconds / self.total_seconds)

    @property
    def cycle_text(self) -> str:
        if self.plan_done:
            return f"Done {self.target_cycles}/{self.target_cycles}"
        return f"Cycle {self.current_cycle}/{self.target_cycles}"


class PomodoroPopup(ctk.CTkFrame):
    """Collapsible Pomodoro card with circular progress ring, mode switcher, and controls."""

    def __init__(self, master: tk.Widget, controller: PomodoroController, on_close: Callable[[], None]) -> None:
        super().__init__(
            master,
            fg_color=COLORS["panel"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=12,
            width=270,
            height=330,
        )
        self.pack_propagate(False)
        self.controller = controller
        self.on_close = on_close

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(10, 4))

        ctk.CTkLabel(
            header,
            text="Pomodoro Timer",
            font=font_label(bold=True),
            text_color=COLORS["text_primary"],
        ).pack(side="left")

        ctk.CTkButton(
            header,
            text="",
            image=get_icon("close", 14, ICON_RESTING),
            width=26,
            height=24,
            fg_color="transparent",
            hover_color=COLORS["btn_hover"],
            text_color=COLORS["text_secondary"],
            command=self.on_close,
        ).pack(side="right")

        # Mode selector pills
        modes_row = ctk.CTkFrame(self, fg_color="transparent")
        modes_row.pack(fill="x", padx=12, pady=(0, 6))
        self._mode_btns: dict[str, ctk.CTkButton] = {}
        for key, label in [("work", "Work"), ("short_break", "Break")]:
            btn = ctk.CTkButton(
                modes_row,
                text=label,
                height=24,
                width=74,
                font=font_body(),
                corner_radius=6,
                command=lambda m=key: self.controller.set_mode(m),
            )
            btn.pack(side="left", padx=3)
            self._mode_btns[key] = btn

        cyc_row = ctk.CTkFrame(self, fg_color="transparent")
        cyc_row.pack(fill="x", padx=12, pady=(0, 4))
        ctk.CTkLabel(cyc_row, text="Cycles", font=font_body(), text_color=COLORS["text_secondary"]).pack(side="left", padx=(3, 8))
        self.cycle_minus = ctk.CTkButton(cyc_row, text="", image=get_icon("zoom_out", 14, ICON_PRIMARY), width=26, height=24, fg_color=COLORS["surface"],
                                         hover_color=COLORS["btn_hover"], command=lambda: self._bump_cycles(-1))
        self.cycle_minus.pack(side="left", padx=2)
        self.cycle_entry = ctk.CTkEntry(cyc_row, width=44, height=24, justify="center", font=font_body())
        self.cycle_entry.insert(0, str(self.controller.target_cycles))
        self.cycle_entry.pack(side="left", padx=2)
        self.cycle_entry.bind("<Return>", self._commit_cycle_entry)
        self.cycle_entry.bind("<FocusOut>", self._commit_cycle_entry)
        self.cycle_plus = ctk.CTkButton(cyc_row, text="", image=get_icon("zoom_in", 14, ICON_PRIMARY), width=26, height=24, fg_color=COLORS["surface"],
                                        hover_color=COLORS["btn_hover"], command=lambda: self._bump_cycles(1))
        self.cycle_plus.pack(side="left", padx=2)

        # Circular progress ring canvas
        self.ring_canvas = tk.Canvas(
            self,
            width=126,
            height=126,
            bg=COLORS["panel"],
            highlightthickness=0,
        )
        self.ring_canvas.pack(pady=4)

        size, pad, w = 126, 14, 12
        bbox = (pad, pad, size - pad, size - pad)
        self.ring_canvas.create_oval(*bbox, outline=COLORS["border"], width=w)
        self._arc_id = self.ring_canvas.create_arc(*bbox, start=90, extent=0, style="arc",
                                                   outline=COLORS["highlight"], width=w)
        self._time_id = self.ring_canvas.create_text(size // 2, size // 2 - 4, text="", fill=COLORS["text_primary"], font=font_heading(bold=True))
        self._mode_id = self.ring_canvas.create_text(size // 2, size // 2 + 18, text="", fill=COLORS["text_secondary"], font=(font_body()[0], 9, "bold"))

        # Controls
        ctrl_row = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_row.pack(pady=(4, 6))

        self.start_btn = ctk.CTkButton(
            ctrl_row,
            text="Start",
            width=86,
            height=30,
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_body(bold=True),
            command=self._on_start_pause,
        )
        self.start_btn.pack(side="left", padx=4)

        ctk.CTkButton(
            ctrl_row,
            text="Reset",
            width=74,
            height=30,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            command=self.controller.reset,
        ).pack(side="left", padx=4)

        self.count_lbl = ctk.CTkLabel(
            self,
            text="Today: 0 sessions",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.count_lbl.pack(pady=(0, 8))

        self.controller.add_listener(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        if not self.winfo_exists():
            return
        c = self.controller
        for key, btn in self._mode_btns.items():
            active = key == c.mode
            btn.configure(
                fg_color=COLORS["accent"] if active else COLORS["surface"],
                hover_color=COLORS["accent_hover"] if active else COLORS["btn_hover"],
                text_color=COLORS["text_primary"] if active else COLORS["text_secondary"],
            )
        self.start_btn.configure(text="Pause" if c.running else "Start")
        self.count_lbl.configure(text=f"{c.cycle_text}  ·  Today: {c.completed_today}")
        self._sync_cycle_widgets()
        self._draw_ring()

    def _draw_ring(self) -> None:
        c = self.controller
        p = max(0.0, min(1.0, c.progress))
        color = COLORS["highlight"] if c.mode == "work" else COLORS["success"]
        self.ring_canvas.itemconfigure(
            self._arc_id, extent=-359.9 * p, outline=color, state="normal" if p > 0.001 else "hidden"
        )
        self.ring_canvas.itemconfigure(self._time_id, text=c.formatted_time)
        mode_text = {"work": "FOCUS", "short_break": "BREAK", "long_break": "LONG BREAK"}.get(c.mode, "FOCUS")
        self.ring_canvas.itemconfigure(self._mode_id, text=mode_text)

    def _sync_cycle_widgets(self) -> None:
        state = "disabled" if self.controller.running else "normal"
        self.cycle_entry.configure(state="normal")
        if self.cycle_entry.get() != str(self.controller.target_cycles):
            self.cycle_entry.delete(0, "end")
            self.cycle_entry.insert(0, str(self.controller.target_cycles))
        self.cycle_entry.configure(state=state)
        self.cycle_minus.configure(state=state)
        self.cycle_plus.configure(state=state)

    def _commit_cycle_entry(self, _event=None) -> None:
        raw = self.cycle_entry.get().strip()
        try:
            n = int(raw)
        except ValueError:
            n = 1  # empty / invalid -> default 1
        self.controller.set_target_cycles(n)
        self._sync_cycle_widgets()

    def _bump_cycles(self, delta: int) -> None:
        self.controller.set_target_cycles(self.controller.target_cycles + delta)

    def _on_start_pause(self) -> None:
        if not self.controller.running:
            self._commit_cycle_entry()  # typed value counts even if the entry never lost focus
        self.controller.toggle_start_pause()

    def destroy(self) -> None:
        try:
            self.controller.remove_listener(self.refresh)
        except Exception:
            pass
        super().destroy()
