"""Theme palette, typography, tooltips, and custom cursor resolver for PDF Studio."""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
import tkinter as tk
import tkinter.font as tkfont
from typing import Dict, Optional, Tuple

import customtkinter as ctk

logger = logging.getLogger("pdf_studio.themes")
DEFAULT_ZOOM = 1.0
_CURSOR_SPEC_CACHE: Dict[str, Optional[str]] = {}
_BAD_CURSORS: set[str] = set()

COLORS: Dict[str, str] = {
    "bg": "#141724",
    "panel": "#181c2c",
    "surface": "#20253a",
    "accent": "#163f6b",
    "accent_hover": "#1d528a",
    "highlight": "#e94560",
    "highlight_hover": "#ff5a75",
    "text_primary": "#eceff4",
    "text_secondary": "#9aa3b8",
    "text_disabled": "#5a6278",
    "border": "#2a314a",
    "divider": "#252b42",
    "success": "#4caf50",
    "warning": "#ffb74d",
    "danger": "#ef5350",
    "btn_hover": "#27304b",
    "btn_disabled": "#1b2135",
    "cyan": "#00E5FF",
    "cyan_dim": "#0A8FA3",
    "pink": "#FF2E88",
    "bar_track": "#0f1220",
    "tool_active": "#1f3a54",
    "tool_active_hover": "#274868",
    "tool_active_border": "#5aa9d6",
    "blue": "#2979FF",
    "violet": "#7C4DFF",
    "glow": "#0B2A3A",
    "surface_hi": "#272e47",
}

_FONT_FAMILY_CACHE: Optional[str] = None
_CURSOR_DIR_CACHE: Optional[str] = None


def get_primary_font() -> str:
    """Return 'Inter' if installed, else 'Segoe UI'."""
    global _FONT_FAMILY_CACHE
    if _FONT_FAMILY_CACHE is not None:
        return _FONT_FAMILY_CACHE
    if tk._default_root is None:
        return "Segoe UI"
    try:
        families = set(tkfont.families())
        _FONT_FAMILY_CACHE = "Inter" if "Inter" in families else "Segoe UI"
    except Exception:
        _FONT_FAMILY_CACHE = "Segoe UI"
    return _FONT_FAMILY_CACHE


def font_body(bold: bool = False) -> Tuple[str, int, str] | Tuple[str, int]:
    fam = get_primary_font()
    return (fam, 11, "bold") if bold else (fam, 11)


def font_label(bold: bool = False) -> Tuple[str, int, str] | Tuple[str, int]:
    fam = get_primary_font()
    return (fam, 13, "bold") if bold else (fam, 13)


def font_heading(bold: bool = True) -> Tuple[str, int, str] | Tuple[str, int]:
    fam = get_primary_font()
    return (fam, 16, "bold") if bold else (fam, 16)


def _get_spaceless_cursor_path(cur_filename: str) -> Optional[str]:
    """Return a Tcl-safe cursor spec '@path' with no spaces, copying to temp if needed."""
    if sys.platform != "win32":
        return None
    try:
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = os.path.join(base_dir, "assets", "icons", cur_filename)
        if not os.path.isfile(src):
            return None

        tmp_dir = os.path.join(tempfile.gettempdir(), "pdf_studio_cursors")
        os.makedirs(tmp_dir, exist_ok=True)
        dst = os.path.join(tmp_dir, cur_filename)
        if not os.path.exists(dst) or os.path.getmtime(src) > os.path.getmtime(dst):
            shutil.copy2(src, dst)

        dst_posix = os.path.abspath(dst).replace("\\", "/")
        if " " not in dst_posix:
            return f"@{dst_posix}"
        return None
    except Exception as exc:
        logger.info("Custom cursor %s unavailable: %s", cur_filename, exc)
        return None


def resolve_tool_cursor(tool_name: str, canvas: Optional[tk.Canvas] = None) -> str:
    """Resolve safe Tk cursor spec for a tool ('pen', 'highlighter', 'eraser', 'text', 'shape', etc.)."""
    builtin_fallbacks = {
        "arrow": "arrow",
        "pan": "arrow",
        "select": "xterm",
        "text": "xterm",
        "shape": "crosshair",
        "sticky": "hand2",
        "image": "hand2",
        "pen": "pencil",
        "highlighter": "spraycan",
        "eraser": "dotbox",
    }
    cur_file_map = {
        "pen": "pen.cur",
        "highlighter": "highlighter.cur",
        "eraser": "eraser.cur",
    }

    if tool_name in cur_file_map and tool_name not in _BAD_CURSORS:
        if tool_name not in _CURSOR_SPEC_CACHE:
            _CURSOR_SPEC_CACHE[tool_name] = _get_spaceless_cursor_path(cur_file_map[tool_name])
        spec = _CURSOR_SPEC_CACHE[tool_name]
        if spec:
            if canvas is not None:
                try:
                    canvas.configure(cursor=spec)
                    return spec
                except tk.TclError as exc:
                    _BAD_CURSORS.add(tool_name)
                    logger.info("Custom cursor '%s' rejected by Tk (%s); using fallback.", tool_name, exc)
            else:
                return spec

    return builtin_fallbacks.get(tool_name, "arrow")


def get_dpi_scale(widget: Optional[tk.Misc] = None) -> float:
    """Return DPI scale factor (>= 1.0) for a Tk widget."""
    if widget is None:
        return 1.0
    try:
        return max(1.0, float(widget.winfo_fpixels("1i")) / 96.0)
    except Exception:
        return 1.0


def apply_global_theme() -> None:
    """Apply global CustomTkinter dark appearance mode."""
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")


class CTkTooltip:
    """Lightweight hover tooltip for any CTk or Tk widget."""

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 420) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: Optional[str] = None
        self._tip: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def set_text(self, text: str) -> None:
        self.text = text

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self) -> None:
        if self._tip is not None or not self.text:
            return
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + self.widget.winfo_width() // 2
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            tip.wm_attributes("-topmost", True)
            tip.configure(bg=COLORS["border"])
            lbl = tk.Label(
                tip,
                text=self.text,
                bg=COLORS["panel"],
                fg=COLORS["text_primary"],
                font=font_body(),
                padx=8,
                pady=4,
            )
            lbl.pack(padx=1, pady=1)
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except Exception:
            self._tip = None

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None
