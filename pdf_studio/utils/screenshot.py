"""Full-screen screenshot capture with 3-second countdown overlay."""

from __future__ import annotations

import io
import logging
from typing import Callable

import customtkinter as ctk

logger = logging.getLogger("pdf_studio.screenshot")


def capture_screenshot_with_countdown(
    parent: ctk.CTkBaseClass,
    on_captured: Callable[[bytes], None],
    on_error: Callable[[str], None],
    seconds: int = 3,
) -> None:
    """Display a floating 3-second countdown overlay, then capture screen via pyautogui."""
    overlay = ctk.CTkToplevel(parent)
    overlay.overrideredirect(True)
    overlay.attributes("-topmost", True)
    try:
        overlay.attributes("-alpha", 0.90)
    except Exception:
        pass

    w, h = 240, 120
    sw = overlay.winfo_screenwidth()
    sh = overlay.winfo_screenheight()
    overlay.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
    overlay.configure(fg_color="#16213e")

    frame = ctk.CTkFrame(
        overlay,
        fg_color="#16213e",
        border_width=2,
        border_color="#e94560",
        corner_radius=14,
    )
    frame.pack(fill="both", expand=True, padx=2, pady=2)

    title_lbl = ctk.CTkLabel(
        frame,
        text="Screenshot in...",
        font=("Segoe UI", 13),
        text_color="#a0a0b0",
    )
    title_lbl.pack(pady=(16, 2))

    count_lbl = ctk.CTkLabel(
        frame,
        text=str(seconds),
        font=("Segoe UI", 38, "bold"),
        text_color="#e94560",
    )
    count_lbl.pack(pady=(0, 12))

    remaining = [seconds]

    def tick() -> None:
        if remaining[0] > 1:
            remaining[0] -= 1
            count_lbl.configure(text=str(remaining[0]))
            overlay.after(1000, tick)
        else:
            overlay.destroy()
            parent.after(180, perform_capture)

    def perform_capture() -> None:
        try:
            import pyautogui

            img = pyautogui.screenshot()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            on_captured(buf.getvalue())
        except Exception as exc:
            logger.exception("Screenshot capture failed")
            on_error(f"Failed to capture screenshot: {exc}")

    overlay.after(1000, tick)
