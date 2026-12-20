"""Windows browser-style custom window frame (WM_NCCALCSIZE subclassing).

Pure ctypes + tkinter module; imports nothing from ui/core/db/utils.
On non-Windows platforms, or when BATREADER_NATIVE_TITLEBAR=1, attach() is a
safe no-op returning False so the caller keeps the native title bar.

Known limitation: Windows 11 snap-layouts flyout on hovering the maximize
button is not supported (requires HTMAXBUTTON hit-testing).
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes as wt
import json
import logging
import os
import sys
import tkinter as tk
from tkinter import font as tkfont
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Win32 constants
# ---------------------------------------------------------------------------
_GA_ROOT = 2
_GWLP_WNDPROC = -4

_WM_DESTROY = 0x0002
_WM_NCCALCSIZE = 0x0083
_WM_NCLBUTTONDOWN = 0x00A1
_WM_SYSCOMMAND = 0x0112
_WM_CLOSE = 0x0010

_HTCAPTION = 2
_HTTOP = 12
_HTTOPLEFT = 13
_HTTOPRIGHT = 14

_SW_MINIMIZE = 6
_SW_MAXIMIZE = 3
_SW_RESTORE = 9

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_FLAGS = (
    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED
)

_SM_CYFRAME = 33
_SM_CXFRAME = 32
_SM_CXPADDEDBORDER = 92

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19
_DWMWA_BORDER_COLOR = 34

_TPM_RETURNCMD = 0x0100
_TPM_LEFTALIGN = 0x0000
_TPM_RIGHTBUTTON = 0x0002

_MONITOR_DEFAULTTONEAREST = 2

_KILL_SWITCH_ENV = "BATREADER_NATIVE_TITLEBAR"

# Keep live WNDPROC callbacks pinned by hwnd until detach completes.
_ACTIVE_HOOKS: Dict[int, Any] = {}

# Correct pointer-sized Win32 types
_LRESULT = ctypes.c_ssize_t
_WPARAM = ctypes.c_size_t
_LPARAM = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wt.HWND, wt.UINT, _WPARAM, _LPARAM)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", _RECT * 3), ("lppos", ctypes.c_void_p)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wt.DWORD),
    ]


def _hex_to_colorref(color_hex: str) -> Optional[int]:
    """Convert '#RRGGBB' to Windows COLORREF (0x00BBGGRR)."""
    try:
        h = color_hex.strip().lstrip("#")
        if len(h) != 6:
            return None
        r = int(h[0:2], 16)
        g = int(h[2:4], 16)
        b = int(h[4:6], 16)
        return (b << 16) | (g << 8) | r
    except Exception:
        return None


def _darken_hex(color_hex: str, factor: float = 0.80) -> str:
    """Return a slightly darker '#rrggbb' for pressed button state."""
    try:
        h = color_hex.strip().lstrip("#")
        if len(h) != 6:
            return color_hex
        r = max(0, min(255, int(int(h[0:2], 16) * factor)))
        g = max(0, min(255, int(int(h[2:4], 16) * factor)))
        b = max(0, min(255, int(int(h[4:6], 16) * factor)))
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return color_hex


def _configure_win32_apis() -> Tuple[Any, Any]:
    """Bind argtypes/restype on user32 and dwmapi once per call safely."""
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi

    user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user32.GetAncestor.restype = wt.HWND

    user32.GetParent.argtypes = [wt.HWND]
    user32.GetParent.restype = wt.HWND

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        set_wl = user32.SetWindowLongPtrW
    else:
        set_wl = user32.SetWindowLongW
    set_wl.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
    set_wl.restype = ctypes.c_void_p

    user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p,
        wt.HWND,
        wt.UINT,
        _WPARAM,
        _LPARAM,
    ]
    user32.CallWindowProcW.restype = _LRESULT

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, _WPARAM, _LPARAM]
    user32.DefWindowProcW.restype = _LRESULT

    user32.ReleaseCapture.argtypes = []
    user32.ReleaseCapture.restype = wt.BOOL

    user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, _WPARAM, _LPARAM]
    user32.SendMessageW.restype = _LRESULT

    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, _WPARAM, _LPARAM]
    user32.PostMessageW.restype = wt.BOOL

    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL

    user32.IsZoomed.argtypes = [wt.HWND]
    user32.IsZoomed.restype = wt.BOOL

    user32.IsWindow.argtypes = [wt.HWND]
    user32.IsWindow.restype = wt.BOOL

    user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(_RECT)]
    user32.GetClientRect.restype = wt.BOOL

    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = wt.BOOL

    user32.SetWindowPos.argtypes = [
        wt.HWND,
        wt.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.UINT,
    ]
    user32.SetWindowPos.restype = wt.BOOL

    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = [wt.HWND]
        user32.GetDpiForWindow.restype = wt.UINT

    if hasattr(user32, "GetSystemMetricsForDpi"):
        user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wt.UINT]
        user32.GetSystemMetricsForDpi.restype = ctypes.c_int

    user32.GetSystemMenu.argtypes = [wt.HWND, wt.BOOL]
    user32.GetSystemMenu.restype = wt.HMENU

    user32.TrackPopupMenu.argtypes = [
        wt.HMENU,
        wt.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.HWND,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wt.INT

    user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    user32.GetCursorPos.restype = wt.BOOL

    user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user32.MonitorFromWindow.restype = wt.HMONITOR

    user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = wt.BOOL

    dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wt.HWND, ctypes.POINTER(_MARGINS)]
    dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long

    dwmapi.DwmSetWindowAttribute.argtypes = [
        wt.HWND,
        wt.DWORD,
        ctypes.c_void_p,
        wt.DWORD,
    ]
    dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

    return user32, dwmapi


def get_window_dpi(hwnd: int) -> int:
    """Return DPI for hwnd (defaults to 96 off-Windows or if unavailable)."""
    if sys.platform != "win32" or not hwnd:
        return 96
    try:
        user32, _ = _configure_win32_apis()
        if hasattr(user32, "GetDpiForWindow"):
            dpi = int(user32.GetDpiForWindow(hwnd))
            if dpi > 0:
                return dpi
    except Exception:
        pass
    return 96


def dpi_scale_for_hwnd(hwnd: int) -> float:
    """Return scale factor relative to 96 DPI (e.g. 1.0, 1.25, 1.5)."""
    return max(1.0, get_window_dpi(hwnd) / 96.0)


def scale_px(logical_px: float, hwnd: int = 0) -> int:
    """Scale a logical pixel count by the window DPI."""
    return max(1, int(round(logical_px * dpi_scale_for_hwnd(hwnd))))


def get_top_resize_thickness(hwnd: int) -> int:
    """Return OS resize-frame + padded border height in physical px."""
    if sys.platform != "win32" or not hwnd:
        return 0
    try:
        user32, _ = _configure_win32_apis()
        dpi = get_window_dpi(hwnd)
        if hasattr(user32, "GetSystemMetricsForDpi"):
            cy = int(user32.GetSystemMetricsForDpi(_SM_CYFRAME, dpi))
            pad = int(user32.GetSystemMetricsForDpi(_SM_CXPADDEDBORDER, dpi))
        else:
            cy = int(user32.GetSystemMetrics(_SM_CYFRAME))
            pad = int(user32.GetSystemMetrics(_SM_CXPADDEDBORDER))
        return max(0, cy + pad)
    except Exception:
        return 0


def _get_root_hwnd(window: Any, user32: Any) -> int:
    wid = window.winfo_id()
    hwnd = user32.GetAncestor(wid, _GA_ROOT)
    if not hwnd:
        hwnd = user32.GetParent(wid) or wid
    return int(hwnd)


def _apply_dwm_attributes(
    hwnd: int,
    user32: Any,
    dwmapi: Any,
    border_color: Optional[str] = None,
) -> None:
    """Apply dark immersive mode, optional Win11 border color, and 1 px top shadow margin."""
    try:
        dark = ctypes.c_int(1)
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark),
            ctypes.sizeof(dark),
        )
        if hr != 0:
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                _DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1,
                ctypes.byref(dark),
                ctypes.sizeof(dark),
            )
    except Exception:
        pass

    if border_color:
        cref = _hex_to_colorref(border_color)
        if cref is not None:
            try:
                val = ctypes.c_uint32(cref)
                dwmapi.DwmSetWindowAttribute(
                    hwnd,
                    _DWMWA_BORDER_COLOR,
                    ctypes.byref(val),
                    ctypes.sizeof(val),
                )
            except Exception:
                pass

    try:
        margins = _MARGINS(0, 0, 1, 0)
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
    except Exception:
        pass


def _recompute_frame(hwnd: int, user32: Any) -> None:
    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, _SWP_FLAGS)


class CustomFrame:
    """Browser-style frameless controller keeping WS_OVERLAPPEDWINDOW native semantics."""

    def __init__(
        self,
        window: tk.Misc,
        drag_widgets: Optional[Sequence[tk.Widget]] = None,
        resize_grips: bool = True,
        on_state_change: Optional[Callable[[bool], None]] = None,
        border_color: Optional[str] = None,
        grip_bg: str = "#161622",
    ) -> None:
        self.window = window
        self._drag_widgets: List[tk.Widget] = list(drag_widgets or [])
        self._resize_grips_enabled = resize_grips
        self.on_state_change = on_state_change
        self.border_color = border_color
        self._grip_bg = grip_bg

        self._hwnd: int = 0
        self._orig_proc: Optional[int] = None
        self._wndproc_cb: Any = None
        self._attached: bool = False
        self._enabled: bool = True
        self._last_maximized: Optional[bool] = None
        self._cfg_after_id: Optional[str] = None
        self._cfg_bind_id: Optional[str] = None
        self._grips: List[tk.Frame] = []
        self._drag_bind_ids: List[Tuple[tk.Widget, str, str]] = []
        self.callback_error_count: int = 0
        self._user32: Any = None
        self._dwmapi: Any = None

    @property
    def is_attached(self) -> bool:
        return self._attached

    def get_hwnd(self) -> int:
        return self._hwnd

    def get_dpi(self) -> int:
        return get_window_dpi(self._hwnd)

    def get_dpi_scale(self) -> float:
        return dpi_scale_for_hwnd(self._hwnd)

    def get_top_frame_thickness(self) -> int:
        return get_top_resize_thickness(self._hwnd)

    def _subclass_hwnd(self, hwnd: int) -> bool:
        """Install the WNDPROC hook on hwnd (idempotent if already hooked)."""
        user32 = self._user32
        dwmapi = self._dwmapi
        if not hwnd or user32 is None or dwmapi is None:
            return False
        if self._hwnd == hwnd and self._orig_proc:
            return True

        # Clean up any previous live hook first
        if self._orig_proc and self._hwnd and self._hwnd != hwnd:
            self._restore_proc_only()

        set_wl = (
            user32.SetWindowLongPtrW
            if ctypes.sizeof(ctypes.c_void_p) == 8
            else user32.SetWindowLongW
        )

        controller = self

        def _wndproc(h: int, msg: int, wparam: int, lparam: int) -> int:
            orig = controller._orig_proc if h == controller._hwnd else None
            if not orig:
                return int(user32.DefWindowProcW(h, msg, wparam, lparam))
            try:
                if msg == _WM_DESTROY:
                    controller._restore_proc_only()
                    return int(user32.CallWindowProcW(orig, h, msg, wparam, lparam))

                if msg == _WM_NCCALCSIZE and wparam and controller._enabled:
                    params = ctypes.cast(
                        lparam, ctypes.POINTER(_NCCALCSIZE_PARAMS)
                    ).contents
                    orig_top = params.rgrc[0].top
                    user32.DefWindowProcW(h, msg, wparam, lparam)
                    if user32.IsZoomed(h):
                        params.rgrc[0].top = orig_top + get_top_resize_thickness(h)
                    else:
                        params.rgrc[0].top = orig_top
                    return 0
            except Exception:
                controller.callback_error_count += 1
                logger.exception("CustomFrame wndproc error on msg=0x%x", msg)
            return int(user32.CallWindowProcW(orig, h, msg, wparam, lparam))

        cb = _WNDPROC(_wndproc)
        cb_ptr = ctypes.cast(cb, ctypes.c_void_p)
        orig_proc = set_wl(hwnd, _GWLP_WNDPROC, cb_ptr)
        if not orig_proc:
            logger.warning("SetWindowLongPtrW returned NULL for hwnd=%s", hwnd)
            return False

        self._hwnd = hwnd
        self._orig_proc = int(orig_proc)
        self._wndproc_cb = cb
        _ACTIVE_HOOKS[hwnd] = cb
        return True

    def _ensure_live_hwnd(self) -> int:
        """Refresh self._hwnd if Tk recreated the top-level wrapper HWND."""
        if sys.platform != "win32" or self._user32 is None:
            return self._hwnd
        try:
            cur = _get_root_hwnd(self.window, self._user32)
            if cur and cur != self._hwnd:
                if self._attached and self._enabled:
                    self._subclass_hwnd(cur)
                else:
                    self._hwnd = cur
        except Exception:
            pass
        return self._hwnd

    def attach(self) -> bool:
        """Subclass the top-level window and remove the native caption.

        Returns False (no-op) on non-Windows, when BATREADER_NATIVE_TITLEBAR=1,
        or if anything fails during attachment.
        """
        if self._attached:
            return True
        if sys.platform != "win32":
            return False
        if os.environ.get(_KILL_SWITCH_ENV, "").strip() == "1":
            logger.info("CustomFrame disabled via %s=1", _KILL_SWITCH_ENV)
            return False

        try:
            self.window.update_idletasks()
            user32, dwmapi = _configure_win32_apis()
            self._user32 = user32
            self._dwmapi = dwmapi

            hwnd = _get_root_hwnd(self.window, user32)
            if not hwnd:
                return False
            if not self._subclass_hwnd(hwnd):
                return False

            self._attached = True
            self._enabled = True

            _apply_dwm_attributes(hwnd, user32, dwmapi, border_color=self.border_color)
            _recompute_frame(hwnd, user32)

            if self._resize_grips_enabled:
                self._create_resize_grips()
            for w in self._drag_widgets:
                self.bind_drag(w)

            self._cfg_bind_id = self.window.bind("<Configure>", self._on_configure, add="+")
            self._sync_max_state(force=True)
            return True
        except Exception:
            logger.exception("CustomFrame.attach failed; falling back to native title bar")
            self.detach()
            return False

    def _restore_proc_only(self) -> None:
        hwnd = self._hwnd
        orig = self._orig_proc
        if hwnd and orig and self._user32 is not None:
            try:
                if self._user32.IsWindow(hwnd):
                    set_wl = (
                        self._user32.SetWindowLongPtrW
                        if ctypes.sizeof(ctypes.c_void_p) == 8
                        else self._user32.SetWindowLongW
                    )
                    set_wl(hwnd, _GWLP_WNDPROC, ctypes.c_void_p(orig))
            except Exception:
                pass
        if hwnd:
            _ACTIVE_HOOKS.pop(hwnd, None)
        self._orig_proc = None
        self._wndproc_cb = None

    def detach(self) -> None:
        """Restore the original window procedure and native caption."""
        if self._cfg_after_id is not None:
            try:
                self.window.after_cancel(self._cfg_after_id)
            except Exception:
                pass
            self._cfg_after_id = None

        if self._cfg_bind_id is not None:
            try:
                self.window.unbind("<Configure>", self._cfg_bind_id)
            except Exception:
                pass
            self._cfg_bind_id = None

        self._unbind_drag_widgets()
        self._destroy_resize_grips()

        hwnd = self._hwnd
        user32 = self._user32
        was_attached = self._attached
        self._attached = False
        self._enabled = False

        self._restore_proc_only()

        if was_attached and hwnd and user32 is not None:
            try:
                if user32.IsWindow(hwnd):
                    _recompute_frame(hwnd, user32)
            except Exception:
                pass

    def set_enabled(self, enabled: bool) -> None:
        """Enable or bypass custom frame logic (used around fullscreen focus mode).

        Handles Tk on Windows destroying/recreating the top-level wrapper HWND
        across attributes('-fullscreen', ...) transitions.
        """
        self._enabled = bool(enabled)
        if not self._attached or self._user32 is None:
            return
        try:
            if self._enabled:
                self.window.update_idletasks()
                hwnd = _get_root_hwnd(self.window, self._user32)
                if hwnd:
                    self._subclass_hwnd(hwnd)
                    _apply_dwm_attributes(
                        hwnd, self._user32, self._dwmapi, border_color=self.border_color
                    )
                    _recompute_frame(hwnd, self._user32)
                self._sync_max_state(force=True)
            else:
                self._hide_resize_grips()
                self._restore_proc_only()
                hwnd = self._hwnd
                if hwnd and self._user32.IsWindow(hwnd):
                    _recompute_frame(hwnd, self._user32)
        except Exception:
            logger.exception("CustomFrame.set_enabled(%s) failed", enabled)

    def refresh_frame(self) -> None:
        """Re-issue SWP_FRAMECHANGED and re-apply DWM dark mode."""
        if not self._attached or self._user32 is None:
            return
        try:
            hwnd = self._ensure_live_hwnd()
            if hwnd and self._user32.IsWindow(hwnd):
                _apply_dwm_attributes(
                    hwnd, self._user32, self._dwmapi, border_color=self.border_color
                )
                _recompute_frame(hwnd, self._user32)
        except Exception:
            pass

    def is_maximized(self) -> bool:
        if sys.platform != "win32" or self._user32 is None:
            return False
        try:
            hwnd = self._ensure_live_hwnd()
            if not hwnd or not self._user32.IsWindow(hwnd):
                return False
            return bool(self._user32.IsZoomed(hwnd))
        except Exception:
            return False

    def toggle_maximize(self) -> None:
        if sys.platform != "win32" or self._user32 is None:
            return
        try:
            hwnd = self._ensure_live_hwnd()
            if not hwnd or not self._user32.IsWindow(hwnd):
                return
            cmd = _SW_RESTORE if self.is_maximized() else _SW_MAXIMIZE
            self._user32.ShowWindow(hwnd, cmd)
            self._sync_max_state(force=True)
        except Exception:
            logger.exception("CustomFrame.toggle_maximize failed")

    def minimize(self) -> None:
        if sys.platform != "win32" or self._user32 is None:
            return
        try:
            hwnd = self._ensure_live_hwnd()
            if hwnd and self._user32.IsWindow(hwnd):
                self._user32.ShowWindow(hwnd, _SW_MINIMIZE)
        except Exception:
            logger.exception("CustomFrame.minimize failed")

    def close(self) -> None:
        if sys.platform != "win32" or self._user32 is None:
            try:
                self.window.destroy()
            except Exception:
                pass
            return
        try:
            hwnd = self._ensure_live_hwnd()
            if hwnd and self._user32.IsWindow(hwnd):
                self._user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            else:
                self.window.destroy()
        except Exception:
            logger.exception("CustomFrame.close failed")

    def bind_drag(self, widget: tk.Widget) -> None:
        """Bind native drag, double-click maximize, and right-click system menu."""
        if widget is None:
            return

        def _on_press(evt: Any) -> None:
            if not self._enabled or not self._hwnd or self._user32 is None:
                return
            try:
                # Only treat clicks directly on this widget (or non-interactive children)
                self._user32.ReleaseCapture()
                self._user32.SendMessageW(self._hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, 0)
            except Exception:
                logger.exception("CustomFrame drag failed")

        def _on_dbl(evt: Any) -> None:
            if not self._enabled:
                return
            self.toggle_maximize()

        def _on_rclick(evt: Any) -> None:
            if not self._enabled:
                return
            self.show_system_menu(evt)

        for seq, fn in (
            ("<ButtonPress-1>", _on_press),
            ("<Double-Button-1>", _on_dbl),
            ("<Button-3>", _on_rclick),
        ):
            try:
                bid = widget.bind(seq, fn, add="+")
                if bid:
                    self._drag_bind_ids.append((widget, seq, bid))
            except Exception:
                pass

    def _unbind_drag_widgets(self) -> None:
        for w, seq, bid in self._drag_bind_ids:
            try:
                if w.winfo_exists():
                    w.unbind(seq, bid)
            except Exception:
                pass
        self._drag_bind_ids.clear()

    def show_system_menu(self, event: Any = None) -> None:
        """Display the native Windows system menu at the cursor."""
        if sys.platform != "win32" or not self._hwnd or self._user32 is None:
            return
        try:
            hmenu = self._user32.GetSystemMenu(self._hwnd, False)
            if not hmenu:
                return
            pt = _POINT()
            self._user32.GetCursorPos(ctypes.byref(pt))
            cmd = int(
                self._user32.TrackPopupMenu(
                    hmenu,
                    _TPM_RETURNCMD | _TPM_LEFTALIGN | _TPM_RIGHTBUTTON,
                    pt.x,
                    pt.y,
                    0,
                    self._hwnd,
                    None,
                )
            )
            if cmd:
                self._user32.PostMessageW(self._hwnd, _WM_SYSCOMMAND, cmd, 0)
        except Exception:
            logger.exception("CustomFrame.show_system_menu failed")

    # ------------------------------------------------------------------
    # Top resize strips (hidden when maximized or disabled)
    # ------------------------------------------------------------------
    def _create_resize_grips(self) -> None:
        self._destroy_resize_grips()
        edge_h = scale_px(4, self._hwnd)
        corner = scale_px(8, self._hwnd)

        specs = [
            ("top", "size_ns", _HTTOP, {"x": 0, "y": 0, "relwidth": 1.0, "height": edge_h}),
            ("tl", "size_nw_se", _HTTOPLEFT, {"x": 0, "y": 0, "width": corner, "height": corner}),
            (
                "tr",
                "size_ne_sw",
                _HTTOPRIGHT,
                {"relx": 1.0, "y": 0, "anchor": "ne", "width": corner, "height": corner},
            ),
        ]

        for _name, cursor, ht_code, place_kw in specs:
            g = tk.Frame(
                self.window,
                bg=self._grip_bg,
                borderwidth=0,
                highlightthickness=0,
                cursor=cursor,
            )

            def _start_resize(_e: Any, code: int = ht_code) -> None:
                if not self._enabled or not self._hwnd or self._user32 is None:
                    return
                if self.is_maximized():
                    return
                try:
                    self._user32.ReleaseCapture()
                    self._user32.SendMessageW(self._hwnd, _WM_NCLBUTTONDOWN, code, 0)
                except Exception:
                    pass

            g.bind("<ButtonPress-1>", _start_resize)
            g._place_kw = place_kw  # type: ignore[attr-defined]
            g.place(**place_kw)
            g.lift()
            self._grips.append(g)

    def _show_resize_grips(self) -> None:
        for g in self._grips:
            try:
                if g.winfo_exists():
                    g.place(**g._place_kw)  # type: ignore[attr-defined]
                    g.lift()
            except Exception:
                pass

    def _hide_resize_grips(self) -> None:
        for g in self._grips:
            try:
                if g.winfo_exists():
                    g.place_forget()
            except Exception:
                pass

    def _destroy_resize_grips(self) -> None:
        for g in self._grips:
            try:
                if g.winfo_exists():
                    g.destroy()
            except Exception:
                pass
        self._grips.clear()

    def _on_configure(self, _evt: Any = None) -> None:
        if self._cfg_after_id is not None:
            try:
                self.window.after_cancel(self._cfg_after_id)
            except Exception:
                pass
        try:
            self._cfg_after_id = self.window.after(30, self._sync_max_state)
        except Exception:
            self._cfg_after_id = None

    def _sync_max_state(self, force: bool = False) -> None:
        self._cfg_after_id = None
        if not self._attached:
            return
        maxed = self.is_maximized()
        if self._enabled and not maxed:
            self._show_resize_grips()
        else:
            self._hide_resize_grips()
        if force or maxed != self._last_maximized:
            self._last_maximized = maxed
            if self.on_state_change is not None:
                try:
                    self.on_state_change(maxed)
                except Exception:
                    logger.exception("CustomFrame.on_state_change failed")


class CaptionButtons(tk.Frame):
    """Flat Windows-style minimize / maximize-restore / close caption buttons."""

    def __init__(
        self,
        master: tk.Widget,
        frame: CustomFrame,
        bg: str = "#161622",
        fg: str = "#e8eaf2",
        hover_bg: str = "#2a2a3e",
        close_hover_bg: str = "#E81123",
        height: int = 36,
        btn_width: int = 46,
    ) -> None:
        super().__init__(master, bg=bg, borderwidth=0, highlightthickness=0)
        self._frame = frame
        self._bg = bg
        self._fg = fg
        self._hover_bg = hover_bg
        self._press_bg = _darken_hex(hover_bg, 0.78)
        self._close_hover_bg = close_hover_bg
        self._close_press_bg = _darken_hex(close_hover_bg, 0.80)
        self._height = height
        self._btn_width = btn_width
        self._maximized = False

        try:
            self._use_mdl2 = "Segoe MDL2 Assets" in set(tkfont.families(self))
        except Exception:
            self._use_mdl2 = False

        self.btn_min = self._make_btn("min", frame.minimize)
        self.btn_max = self._make_btn("max", frame.toggle_maximize)
        self.btn_close = self._make_btn("close", frame.close, is_close=True)

        self.btn_min.pack(side="left", fill="y")
        self.btn_max.pack(side="left", fill="y")
        self.btn_close.pack(side="left", fill="y")

    def set_maximized(self, maximized: bool) -> None:
        self._maximized = bool(maximized)
        self._draw_glyph(self.btn_max, "restore" if self._maximized else "max", self._fg)

    def _make_btn(
        self,
        kind: str,
        command: Callable[[], None],
        is_close: bool = False,
    ) -> tk.Canvas:
        cv = tk.Canvas(
            self,
            width=self._btn_width,
            height=self._height,
            bg=self._bg,
            borderwidth=0,
            highlightthickness=0,
            takefocus=0,
        )
        cv._kind = kind  # type: ignore[attr-defined]
        cv._is_close = is_close  # type: ignore[attr-defined]
        cv._hovered = False  # type: ignore[attr-defined]

        def _render(bg_col: str, fg_col: str) -> None:
            cv.configure(bg=bg_col)
            k = "restore" if (kind == "max" and self._maximized) else kind
            self._draw_glyph(cv, k, fg_col)

        def _on_enter(_e: Any) -> None:
            cv._hovered = True  # type: ignore[attr-defined]
            if is_close:
                _render(self._close_hover_bg, "#ffffff")
            else:
                _render(self._hover_bg, self._fg)

        def _on_leave(_e: Any) -> None:
            cv._hovered = False  # type: ignore[attr-defined]
            _render(self._bg, self._fg)

        def _on_press(_e: Any) -> None:
            if is_close:
                _render(self._close_press_bg, "#ffffff")
            else:
                _render(self._press_bg, self._fg)

        def _on_release(e: Any) -> None:
            inside = 0 <= e.x <= cv.winfo_width() and 0 <= e.y <= cv.winfo_height()
            if inside:
                _on_enter(e)
                command()
            else:
                _on_leave(e)

        cv.bind("<Enter>", _on_enter)
        cv.bind("<Leave>", _on_leave)
        cv.bind("<ButtonPress-1>", _on_press)
        cv.bind("<ButtonRelease-1>", _on_release)

        self._draw_glyph(cv, kind, self._fg)
        return cv

    def _draw_glyph(self, cv: tk.Canvas, kind: str, color: str) -> None:
        cv.delete("all")
        w = int(cv.cget("width"))
        h = int(cv.cget("height"))
        cx, cy = w / 2.0, h / 2.0

        if self._use_mdl2:
            glyph_map = {
                "min": "\uE921",
                "max": "\uE922",
                "restore": "\uE923",
                "close": "\uE8BB",
            }
            cv.create_text(
                cx,
                cy,
                text=glyph_map.get(kind, ""),
                fill=color,
                font=("Segoe MDL2 Assets", 9),
            )
            return

        if kind == "min":
            cv.create_line(cx - 5, cy, cx + 5, cy, fill=color, width=1)
        elif kind == "max":
            cv.create_rectangle(cx - 5, cy - 5, cx + 5, cy + 5, outline=color, width=1)
        elif kind == "restore":
            cv.create_rectangle(cx - 3, cy - 5, cx + 5, cy + 3, outline=color, width=1)
            cv.create_rectangle(
                cx - 5, cy - 3, cx + 3, cy + 5, outline=color, fill=cv.cget("bg"), width=1
            )
        elif kind == "close":
            cv.create_line(cx - 5, cy - 5, cx + 5, cy + 5, fill=color, width=1.2)
            cv.create_line(cx - 5, cy + 5, cx + 5, cy - 5, fill=color, width=1.2)


# ---------------------------------------------------------------------------
# Manual checklist printed by --demo and included in the Stage 1 report
# ---------------------------------------------------------------------------
MANUAL_CHECKLIST = """
=== CustomFrame Stage 1 Manual Checklist ===
[ ] Drag by empty space in the title row moves the window smoothly
[ ] Double-click empty space toggles maximize / restore
[ ] Win+Left / Win+Right Aero Snap works
[ ] Drag to top edge maximizes
[ ] Drag from maximized restores under the cursor
[ ] Resize from all 8 edges and corners (especially top edge & top corners)
[ ] Minimize and restore from the taskbar
[ ] Alt+Tab shows the window properly
[ ] Alt+Space (and right-click logo/drag area) opens the system menu
[ ] Close button closes the window cleanly
[ ] Taskbar button and thumbnail preview are present
[ ] Window shadow is visible
[ ] No white flash or thin white line at the top edge
[ ] No flicker while resizing
"""


def _build_demo_window() -> Tuple[tk.Tk, CustomFrame, CaptionButtons, tk.Frame]:
    root = tk.Tk()
    root.title("win_frame Demo")
    root.geometry("1000x600+120+80")
    root.minsize(640, 400)
    root.configure(bg="#12121c")

    bar = tk.Frame(root, bg="#161622", height=36)
    bar.pack(fill="x", side="top")
    bar.pack_propagate(False)

    logo = tk.Label(bar, text="🦇", bg="#161622", fg="#64b5f6", font=("Segoe UI", 12))
    logo.pack(side="left", padx=(10, 6))

    tabs_frame = tk.Frame(bar, bg="#161622")
    tabs_frame.pack(side="left", fill="y")
    for idx in range(1, 4):
        pill = tk.Label(
            tabs_frame,
            text=f"Tab {idx}  ×",
            bg="#232336" if idx == 1 else "#1a1a2a",
            fg="#e8eaf2",
            padx=12,
            pady=4,
            font=("Segoe UI", 9),
        )
        pill.pack(side="left", padx=2, pady=4)

    home_btn = tk.Label(
        bar,
        text="Home",
        bg="#1e293b",
        fg="#93c5fd",
        padx=10,
        pady=4,
        font=("Segoe UI", 9),
    )
    home_btn.pack(side="left", padx=6, pady=4)

    drag_space = tk.Frame(bar, bg="#161622")
    drag_space.pack(side="left", fill="both", expand=True)

    cap_holder = tk.Frame(bar, bg="#161622")
    cap_holder.pack(side="right", fill="y")

    body = tk.Frame(root, bg="#1e1e2e")
    body.pack(fill="both", expand=True)
    tk.Label(
        body,
        text="win_frame.py Stage 1 Demo\nDrag the empty title area, double-click to maximize, test edges & corners.",
        bg="#1e1e2e",
        fg="#cbd5e1",
        font=("Segoe UI", 12),
    ).pack(expand=True)

    frame = CustomFrame(root, drag_widgets=[bar, logo, drag_space, tabs_frame], border_color="#2a2a3e")
    caps = CaptionButtons(cap_holder, frame, bg="#161622", fg="#e8eaf2", hover_bg="#2a2a3e")
    caps.pack(fill="y")
    frame.on_state_change = caps.set_maximized
    root.update_idletasks()
    frame.attach()
    return root, frame, caps, body


def _rect_tuple(hwnd: int, user32: Any, client: bool = False) -> Tuple[int, int, int, int]:
    r = _RECT()
    if client:
        user32.GetClientRect(hwnd, ctypes.byref(r))
    else:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _monitor_work_area(hwnd: int, user32: Any) -> Tuple[int, int, int, int]:
    hm = user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    user32.GetMonitorInfoW(hm, ctypes.byref(mi))
    rc = mi.rcWork
    return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))


def _count_monitors() -> int:
    if sys.platform != "win32":
        return 0
    try:
        count = [0]
        cb_type = ctypes.WINFUNCTYPE(
            wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(_RECT), _LPARAM
        )

        def _cb(_hm, _hdc, _lprc, _lp):
            count[0] += 1
            return True

        ctypes.windll.user32.EnumDisplayMonitors(None, None, cb_type(_cb), 0)
        return count[0]
    except Exception:
        return 0


def run_selftest() -> Dict[str, Any]:
    """Run automated Stage 1 checks (a)-(h) and write ~/.pdf_studio/win_frame_selftest.json."""
    results: Dict[str, Any] = {
        "platform": sys.platform,
        "checks": {},
    }
    if sys.platform != "win32":
        for k in "abcdefgh":
            results["checks"][k] = {"status": "not tested", "detail": "non-Windows platform"}
        return results

    root: Optional[tk.Tk] = None
    frame: Optional[CustomFrame] = None
    try:
        root, frame, caps, _ = _build_demo_window()
        user32 = frame._user32
        hwnd = frame.get_hwnd()

        def pump(ms: int = 80) -> None:
            end = time_now() + ms / 1000.0
            while time_now() < end:
                root.update()

        import time as _time

        time_now = _time.monotonic

        pump(120)

        # Measure native vs attached
        win_att = _rect_tuple(hwnd, user32, client=False)
        cli_att = _rect_tuple(hwnd, user32, client=True)
        att_win_h = win_att[3] - win_att[1]
        att_cli_h = cli_att[3] - cli_att[1]
        border_bottom = att_win_h - att_cli_h

        # Detach temporarily to measure native caption height
        frame.detach()
        pump(120)
        win_nat = _rect_tuple(hwnd, user32, client=False)
        cli_nat = _rect_tuple(hwnd, user32, client=True)
        nat_diff = (win_nat[3] - win_nat[1]) - (cli_nat[3] - cli_nat[1])

        # Re-attach for checks (a)-(g)
        attached_ok = frame.attach()
        pump(120)
        win_att = _rect_tuple(hwnd, user32, client=False)
        cli_att = _rect_tuple(hwnd, user32, client=True)
        att_win_h = win_att[3] - win_att[1]
        att_cli_h = cli_att[3] - cli_att[1]
        border_bottom = att_win_h - att_cli_h

        # (a) client height == window height minus bottom frame only (caption gone)
        a_ok = attached_ok and (border_bottom <= 12) and (border_bottom < nat_diff - 15)
        results["checks"]["a"] = {
            "status": "pass" if a_ok else "fail",
            "detail": (
                f"attached_win_h={att_win_h} attached_cli_h={att_cli_h} "
                f"frame_diff={border_bottom} native_diff={nat_diff}"
            ),
        }

        # Record pre-maximize rect
        pre_max = _rect_tuple(hwnd, user32, client=False)

        # (b) Maximize: client top == monitor work area top, no overflow
        user32.ShowWindow(hwnd, _SW_MAXIMIZE)
        pump(180)
        frame._sync_max_state(force=True)
        work = _monitor_work_area(hwnd, user32)
        max_win = _rect_tuple(hwnd, user32, client=False)
        max_cli = _rect_tuple(hwnd, user32, client=True)
        top_pad = get_top_resize_thickness(hwnd)
        # Client rect origin in screen coords = (max_win.left + left_border, max_win.top + top_pad)
        cli_screen_top = max_win[1] + top_pad
        b_ok = (
            abs(cli_screen_top - work[1]) <= 2
            and (max_cli[3] - max_cli[1]) <= (work[3] - work[1]) + 2
            and caps._maximized
        )
        results["checks"]["b"] = {
            "status": "pass" if b_ok else "fail",
            "detail": (
                f"cli_screen_top={cli_screen_top} work_top={work[1]} "
                f"max_cli_h={max_cli[3]-max_cli[1]} work_h={work[3]-work[1]} "
                f"restore_glyph={caps._maximized}"
            ),
        }

        # (c) Restore returns to previous window rect
        user32.ShowWindow(hwnd, _SW_RESTORE)
        pump(180)
        restored = _rect_tuple(hwnd, user32, client=False)
        c_ok = all(abs(restored[i] - pre_max[i]) <= 2 for i in range(4))
        results["checks"]["c"] = {
            "status": "pass" if c_ok else "fail",
            "detail": f"pre_max={pre_max} restored={restored}",
        }

        # (d) Detach restores native caption
        frame.detach()
        pump(150)
        det_win = _rect_tuple(hwnd, user32, client=False)
        det_cli = _rect_tuple(hwnd, user32, client=True)
        det_diff = (det_win[3] - det_win[1]) - (det_cli[3] - det_cli[1])
        d_ok = abs(det_diff - nat_diff) <= 2
        results["checks"]["d"] = {
            "status": "pass" if d_ok else "fail",
            "detail": f"detached_diff={det_diff} native_diff={nat_diff}",
        }

        # Re-attach for (e)
        frame.attach()
        pump(120)

        # (e) 30 cycles max/restore + 30 cycles fullscreen
        start_rect = _rect_tuple(hwnd, user32, client=False)
        for _ in range(30):
            hwnd = frame.get_hwnd()
            user32.ShowWindow(hwnd, _SW_MAXIMIZE)
            root.update_idletasks()
            user32.ShowWindow(hwnd, _SW_RESTORE)
            root.update_idletasks()
        pump(150)
        hwnd = frame.get_hwnd()
        after_max = _rect_tuple(hwnd, user32, client=False)

        for _ in range(30):
            frame.set_enabled(False)
            root.attributes("-fullscreen", True)
            root.update_idletasks()
            root.attributes("-fullscreen", False)
            frame.set_enabled(True)
            root.update_idletasks()
        pump(150)
        hwnd = frame.get_hwnd()
        after_fs = _rect_tuple(hwnd, user32, client=False)

        e_max_drift = max(abs(after_max[i] - start_rect[i]) for i in range(4))
        e_fs_drift = max(abs(after_fs[i] - start_rect[i]) for i in range(4))
        e_ok = e_max_drift <= 2 and e_fs_drift <= 2
        results["checks"]["e"] = {
            "status": "pass" if e_ok else "fail",
            "detail": (
                f"start={start_rect} after_30max={after_max} (drift={e_max_drift}) "
                f"after_30fs={after_fs} (drift={e_fs_drift})"
            ),
        }

        # (f) minsize respected
        root.geometry("300x200")
        pump(120)
        hwnd = frame.get_hwnd()
        min_cli = _rect_tuple(hwnd, user32, client=True)
        f_ok = (min_cli[2] - min_cli[0]) >= 638 and (min_cli[3] - min_cli[1]) >= 398
        results["checks"]["f"] = {
            "status": "pass" if f_ok else "fail",
            "detail": f"after_300x200_cli={min_cli[2]-min_cli[0]}x{min_cli[3]-min_cli[1]}",
        }

        # (g) zero callback errors & clean destroy
        err_cnt = frame.callback_error_count
        frame.detach()
        root.destroy()
        root = None
        results["checks"]["g"] = {
            "status": "pass" if err_cnt == 0 else "fail",
            "detail": f"callback_error_count={err_cnt}, destroyed_cleanly=True",
        }

        # (h) secondary monitor check
        mon_count = _count_monitors()
        results["checks"]["h"] = {
            "status": "not tested",
            "detail": f"monitors_detected={mon_count}" + (
                " (secondary monitor DPI test requires manual move)" if mon_count > 1 else " (single monitor)"
            ),
        }
    except Exception as exc:
        results["error"] = repr(exc)
    finally:
        if frame is not None:
            try:
                frame.detach()
            except Exception:
                pass
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass

    try:
        out_dir = os.path.join(os.path.expanduser("~"), ".pdf_studio")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, "win_frame_selftest.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        results["saved_to"] = out_path
    except Exception as exc:
        results["save_error"] = repr(exc)

    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="win_frame Stage 1 prototype")
    parser.add_argument("--demo", action="store_true", help="Run interactive demo window")
    parser.add_argument("--selftest", action="store_true", help="Run automated selftest (a)-(h)")
    args = parser.parse_args(argv)

    if args.selftest:
        res = run_selftest()
        if sys.stdout is not None:
            print(json.dumps(res, indent=2))
        all_ok = all(
            v.get("status") in ("pass", "not tested") for v in res.get("checks", {}).values()
        ) and "error" not in res
        return 0 if all_ok else 1

    if args.demo or True:
        root, frame, _caps, _body = _build_demo_window()
        if sys.stdout is not None:
            print(MANUAL_CHECKLIST)
        try:
            root.mainloop()
        finally:
            frame.detach()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
