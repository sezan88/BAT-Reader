import json
import os
import sys
import tempfile
import time

os.environ["BATREADER_NO_SPLASH"] = "1"

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

import pymupdf
from PIL import ImageGrab
from ui.app import PDFStudioApp

OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="e2e_thumbs_")
os.makedirs(OUT_DIR, exist_ok=True)

pdf_path = os.path.join(OUT_DIR, "wide_e2e.pdf")
doc = pymupdf.open()
page = doc.new_page(width=1400, height=800)
page.insert_text((50, 100), "E2E WIDE PAGE TEST " * 8, fontsize=24)
page.draw_rect(pymupdf.Rect(20, 20, 1380, 780), color=(0, 0.5, 1), width=4)
doc.save(pdf_path)
doc.close()

app = PDFStudioApp()
app.geometry("1280x720+40+40")
app.update()

relayout_count = 0
orig_relayout = app.split_view.relayout_now


def counted_relayout():
    global relayout_count
    relayout_count += 1
    return orig_relayout()


app.split_view.relayout_now = counted_relayout

results = {
    "batfx": os.environ.get("BATREADER_NO_BATFX", "0"),
    "screenshots": {},
    "toggle_ms": None,
    "relayout_renders_per_toggle": None,
    "geometry": {},
}


def snap(name):
    app.update_idletasks()
    app.update()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    p = os.path.join(OUT_DIR, f"{name}.png")
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(p)
    tp = app.thumb_panel
    cs = app.center_stack
    results["screenshots"][name] = p
    results["geometry"][name] = {
        "thumb_x": tp.winfo_x(),
        "thumb_w": tp.winfo_width(),
        "thumb_reqw": tp.winfo_reqwidth(),
        "thumb_mapped": bool(tp.winfo_ismapped()),
        "center_x": cs.winfo_x(),
        "center_w": cs.winfo_width(),
    }


def run_steps():
    global relayout_count
    app.open_pdf_file(pdf_path)
    app.after(300, lambda: snap("open_z1"))

    def do_z4():
        app.split_view.active_panel.set_zoom(4.0)
        app.after(300, lambda: snap("open_z4"))

    def do_toggle_measure():
        global relayout_count
        relayout_count = 0
        t0 = time.perf_counter()
        app.toggle_thumbnails()
        app.update_idletasks()
        results["toggle_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        app.after(200, after_close)

    def after_close():
        results["relayout_renders_per_toggle"] = relayout_count
        snap("closed")
        with open(os.path.join(OUT_DIR, "e2e_results.json"), "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        app._on_app_close()

    app.after(700, do_z4)
    app.after(1200, do_toggle_measure)


app.after(150, run_steps)
app.mainloop()
