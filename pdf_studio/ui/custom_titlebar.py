"""Windows native frameless title-bar subclass using ctypes (no overrideredirect).

Zero Tkinter/Tcl calls are made inside the WNDPROC callback to prevent re-entrancy
deadlocks and crashes during WM_NCHITTEST / drag / double-click.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import sys
import tkinter as tk
from typing import Callable, Optional

from ui.themes import COLORS

logger = logging.getLogger("pdf_studio.custom_titlebar")

_GWL_STYLE = -16
_GWLP_WNDPROC = -4
_GA_ROOT = 2

_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000

_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_WM_NCLBUTTONDOWN = 0x00A1
_SW_MAXIMIZE = 3
_SW_RESTORE = 9

_HTCLIENT = 1
_HTCAPTION = 2
_HTMAXBUTTON = 9
_HTLEFT = 10
_HTRIGHT = 11
_HTTOP = 12
_HTTOPLEFT = 13
_HTTOPRIGHT = 14
_HTBOTTOM = 15
_HTBOTTOMLEFT = 16
_HTBOTTOMRIGHT = 17

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_FLAGS = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED

_MONITOR_DEFAULTTONEAREST = 2

_warned = False


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wt.DWORD),
    ]


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", _RECT * 3), ("lppos", ctypes.c_void_p)]


if sys.platform == "win32":
    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
else:
    _WNDPROC = None


class CustomTitlebar:
    """Subclasses a Tk/CTk top-level HWND to merge tabs into the title bar safely."""

    def __init__(
        self,
        window: tk.Misc,
        titlebar_widget: tk.Misc,
        max_btn_widget: Optional[tk.Misc] = None,
        border_px: int = 6,
    ) -> None:
        self._window = window
        self._bar = titlebar_widget
        self._max_btn = max_btn_widget
        self._border_px = border_px
        self._hwnd: Optional[int] = None
        self._old_wndproc = None
        self._new_wndproc = None
        self._hooked = False
        # Plain integer cache updated from Tk thread (never read via Tk inside WNDPROC)
        self._bar_h: int = 38
        self._max_rect: tuple[int, int, int, int] = (0, 0, 0, 0)

    def install(self) -> bool:
        global _warned
        if sys.platform != "win32" or _WNDPROC is None:
            return False
        try:
            user32 = ctypes.windll.user32
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.CallWindowProcW.restype = ctypes.c_ssize_t
            user32.CallWindowProcW.argtypes = [
                ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM
            ]

            self._window.update_idletasks()
            wid = self._window.winfo_id()
            hwnd = user32.GetAncestor(wid, _GA_ROOT) or user32.GetParent(wid) or wid
            if not hwnd:
                return False

            style = user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
            user32.SetWindowLongPtrW(
                hwnd, _GWL_STYLE, style | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX
            )

            self._hwnd = hwnd
            self._update_metrics()
            self._bar.bind("<Configure>", lambda _e: self._update_metrics(), add="+")
            if self._max_btn is not None:
                self._max_btn.bind("<Configure>", lambda _e: self._update_metrics(), add="+")

            self._old_wndproc = user32.GetWindowLongPtrW(hwnd, _GWLP_WNDPROC)
            self._new_wndproc = _WNDPROC(self._wnd_proc)
            user32.SetWindowLongPtrW(
                hwnd, _GWLP_WNDPROC, ctypes.cast(self._new_wndproc, ctypes.c_void_p).value
            )
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, _SWP_FLAGS)
            self._hooked = True
            logger.info("CustomTitlebar installed hwnd=0x%x border=%dpx", hwnd, self._border_px)
            return True
        except Exception as exc:
            if not _warned:
                _warned = True
                logger.warning("CustomTitlebar install failed; falling back to native title bar: %s", exc)
            return False

    def _update_metrics(self) -> None:
        try:
            if self._bar.winfo_exists():
                h = self._bar.winfo_height()
                if h > 0:
                    self._bar_h = h
            if self._max_btn is not None and self._max_btn.winfo_exists():
                mx = self._max_btn.winfo_rootx()
                my = self._max_btn.winfo_rooty()
                mw = self._max_btn.winfo_width()
                mh = self._max_btn.winfo_height()
                self._max_rect = (mx, my, mx + mw, my + mh)
        except Exception:
            pass

    def begin_drag(self, _event=None) -> str:
        """Start native Windows dragging using PostMessageW (safe from Tk event handlers)."""
        if not self._hwnd:
            return "break"
        try:
            user32 = ctypes.windll.user32
            user32.ReleaseCapture()
            user32.PostMessageW(self._hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)
        except Exception as exc:
            logger.debug("begin_drag failed: %s", exc)
        return "break"

    def toggle_maximize(self, _event=None) -> str:
        """Toggle maximize/restore via native ShowWindow."""
        if not self._hwnd:
            return "break"
        try:
            user32 = ctypes.windll.user32
            cmd = _SW_RESTORE if user32.IsZoomed(self._hwnd) else _SW_MAXIMIZE
            user32.ShowWindow(self._hwnd, cmd)
        except Exception as exc:
            logger.debug("toggle_maximize failed: %s", exc)
        return "break"

    def bind_drag(self, widget: tk.Misc) -> None:
        """Bind native drag & double-click maximize/restore to an empty titlebar widget."""
        widget.bind("<ButtonPress-1>", self.begin_drag, add="+")
        widget.bind("<Double-Button-1>", self.toggle_maximize, add="+")

    def unhook(self) -> None:
        if not self._hooked or self._hwnd is None or self._old_wndproc is None:
            return
        try:
            ctypes.windll.user32.SetWindowLongPtrW(self._hwnd, _GWLP_WNDPROC, self._old_wndproc)
        except Exception:
            pass
        self._hooked = False

    def _hit_test(self, hwnd: int, lparam: int) -> Optional[int]:
        user32 = ctypes.windll.user32
        sx = ctypes.c_short(lparam & 0xFFFF).value
        sy = ctypes.c_short((lparam >> 16) & 0xFFFF).value

        rc = _RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rc))
        maximized = bool(user32.IsZoomed(hwnd))
        b = self._border_px

        if not maximized:
            left = sx < rc.left + b
            right = sx >= rc.right - b
            top = sy < rc.top + b
            bottom = sy >= rc.bottom - b
            if top and left:
                return _HTTOPLEFT
            if top and right:
                return _HTTOPRIGHT
            if bottom and left:
                return _HTBOTTOMLEFT
            if bottom and right:
                return _HTBOTTOMRIGHT
            if left:
                return _HTLEFT
            if right:
                return _HTRIGHT
            if top:
                return _HTTOP
            if bottom:
                return _HTBOTTOM

        mx0, my0, mx1, my1 = self._max_rect
        if mx1 > mx0 and mx0 <= sx < mx1 and my0 <= sy < my1:
            return _HTMAXBUTTON

        return None

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        user32 = ctypes.windll.user32
        if msg == _WM_NCCALCSIZE and wparam:
            if user32.IsZoomed(hwnd):
                params = ctypes.cast(lparam, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
                hmon = user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    params.rgrc[0] = mi.rcWork
            return 0

        if msg == _WM_NCHITTEST:
            ht = self._hit_test(hwnd, lparam)
            if ht is not None:
                return ht

        return user32.CallWindowProcW(self._old_wndproc, hwnd, msg, wparam, lparam)


class CaptionButtons(tk.Frame):
    """Crisp Windows 10/11-style dark caption buttons (Segoe MDL2 Assets with fallback)."""

    def __init__(
        self,
        master: tk.Misc,
        on_minimize: Callable[[], None],
        on_toggle_max: Callable[[], None],
        on_close: Callable[[], None],
    ) -> None:
        super().__init__(master, bg=COLORS["bg"], highlightthickness=0, bd=0)

        self._use_mdl2 = sys.platform == "win32"
        self._g_min = "\uE921" if self._use_mdl2 else "─"
        self._g_max = "\uE922" if self._use_mdl2 else "□"
        self._g_res = "\uE923" if self._use_mdl2 else "❐"
        self._g_cls = "\uE8BB" if self._use_mdl2 else "✕"
        btn_font = ("Segoe MDL2 Assets", 9) if self._use_mdl2 else ("Segoe UI", 10)

        self.min_btn = tk.Label(
            self, text=self._g_min, width=6, bg=COLORS["bg"], fg=COLORS["text_primary"],
            font=btn_font, cursor="arrow", anchor="center",
        )
        self.min_btn.pack(side="left", fill="y")
        self.min_btn.bind("<Button-1>", lambda _e: on_minimize())
        self.min_btn.bind("<Enter>", lambda _e: self.min_btn.configure(bg="#2d2d44"))
        self.min_btn.bind("<Leave>", lambda _e: self.min_btn.configure(bg=COLORS["bg"]))

        self.max_btn = tk.Label(
            self, text=self._g_max, width=6, bg=COLORS["bg"], fg=COLORS["text_primary"],
            font=btn_font, cursor="arrow", anchor="center",
        )
        self.max_btn.pack(side="left", fill="y")
        self.max_btn.bind("<Button-1>", lambda _e: on_toggle_max())
        self.max_btn.bind("<Enter>", lambda _e: self.max_btn.configure(bg="#2d2d44"))
        self.max_btn.bind("<Leave>", lambda _e: self.max_btn.configure(bg=COLORS["bg"]))

        self.close_btn = tk.Label(
            self, text=self._g_cls, width=6, bg=COLORS["bg"], fg=COLORS["text_primary"],
            font=btn_font, cursor="arrow", anchor="center",
        )
        self.close_btn.pack(side="left", fill="y")
        self.close_btn.bind("<Button-1>", lambda _e: on_close())
        self.close_btn.bind("<Enter>", lambda _e: self.close_btn.configure(bg="#e81123", fg="#ffffff"))
        self.close_btn.bind("<Leave>", lambda _e: self.close_btn.configure(bg=COLORS["bg"], fg=COLORS["text_primary"]))

    def update_max_icon(self, maximized: bool) -> None:
        self.max_btn.configure(text=self._g_res if maximized else self._g_max)
