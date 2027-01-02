"""Collapsible Pomodoro timer widget with smooth gradient progress bar and native alarm."""

from __future__ import annotations

import logging
import math
import os
import subprocess
import sys
import time
import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from db.storage import StorageManager
from ui.icons import ICON_PRIMARY, ICON_RESTING, get_icon
from ui.themes import COLORS, font_body, font_heading, font_label

logger = logging.getLogger("pdf_studio.pomodoro")

STUDY_OPTIONS: tuple[int, ...] = (50, 25)
DEFAULT_WORK_MIN = 50
BREAK_BY_WORK_MIN: dict[int, int] = {50: 10, 25: 5}
MAX_CYCLES_BY_WORK_MIN: dict[int, int] = {50: 10, 25: 20}
_ANIM_INTERVAL_MS = 33  # ~30 fps, touches only the progress mask coords
_BAR_GRADIENT_SLICES = 48


def _hex_to_rgb(hex_col: str) -> tuple[int, int, int]:
    c = hex_col.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _lerp_color(c0: tuple[int, int, int], c1: tuple[int, int, int], t: float) -> str:
    r = int(round(c0[0] + (c1[0] - c0[0]) * t))
    g = int(round(c0[1] + (c1[1] - c0[1]) * t))
    b = int(round(c0[2] + (c1[2] - c0[2]) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


class PomodoroController:
    """Deadline-based Pomodoro engine: Work -> auto Break between cycles only."""

    def __init__(self, storage: StorageManager) -> None:
        self.storage = storage
        self._settings: dict = self._load_settings()
        self.work_minutes: int = self._normalize_work_min(
            self._settings.get("pomodoro_work_min", DEFAULT_WORK_MIN)
        )
        self.mode: str = "work"  # "work" or "break"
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
        self._alarm_proc: Optional[subprocess.Popen] = None
        self._alarm_missing_warned: bool = False

    # ---- settings -------------------------------------------------
    @staticmethod
    def _normalize_work_min(value) -> int:
        try:
            v = int(value)
        except (TypeError, ValueError):
            return DEFAULT_WORK_MIN
        return v if v in STUDY_OPTIONS else DEFAULT_WORK_MIN

    def _load_settings(self) -> dict:
        s = dict(self.storage.get_settings())
        if not s.get("pomodoro_v2_applied"):
            self.storage.update_settings(
                {
                    "pomodoro_work_min": DEFAULT_WORK_MIN,
                    "pomodoro_short_min": BREAK_BY_WORK_MIN[DEFAULT_WORK_MIN],
                    "pomodoro_v2_applied": True,
                }
            )
            s = dict(self.storage.get_settings())
        return s

    def max_cycles(self) -> int:
        return MAX_CYCLES_BY_WORK_MIN.get(self.work_minutes, 10)

    def _break_minutes(self) -> int:
        return BREAK_BY_WORK_MIN.get(self.work_minutes, 10)

    def _duration_for_mode(self, mode: str) -> int:
        if mode == "break":
            return self._break_minutes() * 60
        return self.work_minutes * 60

    def reload_intervals(self) -> None:
        self._settings = dict(self.storage.get_settings())
        if not self.running:
            self.work_minutes = self._normalize_work_min(
                self._settings.get("pomodoro_work_min", DEFAULT_WORK_MIN)
            )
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
    def set_work_minutes(self, minutes: int) -> None:
        """Select study duration (50 or 25 min). Ignored while running."""
        if self.running:
            return
        norm = self._normalize_work_min(minutes)
        if norm == self.work_minutes and self.mode == "work" and not self.plan_done:
            return
        self.work_minutes = norm
        self.mode = "work"
        self.current_cycle = 1
        self.plan_done = False
        max_c = self.max_cycles()
        if self.target_cycles > max_c:
            self.target_cycles = max_c
        self.total_seconds = self._duration_for_mode("work")
        self.remaining_seconds = self.total_seconds
        try:
            self.storage.update_settings(
                {
                    "pomodoro_work_min": norm,
                    "pomodoro_short_min": self._break_minutes(),
                }
            )
        except Exception:
            logger.warning("Could not persist pomodoro_work_min", exc_info=True)
        self._notify()

    def set_target_cycles(self, n) -> None:
        """Set number of cycles (1..max_cycles()). Invalid input -> 1. Ignored while running."""
        if self.running:
            return
        try:
            n = int(n)
        except (TypeError, ValueError):
            n = 1
        n = max(1, min(self.max_cycles(), n))
        self.target_cycles = n
        if self.current_cycle > n:
            self.current_cycle = n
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
            if self.current_cycle < self.target_cycles:
                next_mode = "break"
            else:  # final study of the last cycle -> plan complete, NO trailing break
                next_mode = "work"
                keep_running = False
                self.plan_done = True
                self.current_cycle = 1
        else:  # break finished -> next study cycle
            self.current_cycle += 1
            next_mode = "work"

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

        try:
            from ui.assets import resolve_asset

            exe = resolve_asset("assets", "bin", "alarmfx.exe")
            if not exe or not os.path.isfile(exe):
                if not self._alarm_missing_warned:
                    self._alarm_missing_warned = True
                    logger.warning("alarmfx.exe not found; Pomodoro alarm disabled")
                return

            prev = self._alarm_proc
            if prev is not None and prev.poll() is None:
                try:
                    prev.terminate()
                except Exception:
                    pass

            kw = {}
            if sys.platform == "win32":
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

            self._alarm_proc = subprocess.Popen(
                [exe, sound_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                **kw,
            )
        except Exception as exc:
            logger.warning("Failed playing Pomodoro alarm: %s", exc)

    @property
    def formatted_time(self) -> str:
        m, s = divmod(max(0, self.remaining_seconds), 60)
        return f"{m:02d}:{s:02d}"

    @property
    def progress(self) -> float:
        """Continuous elapsed fraction in [0.0, 1.0] for smooth progress bar animation."""
        if self.total_seconds <= 0:
            return 0.0
        if self.running and self._deadline is not None:
            rem = max(0.0, self._deadline - time.monotonic())
        else:
            rem = float(max(0, self.remaining_seconds))
        return max(0.0, min(1.0, 1.0 - (rem / self.total_seconds)))

    @property
    def cycle_text(self) -> str:
        if self.plan_done:
            return f"Done {self.target_cycles}/{self.target_cycles}"
        return f"Cycle {self.current_cycle}/{self.target_cycles}"


class PomodoroPopup(ctk.CTkFrame):
    """Modern dark Pomodoro card with smooth cyan-to-pink gradient progress bar."""

    _BAR_W = 242
    _BAR_H = 12

    def __init__(self, master: tk.Widget, controller: PomodoroController, on_close: Callable[[], None]) -> None:
        super().__init__(
            master,
            fg_color=COLORS["panel"],
            border_width=1,
            border_color=COLORS["border"],
            corner_radius=12,
            width=270,
            height=304,
        )
        self.pack_propagate(False)
        self.controller = controller
        self.on_close = on_close
        self._closing: bool = False
        self._anim_after_id: Optional[str] = None

        # Cached state so refresh() only reconfigures widgets whose value actually changed
        self._last_work_min: Optional[int] = None
        self._last_running: Optional[bool] = None
        self._last_mode: Optional[str] = None
        self._last_time_str: Optional[str] = None
        self._last_count_str: Optional[str] = None
        self._last_cycles: Optional[int] = None

        # Header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(12, 8))

        ctk.CTkLabel(
            header,
            text="Pomodoro",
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

        # Study-time selector (50 min / 25 min only — break is derived automatically)
        study_row = ctk.CTkFrame(self, fg_color="transparent")
        study_row.pack(fill="x", padx=14, pady=(0, 8))
        self._study_btns: dict[int, ctk.CTkButton] = {}
        for mins in STUDY_OPTIONS:
            btn = ctk.CTkButton(
                study_row,
                text=f"{mins} min",
                height=28,
                font=font_body(bold=True),
                corner_radius=7,
                command=lambda m=mins: self.controller.set_work_minutes(m),
            )
            btn.pack(side="left", fill="x", expand=True, padx=3)
            self._study_btns[mins] = btn

        # Cycle selector (centered, no label)
        cyc_row = ctk.CTkFrame(self, fg_color="transparent")
        cyc_row.pack(pady=(0, 12))

        self.cycle_minus = ctk.CTkButton(
            cyc_row,
            text="",
            image=get_icon("zoom_out", 14, ICON_PRIMARY),
            width=28,
            height=26,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            command=lambda: self._bump_cycles(-1),
        )
        self.cycle_minus.pack(side="left", padx=2)

        self.cycle_entry = ctk.CTkEntry(cyc_row, width=44, height=26, justify="center", font=font_body())
        self.cycle_entry.insert(0, str(self.controller.target_cycles))
        self.cycle_entry.pack(side="left", padx=2)
        self.cycle_entry.bind("<Return>", self._commit_cycle_entry)
        self.cycle_entry.bind("<FocusOut>", self._commit_cycle_entry)

        self.cycle_plus = ctk.CTkButton(
            cyc_row,
            text="",
            image=get_icon("zoom_in", 14, ICON_PRIMARY),
            width=28,
            height=26,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            command=lambda: self._bump_cycles(1),
        )
        self.cycle_plus.pack(side="left", padx=2)

        # Time readout + mode label
        readout = ctk.CTkFrame(self, fg_color=COLORS["bar_track"], corner_radius=10, border_width=1, border_color=COLORS["border"])
        readout.pack(fill="x", padx=14, pady=(0, 10))

        self._mode_lbl = ctk.CTkLabel(
            readout,
            text="FOCUS",
            font=(font_body()[0], 10, "bold"),
            text_color=COLORS["cyan"],
        )
        self._mode_lbl.pack(pady=(8, 0))

        self._time_lbl = ctk.CTkLabel(
            readout,
            text="",
            font=(font_heading()[0], 30, "bold"),
            text_color=COLORS["text_primary"],
        )
        self._time_lbl.pack(pady=(0, 8))

        # Smooth cyan -> pink gradient progress bar (single mask rect updated per frame)
        self.bar_canvas = tk.Canvas(
            self,
            width=self._BAR_W,
            height=self._BAR_H,
            bg=COLORS["bar_track"],
            highlightthickness=1,
            highlightbackground=COLORS["border"],
        )
        self.bar_canvas.pack(pady=(0, 14))

        c_start = _hex_to_rgb(COLORS["cyan"])
        c_end = _hex_to_rgb(COLORS["pink"])
        slice_w = self._BAR_W / _BAR_GRADIENT_SLICES
        for i in range(_BAR_GRADIENT_SLICES):
            x0 = i * slice_w
            x1 = (i + 1) * slice_w + 1
            col = _lerp_color(c_start, c_end, i / max(1, _BAR_GRADIENT_SLICES - 1))
            self.bar_canvas.create_rectangle(x0, 0, x1, self._BAR_H + 1, fill=col, outline="")

        # Mask covering the unfilled right portion of the gradient
        self._mask_id = self.bar_canvas.create_rectangle(
            0, 0, self._BAR_W + 2, self._BAR_H + 2,
            fill=COLORS["bar_track"],
            outline="",
        )

        # Controls
        ctrl_row = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_row.pack(pady=(0, 8))

        self.start_btn = ctk.CTkButton(
            ctrl_row,
            text="Start",
            width=96,
            height=32,
            corner_radius=8,
            fg_color=COLORS["tool_active"],
            hover_color=COLORS["tool_active_hover"],
            border_width=1,
            border_color=COLORS["cyan"],
            font=font_body(bold=True),
            command=self._on_start_pause,
        )
        self.start_btn.pack(side="left", padx=5)

        ctk.CTkButton(
            ctrl_row,
            text="Reset",
            width=76,
            height=32,
            corner_radius=8,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            command=self.controller.reset,
        ).pack(side="left", padx=5)

        self.count_lbl = ctk.CTkLabel(
            self,
            text="Today: 0",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.count_lbl.pack(pady=(0, 8))

        self.controller.add_listener(self.refresh)
        self.refresh()

    def _update_bar_only(self) -> None:
        """Update ONLY the progress-fill mask coordinates (no widget reconfigures)."""
        p = self.controller.progress
        fill_x = p * self._BAR_W
        self.bar_canvas.coords(self._mask_id, fill_x, 0, self._BAR_W + 2, self._BAR_H + 2)

    def _anim_tick(self) -> None:
        self._anim_after_id = None
        if self._closing or not self.winfo_exists():
            return
        self._update_bar_only()
        if self.controller.running:
            self._anim_after_id = self.after(_ANIM_INTERVAL_MS, self._anim_tick)

    def _ensure_anim_loop(self) -> None:
        if self.controller.running and self._anim_after_id is None and not self._closing:
            self._anim_after_id = self.after(_ANIM_INTERVAL_MS, self._anim_tick)
        elif not self.controller.running and self._anim_after_id is not None:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def refresh(self) -> None:
        if self._closing or not self.winfo_exists():
            return
        c = self.controller

        # Update study-time pills only when selection or running state changes
        if c.work_minutes != self._last_work_min or c.running != self._last_running:
            state = "disabled" if c.running else "normal"
            for mins, btn in self._study_btns.items():
                active = mins == c.work_minutes
                btn.configure(
                    state=state,
                    fg_color=COLORS["accent"] if active else COLORS["surface"],
                    hover_color=COLORS["accent_hover"] if active else COLORS["btn_hover"],
                    text_color=COLORS["text_primary"] if active else COLORS["text_secondary"],
                )
            self._last_work_min = c.work_minutes

        # Update start/pause button & cycle widgets only when running/cycles change
        if c.running != self._last_running:
            self.start_btn.configure(text="Pause" if c.running else "Start")
            state = "disabled" if c.running else "normal"
            self.cycle_entry.configure(state=state)
            self.cycle_minus.configure(state=state)
            self.cycle_plus.configure(state=state)
            self._last_running = c.running

        if c.target_cycles != self._last_cycles:
            prev_state = self.cycle_entry.cget("state")
            self.cycle_entry.configure(state="normal")
            self.cycle_entry.delete(0, "end")
            self.cycle_entry.insert(0, str(c.target_cycles))
            self.cycle_entry.configure(state=prev_state)
            self._last_cycles = c.target_cycles

        # Update mode label only when mode changes
        if c.mode != self._last_mode:
            mode_text = "BREAK" if c.mode == "break" else "FOCUS"
            mode_col = COLORS["pink"] if c.mode == "break" else COLORS["cyan"]
            self._mode_lbl.configure(text=mode_text, text_color=mode_col)
            self._last_mode = c.mode

        # Update time readout only when the displayed second changes
        t_str = c.formatted_time
        if t_str != self._last_time_str:
            self._time_lbl.configure(text=t_str)
            self._last_time_str = t_str

        # Update cycle/today counter only when text changes
        cnt_str = f"{c.cycle_text}  ·  Today: {c.completed_today}"
        if cnt_str != self._last_count_str:
            self.count_lbl.configure(text=cnt_str)
            self._last_count_str = cnt_str

        self._update_bar_only()
        self._ensure_anim_loop()

    def _commit_cycle_entry(self, _event=None) -> None:
        raw = self.cycle_entry.get().strip()
        try:
            n = int(raw)
        except ValueError:
            n = 1
        self.controller.set_target_cycles(n)

    def _bump_cycles(self, delta: int) -> None:
        self.controller.set_target_cycles(self.controller.target_cycles + delta)

    def _on_start_pause(self) -> None:
        if not self.controller.running:
            self._commit_cycle_entry()
        self.controller.toggle_start_pause()

    def destroy(self) -> None:
        self._closing = True
        if self._anim_after_id is not None:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None
        try:
            self.controller.remove_listener(self.refresh)
        except Exception:
            pass
        super().destroy()
