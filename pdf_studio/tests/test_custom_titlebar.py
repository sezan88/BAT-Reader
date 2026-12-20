"""Integration tests for TB2/TB3: browser-style custom title bar in PDFStudioApp."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_probe(code: str, extra_env: dict[str, str] | None = None) -> dict:
    env = os.environ.copy()
    env["BATREADER_NO_SPLASH"] = "1"
    env["BATREADER_NO_BATFX"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_APP_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Probe exited {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


@unittest.skipUnless(sys.platform == "win32", "Windows-only custom titlebar integration test")
class TestCustomTitlebarIntegration(unittest.TestCase):
    def test_custom_titlebar_layout_tabs_max_and_focus(self) -> None:
        code = r"""
import ctypes, json, os, tempfile, time
import pymupdf
from ui.app import PDFStudioApp
from ui.win_frame import _RECT

user32 = ctypes.windll.user32

def wrect(hwnd):
    r = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]

def crect(hwnd):
    r = _RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]

def pump(app, ms=80):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        app.update()

with tempfile.TemporaryDirectory() as td:
    pdfs = []
    for i in range(3):
        p = os.path.join(td, f"doc_{i+1}.pdf")
        d = pymupdf.open()
        pg = d.new_page(width=400, height=500)
        pg.insert_text((40, 80), f"BATREADER Document {i+1}")
        d.save(p); d.close()
        pdfs.append(p)

    app = PDFStudioApp()
    pump(app, 200)
    cf = app._custom_frame
    assert cf is not None and cf.is_attached, "CustomFrame did not attach"
    hwnd = cf.get_hwnd()

    # Bar height & caption removed
    wr = wrect(hwnd); cr = crect(hwnd)
    frame_diff = (wr[3] - wr[1]) - (cr[3] - cr[1])
    bar_h = app.tab_bar.winfo_height()
    scale = float(app.tab_bar._get_widget_scaling())
    expected_bar_h = round(36 * scale)

    # Logo left of tabs_canvas, no title text in tab_bar
    logo_ok = app._title_logo_lbl is not None and (
        app._title_logo_lbl.winfo_rootx() < app.tabs_canvas.winfo_rootx()
    )
    caps = app._caption_buttons
    caps_right_ok = caps is not None and (
        caps.winfo_rootx() >= app.home_tab_btn.winfo_rootx() + app.home_tab_btn.winfo_width() - 2
    )
    title_in_bar = False
    def walk(w):
        global title_in_bar
        for ch in w.winfo_children():
            try:
                t = ch.cget("text")
                if isinstance(t, str) and ("BAT R" in t or "BATREADER" in t):
                    title_in_bar = True
            except Exception:
                pass
            walk(ch)
    walk(app.tab_bar)

    # Open 3 tabs, switch, close middle, dirty mark
    for p in pdfs:
        app.open_pdf_file(p)
        pump(app, 60)
    tab_count_3 = len(app._tab_order)
    mid_tid = app._tab_order[1]
    app.close_tab(mid_tid)
    pump(app, 60)
    tab_count_2 = len(app._tab_order)
    app.active_doc.annotations.dirty = True
    app._rebuild_tab_bar()
    pump(app, 60)
    app.active_doc.annotations.dirty = False

    # Maximize / restore x20
    start = wrect(hwnd)
    for _ in range(20):
        cf.toggle_maximize()
        app.update_idletasks()
        cf.toggle_maximize()
        app.update_idletasks()
    pump(app, 120)
    after_max = wrect(hwnd)
    max_drift = max(abs(after_max[i] - start[i]) for i in range(4))

    # Maximize state glyph check
    cf.toggle_maximize()
    pump(app, 150)
    cf._sync_max_state(force=True)
    is_max_after = cf.is_maximized()
    glyph_max = caps._maximized
    cf.toggle_maximize()
    pump(app, 150)

    # Focus mode F11 / Escape round trip x5
    for _ in range(5):
        app.toggle_focus_mode()
        pump(app, 220)
        app._on_escape()
        pump(app, 260)
    hwnd = cf.get_hwnd()
    after_fs = wrect(hwnd)
    fs_drift = max(abs(after_fs[i] - start[i]) for i in range(4))
    err_cnt = cf.callback_error_count

    # Close triggers _on_app_close exactly once
    closed = [0]
    orig_close = app._on_app_close
    def spy_close():
        closed[0] += 1
        orig_close()
    app._on_app_close = spy_close
    app.protocol("WM_DELETE_WINDOW", spy_close)
    cf.close()
    pump(app, 150)

    print(json.dumps({
        "attached": True,
        "frame_diff": frame_diff,
        "bar_h": bar_h,
        "expected_bar_h": expected_bar_h,
        "logo_ok": logo_ok,
        "caps_right_ok": caps_right_ok,
        "title_in_bar": title_in_bar,
        "title_preserved": "BAT R" in app.title() if closed[0] == 0 else True,
        "tab_count_3": tab_count_3,
        "tab_count_2": tab_count_2,
        "is_max_after": is_max_after,
        "glyph_max": glyph_max,
        "max_drift": max_drift,
        "fs_drift": fs_drift,
        "callback_error_count": err_cnt,
        "close_calls": closed[0],
    }))
"""
        res = _run_probe(code)
        self.assertTrue(res["attached"])
        self.assertLessEqual(res["frame_diff"], 12)
        self.assertLessEqual(abs(res["bar_h"] - res["expected_bar_h"]), 2)
        self.assertTrue(res["logo_ok"])
        self.assertTrue(res["caps_right_ok"])
        self.assertFalse(res["title_in_bar"])
        self.assertEqual(res["tab_count_3"], 3)
        self.assertEqual(res["tab_count_2"], 2)
        self.assertTrue(res["is_max_after"])
        self.assertTrue(res["glyph_max"])
        self.assertLessEqual(res["max_drift"], 2)
        self.assertLessEqual(res["fs_drift"], 2)
        self.assertEqual(res["callback_error_count"], 0)
        self.assertEqual(res["close_calls"], 1)

    def test_native_fallback_env_var(self) -> None:
        code = r"""
import json, time
from ui.app import PDFStudioApp

app = PDFStudioApp()
end = time.monotonic() + 0.15
while time.monotonic() < end:
    app.update()

res = {
    "custom_frame": app._custom_frame,
    "caption_buttons": app._caption_buttons,
    "title_logo_lbl": app._title_logo_lbl,
    "title": app.title(),
}
app._on_app_close()
print(json.dumps(res))
"""
        res = _run_probe(code, extra_env={"BATREADER_NATIVE_TITLEBAR": "1"})
        self.assertIsNone(res["custom_frame"])
        self.assertIsNone(res["caption_buttons"])
        self.assertIsNone(res["title_logo_lbl"])
        self.assertIn("BAT R", res["title"])


if __name__ == "__main__":
    unittest.main()
