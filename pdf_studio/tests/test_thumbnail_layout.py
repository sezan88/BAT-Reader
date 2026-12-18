import os
import tempfile
import tkinter as tk
import unittest

import pymupdf

os.environ.setdefault("BATREADER_NO_SPLASH", "1")
os.environ.setdefault("BATREADER_NO_BATFX", "1")


def _pump(app, ms=100):
    done = False

    def _stop():
        nonlocal done
        done = True

    app.after(ms, _stop)
    while not done:
        app.update()


class TestThumbnailLayout(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.pdf_path = os.path.join(self._tmpdir.name, "wide.pdf")
        doc = pymupdf.open()
        p = doc.new_page(width=1400, height=800)
        p.insert_text((40, 80), "WIDE PAGE", fontsize=24)
        doc.save(self.pdf_path)
        doc.close()

        try:
            from ui.app import PDFStudioApp

            self.app = PDFStudioApp()
        except tk.TclError as exc:
            self._tmpdir.cleanup()
            self.skipTest(f"Tk unavailable: {exc}")

    def tearDown(self):
        if hasattr(self, "app") and self.app is not None:
            try:
                self.app._on_app_close()
            except Exception:
                pass
        self._tmpdir.cleanup()

    def _assert_open(self):
        self.app.update_idletasks()
        tp = self.app.thumb_panel
        cs = self.app.center_stack
        rs = self.app.right_sidebar
        expected_w = tp.scaled_width()
        self.assertTrue(tp.is_open)
        self.assertTrue(bool(tp.winfo_ismapped()))
        self.assertEqual(tp.winfo_x(), 0)
        self.assertLessEqual(abs(tp.winfo_width() - expected_w), 1)
        self.assertEqual(tp.winfo_width(), tp.winfo_reqwidth())
        self.assertEqual(cs.winfo_x(), tp.winfo_width())
        self.assertGreaterEqual(rs.winfo_x(), cs.winfo_x() + cs.winfo_width())
        self.assertIsNone(tp._relayout_job)

    def _assert_closed(self):
        self.app.update_idletasks()
        tp = self.app.thumb_panel
        cs = self.app.center_stack
        self.assertFalse(tp.is_open)
        self.assertFalse(bool(tp.winfo_ismapped()))
        self.assertEqual(cs.winfo_x(), 0)
        self.assertIsNone(tp._relayout_job)

    def test_geometry_across_sizes_zooms_and_toggles(self):
        # Startup / home
        _pump(self.app, 100)
        self._assert_closed()

        for geom in ("1280x720+40+40", "900x600+40+40"):
            self.app.geometry(geom)
            _pump(self.app, 100)
            self.app.open_pdf_file(self.pdf_path)
            _pump(self.app, 150)
            self._assert_open()

            for zoom in (1.0, 4.0):
                self.app.split_view.active_panel.set_zoom(zoom)
                _pump(self.app, 120)
                self._assert_open()

                # Toggle closed then open
                self.app.toggle_thumbnails()
                _pump(self.app, 120)
                self._assert_closed()

                self.app.toggle_thumbnails()
                _pump(self.app, 120)
                self._assert_open()

            # Focus mode on/off
            self.app.toggle_focus_mode()
            _pump(self.app, 120)
            self.assertFalse(bool(self.app.thumb_panel.winfo_ismapped()))
            self.app.toggle_focus_mode()
            _pump(self.app, 120)
            self._assert_open()

            # 20 rapid toggles (30ms apart) + 500ms idle
            for i in range(20):
                self.app.after(i * 30, self.app.toggle_thumbnails)
            _pump(self.app, 20 * 30 + 500)
            if self.app.thumb_panel.is_open:
                self._assert_open()
            else:
                self._assert_closed()
                self.app.toggle_thumbnails()
                _pump(self.app, 120)
                self._assert_open()


if __name__ == "__main__":
    unittest.main()
