"""Windows DWM dark title bar helper (no-op on non-Windows platforms)."""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)

_GA_ROOT = 2
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_FLAGS = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED

_logged_attr: bool = False
_logged_fail: bool = False


def apply_dark_titlebar(window: Any) -> bool:
    """Re-apply Windows immersive dark mode to a top-level Tk/CTk window frame.

    Returns True if DwmSetWindowAttribute succeeded, False otherwise. Never raises.
    """
    global _logged_attr, _logged_fail
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        wid = window.winfo_id()
        hwnd = user32.GetAncestor(wid, _GA_ROOT)
        if not hwnd:
            hwnd = user32.GetParent(wid) or wid

        value = ctypes.c_int(1)
        hr = dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(value),
            ctypes.sizeof(value),
        )
        used_attr = _DWMWA_USE_IMMERSIVE_DARK_MODE
        if hr != 0:
            hr = dwmapi.DwmSetWindowAttribute(
                hwnd,
                _DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1,
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            used_attr = _DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1
        if hr != 0:
            if not _logged_fail:
                logger.info("DwmSetWindowAttribute dark mode failed with HRESULT %s", hr)
                _logged_fail = True
            return False

        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, _SWP_FLAGS)
        if not _logged_attr:
            logger.debug("Applied dark title bar using DWM attribute %d", used_attr)
            _logged_attr = True
        return True
    except Exception as exc:
        if not _logged_fail:
            logger.info("apply_dark_titlebar failed: %s", exc)
            _logged_fail = True
        return False
