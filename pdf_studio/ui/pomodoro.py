"""Collapsible Pomodoro timer widget with circular progress ring and pygame alarm."""

from __future__ import annotations

import logging
import os
import threading
import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from db.storage import StorageManager
from ui.themes import COLORS, font_body, font_heading, font_label

logger = logging.getLogger("pdf_studio.pomodoro")


class PomodoroController:
    """Manages Pomodoro timer state, intervals, today's completed count, and alarm sound."""

    def __init__(self, storage: StorageManager) -> None:
        self.storage = storage
        self.mode: str = "work"  # "work", "short_break", "long_break"
        self.running: bool = False
        self.completed_today: int = storage.get_today_pomodoro_count()
        self.total_seconds: int = self._duration_for_mode("work")
        self.remaining_seconds: int = self.total_seconds
        self._listeners: list[Callable[[], None]] = []
        self._mixer_ready: Optional[bool] = None

    def add_listener(self, cb: Callable[[], None]) -> None:
        self._listeners.append(cb)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    def _duration_for_mode(self, mode: str) -> int:
        settings = self.storage.get_settings()
        if mode == "short_break":
            return max(1, int(settings.get("pomodoro_short_min", 5))) * 60
        if mode == "long_break":
            return max(1, int(settings.get("pomodoro_long_min", 15))) * 60
        return max(1, int(settings.get("pomodoro_work_min", 25))) * 60

    def reload_intervals(self) -> None:
        if not self.running:
            self.total_seconds = self._duration_for_mode(self.mode)
            self.remaining_seconds = self.total_seconds
            self._notify()

    def set_mode(self, mode: str) -> None:
        self.running = False
        self.mode = mode
        self.total_seconds = self._duration_for_mode(mode)
        self.remaining_seconds = self.total_seconds
        self._notify()

    def toggle_start_pause(self) -> None:
        self.running = not self.running
        self._notify()

    def reset(self) -> None:
        self.running = False
        self.total_seconds = self._duration_for_mode(self.mode)
        self.remaining_seconds = self.total_seconds
        self._notify()

    def tick(self) -> Optional[str]:
        """Advance timer by 1 second. Returns finished mode name if session just ended."""
        if not self.running:
            return None
        if self.remaining_seconds > 0:
            self.remaining_seconds -= 1
            self._notify()
            return None

        # Session finished
        finished_mode = self.mode
        self.running = False
        self.storage.log_pomodoro_session(finished_mode, self.total_seconds)
        if finished_mode == "work":
            self.completed_today = self.storage.get_today_pomodoro_count()
            next_mode = "long_break" if (self.completed_today % 4 == 0) else "short_break"
        else:
            next_mode = "work"

        self.play_alarm()
        self.mode = next_mode
        self.total_seconds = self._duration_for_mode(next_mode)
        self.remaining_seconds = self.total_seconds
        self._notify()
        return finished_mode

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
            height=280,
        )
        self.pack_propagate(False)
        self.controller = controller
        self.on_close = on_close
        self._ring_img: Optional[ImageTk.PhotoImage] = None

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
            text="✕",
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
        for key, label in [("work", "Work"), ("short_break", "Short"), ("long_break", "Long")]:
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

        # Circular progress ring canvas
        self.ring_canvas = tk.Canvas(
            self,
            width=126,
            height=126,
            bg=COLORS["panel"],
            highlightthickness=0,
        )
        self.ring_canvas.pack(pady=4)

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
            command=self.controller.toggle_start_pause,
        )
        self.start_btn.pack(side="left", padx=4)

        ctk.CTkButton(
            ctrl_row,
            text="Reset",
            width=70,
            height=30,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            command=self.controller.reset,
        ).pack(side="left", padx=4)

        self.count_lbl = ctk.CTkLabel(
            self,
            text="",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.count_lbl.pack(pady=(0, 8))

        self.controller.add_listener(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        if not self.winfo_exists():
            return
        for key, btn in self._mode_btns.items():
            active = key == self.controller.mode
            btn.configure(
                fg_color=COLORS["accent"] if active else COLORS["surface"],
                hover_color=COLORS["accent_hover"] if active else COLORS["btn_hover"],
                text_color=COLORS["text_primary"] if active else COLORS["text_secondary"],
            )

        self.start_btn.configure(text="Pause" if self.controller.running else "Start")
        self.count_lbl.configure(
            text=f"Completed today: {self.controller.completed_today} session(s)"
        )
        self._draw_ring()

    def _draw_ring(self) -> None:
        # 2x supersampled anti-aliased ring rendered with Pillow
        size = 126
        scale = 2
        s = size * scale
        img = Image.new("RGBA", (s, s), (22, 33, 62, 255))
        draw = ImageDraw.Draw(img)
        pad = 16
        bbox = [pad, pad, s - pad, s - pad]
        draw.arc(bbox, start=0, end=360, fill=(38, 51, 84, 255), width=14)

        prog = max(0.0, min(1.0, self.controller.progress))
        if prog > 0.001:
            end_angle = -90 + (360 * prog)
            ring_color = (
                (233, 69, 96, 255)
                if self.controller.mode == "work"
                else (76, 175, 80, 255)
            )
            draw.arc(bbox, start=-90, end=end_angle, fill=ring_color, width=14)

        small = img.resize((size, size), Image.Resampling.LANCZOS)
        self._ring_img = ImageTk.PhotoImage(small)
        self.ring_canvas.delete("all")
        self.ring_canvas.create_image(size // 2, size // 2, image=self._ring_img)
        self.ring_canvas.create_text(
            size // 2,
            size // 2 - 4,
            text=self.controller.formatted_time,
            fill=COLORS["text_primary"],
            font=font_heading(bold=True),
        )
        mode_text = {
            "work": "FOCUS",
            "short_break": "SHORT BREAK",
            "long_break": "LONG BREAK",
        }.get(self.controller.mode, "FOCUS")
        self.ring_canvas.create_text(
            size // 2,
            size // 2 + 18,
            text=mode_text,
            fill=COLORS["text_secondary"],
            font=("Segoe UI", 9, "bold"),
        )
