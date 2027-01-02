"""Visible PDF area screenshot capture with 3-second countdown overlay."""

from __future__ import annotations

import ctypes
import io
import logging
import sys
from typing import Callable, Optional, Tuple

import customtkinter as ctk
from PIL import ImageGrab

logger = logging.getLogger("pdf_studio.screenshot")


def _virtual_screen_bounds() -> Optional[Tuple[int, int, int, int]]:
    """Return (left, top, right, bottom) of the combined virtual screen on Windows."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        vh = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if vw > 0 and vh > 0:
            return (vx, vy, vx + vw, vy + vh)
    except Exception:
        pass
    return None


def _active_reader_canvas(parent: ctk.CTkBaseClass):
    """Return the active ReaderPanel's canvas if available, else None."""
    split_view = getattr(parent, "split_view", None)
    if split_view is not None:
        panel = getattr(split_view, "active_panel", None)
        if panel is not None:
            canvas = getattr(panel, "canvas", None)
            if canvas is not None:
                return canvas
    return None


def capture_screenshot_with_countdown(
    parent: ctk.CTkBaseClass,
    on_captured: Callable[[bytes], None],
    on_error: Callable[[str], None],
    seconds: int = 3,
) -> None:
    """Display a floating countdown overlay, then capture the active PDF canvas via PIL.ImageGrab."""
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
            try:
                parent.update()
            except Exception:
                pass
            parent.after(120, perform_capture)

    def perform_capture() -> None:
        try:
            try:
                if parent.state() == "iconic":
                    logger.warning("Screenshot skipped: window is minimized")
                    return
            except Exception:
                pass

            target = _active_reader_canvas(parent) or parent
            if not target.winfo_exists():
                logger.warning("Screenshot skipped: target canvas no longer exists")
                return

            cw = int(target.winfo_width())
            ch = int(target.winfo_height())
            if cw <= 0 or ch <= 0:
                logger.warning("Screenshot skipped: target canvas has zero size (%dx%d)", cw, ch)
                return

            left = int(target.winfo_rootx())
            top = int(target.winfo_rooty())
            right = left + cw
            bottom = top + ch

            vbounds = _virtual_screen_bounds()
            if vbounds is not None:
                vx0, vy0, vx1, vy1 = vbounds
                left = max(vx0, left)
                top = max(vy0, top)
                right = min(vx1, right)
                bottom = min(vy1, bottom)
            if right <= left or bottom <= top:
                logger.warning(
                    "Screenshot skipped: clamped bbox is empty (%d, %d, %d, %d)",
                    left,
                    top,
                    right,
                    bottom,
                )
                return

            img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            on_captured(buf.getvalue())
        except Exception as exc:
            logger.exception("Screenshot capture failed")
            on_error(f"Failed to capture screenshot: {exc}")

    overlay.after(1000, tick)
