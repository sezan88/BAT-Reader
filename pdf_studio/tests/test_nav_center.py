"""Display tests for UX1: centered navigation bar + thumbnail toggle."""

from __future__ import annotations

from collections import defaultdict
import tkinter as tk
import unittest

from ui.toolbar import ToolState, Toolbar


class TestCenteredNavBar(unittest.TestCase):
    def test_centered_and_behavior(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No display available: {exc}")

        root.geometry("1000x200+40+40")
        calls = defaultdict(list)
        cbs = defaultdict(lambda: (lambda *a, **kw: None))
        cbs["goto_page"] = lambda p: calls["goto_page"].append(p)
        ts = ToolState()
        tb = Toolbar(root, ts, cbs)
        tb.pack(fill="x")
        root.update()

        try:
            for width in (1000, 1280, 1920):
                root.geometry(f"{width}x200+40+40")
                for tot in (1, 9, 128, 12345):
                    tb.set_document_state(tot > 0, page_num=0, page_count=tot)
                    root.update()
                    bar = tb.context_bar
                    cluster = tb._nav_cluster
                    stats = tb._nav_stats_btn

                    bar_cx = bar.winfo_rootx() + bar.winfo_width() / 2.0
                    clu_cx = cluster.winfo_rootx() + cluster.winfo_width() / 2.0
                    self.assertLessEqual(
                        abs(clu_cx - bar_cx),
                        2.0,
                        msg=f"width={width} tot={tot}: bar_cx={bar_cx}, clu_cx={clu_cx}",
                    )
                    bar_right = bar.winfo_rootx() + bar.winfo_width()
                    stats_right = stats.winfo_rootx() + stats.winfo_width()
                    self.assertLessEqual(abs(bar_right - stats_right), 12)
                    clu_right = cluster.winfo_rootx() + cluster.winfo_width()
                    self.assertLess(clu_right, stats.winfo_rootx())
        # Tool switch height & in-place page update
            tb.set_document_state(True, page_num=0, page_count=128)
            root.update()
            h_nav = tb.context_bar.winfo_height()

            tb.set_active_tool("highlighter")
            root.update()
            h_hl = tb.context_bar.winfo_height()
            self.assertEqual(h_nav, h_hl)

            tb.set_active_tool("arrow")
            root.update()
            self.assertEqual(tb.context_bar.winfo_height(), h_nav)

            entry_id = id(tb._nav_page_entry)
            cx_before = tb._nav_cluster.winfo_rootx()
            tb.set_document_state(True, page_num=4, page_count=128)
            root.update()
            self.assertEqual(id(tb._nav_page_entry), entry_id)
            self.assertEqual(tb._nav_page_entry.get(), "5")
            self.assertEqual(tb._nav_cluster.winfo_rootx(), cx_before)

            # Return key jumps to 0-based page; garbage does nothing
            tb._nav_page_entry.delete(0, "end")
            tb._nav_page_entry.insert(0, "12")
            tb._nav_page_entry._entry.focus_force()
            root.update()
            tb._nav_page_entry._entry.event_generate("<Return>")
            root.update()
            self.assertEqual(calls["goto_page"], [11])

            tb._nav_page_entry.delete(0, "end")
            tb._nav_page_entry.insert(0, "not_a_number")
            tb._nav_page_entry._entry.focus_force()
            root.update()
            tb._nav_page_entry._entry.event_generate("<Return>")
            root.update()
            self.assertEqual(calls["goto_page"], [11])

            # UI6 rule: disabled when tot == 0, enabled when tot > 0
            self.assertEqual(tb._nav_thumbs_btn.cget("state"), "normal")
            tb.set_document_state(False, page_num=0, page_count=0)
            root.update()
            self.assertEqual(tb._nav_thumbs_btn.cget("state"), "disabled")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
