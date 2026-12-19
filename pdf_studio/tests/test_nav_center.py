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
        cbs["toggle_thumbs"] = lambda: calls["toggle_thumbs"].append(1)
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
                    thumbs = tb._nav_thumbs_btn
                    prev_b = tb._nav_prev_btn
                    entry_w = tb._nav_page_entry
                    tot_l = tb._nav_total_lbl
                    next_b = tb._nav_next_btn

                    bar_cx = bar.winfo_rootx() + bar.winfo_width() / 2.0
                    clu_cx = cluster.winfo_rootx() + cluster.winfo_width() / 2.0
                    self.assertLessEqual(
                        abs(clu_cx - bar_cx),
                        2.0,
                        msg=f"width={width} tot={tot}: bar_cx={bar_cx}, clu_cx={clu_cx}",
                    )
                    self.assertLessEqual(abs(thumbs.winfo_rootx() - bar.winfo_rootx()), 12)
                    bar_right = bar.winfo_rootx() + bar.winfo_width()
                    stats_right = stats.winfo_rootx() + stats.winfo_width()
                    self.assertLessEqual(abs(bar_right - stats_right), 12)
                    self.assertLess(thumbs.winfo_rootx() + thumbs.winfo_width(), cluster.winfo_rootx())
                    clu_right = cluster.winfo_rootx() + cluster.winfo_width()
                    self.assertLess(clu_right, stats.winfo_rootx())

                    gap_entry_lbl = tot_l.winfo_rootx() - (entry_w.winfo_rootx() + entry_w.winfo_width())
                    gap_lbl_next = next_b.winfo_rootx() - (tot_l.winfo_rootx() + tot_l.winfo_width())
                    gap_prev_entry = entry_w.winfo_rootx() - (prev_b.winfo_rootx() + prev_b.winfo_width())
                    self.assertLessEqual(gap_entry_lbl, 10, msg=f"tot={tot} gap_entry_lbl={gap_entry_lbl}")
                    self.assertLessEqual(gap_lbl_next, 10, msg=f"tot={tot} gap_lbl_next={gap_lbl_next}")
                    self.assertLessEqual(abs(gap_prev_entry - gap_lbl_next), 4)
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
            tb._nav_thumbs_btn.invoke()
            self.assertEqual(len(calls["toggle_thumbs"]), 1)
            tb.set_document_state(False, page_num=0, page_count=0)
            root.update()
            self.assertEqual(tb._nav_thumbs_btn.cget("state"), "disabled")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
