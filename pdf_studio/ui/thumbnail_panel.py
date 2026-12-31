"""Left collapsible page thumbnail panel virtualized on a single tk.Canvas."""

from __future__ import annotations

import logging
import os
import time
import tkinter as tk
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Set

import customtkinter as ctk
from PIL import Image, ImageTk

from core.pdf_engine import PDFDocumentWrapper
from ui.icons import ICON_RESTING, get_icon
from ui.themes import COLORS, CTkTooltip, font_body, font_label

logger = logging.getLogger("pdf_studio.thumbnails")
PERF_ENABLED = os.environ.get("BATREADER_PERF") == "1"

MAX_THUMB_CACHE = 60
ROW_HEIGHT = 196
CARD_PAD_X = 10
CARD_GAP_Y = 10
OVERSCAN_ROWS = 3


class ThumbnailPanel(ctk.CTkFrame):
    """Virtualized scrollable page thumbnails with multi-select, drag reorder, and context menu."""

    TARGET_WIDTH = 196

    def __init__(
        self,
        master: tk.Widget,
        on_select_page: Callable[[int], None],
        on_delete_pages: Callable[[List[int]], None],
        on_reorder_pages: Callable[[List[int]], None],
        on_extract_page: Callable[[int], None],
        on_duplicate_page: Callable[[int], None],
        on_export_page_image: Callable[[int], None],
        on_slot_resized: Optional[Callable[[], None]] = None,
        should_yield: Optional[Callable[[], bool]] = None,
    ) -> None:
        super().__init__(
            master,
            width=self.TARGET_WIDTH,
            fg_color=COLORS["panel"],
            corner_radius=0,
            border_width=0,
        )
        self.pack_propagate(False)
        self.grid_propagate(False)

        self.on_select_page = on_select_page
        self.on_delete_pages = on_delete_pages
        self.on_reorder_pages = on_reorder_pages
        self.on_extract_page = on_extract_page
        self.on_duplicate_page = on_duplicate_page
        self.on_export_page_image = on_export_page_image
        self._on_slot_resized_cb = on_slot_resized
        self._should_yield = should_yield

        self._doc: Optional[PDFDocumentWrapper] = None
        self._page_count: int = 0
        self._current_page: int = 0
        self._selected_pages: Set[int] = {0}
        self._thumb_cache: OrderedDict[int, ImageTk.PhotoImage] = OrderedDict()
        self._pending_thumbs: Set[int] = set()
        self._load_generation: int = 0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="PDFThumb")
        self._drag_source_page: Optional[int] = None
        self._drag_target_index: Optional[int] = None
        self._is_open: bool = True
        self._relayout_job: Optional[str] = None
        self._redraw_job: Optional[str] = None

        # Header
        header = ctk.CTkFrame(self, fg_color=COLORS["surface"], height=36, corner_radius=0)
        header.pack(fill="x")
        header.pack_propagate(False)

        ctk.CTkLabel(
            header,
            text="Pages",
            font=font_label(bold=True),
            text_color=COLORS["text_primary"],
        ).pack(side="left", padx=10)

        self.del_btn = ctk.CTkButton(
            header,
            text="",
            image=get_icon("trash", 15, ICON_RESTING),
            width=28,
            height=24,
            fg_color="transparent",
            hover_color=COLORS["danger"],
            text_color=COLORS["text_secondary"],
            font=font_body(),
            command=self._delete_selected_clicked,
        )
        self.del_btn.pack(side="right", padx=6)
        CTkTooltip(self.del_btn, "Delete selected page(s)")

        # Virtualized canvas + scrollbar
        container = tk.Frame(self, bg=COLORS["panel"], highlightthickness=0, bd=0)
        container.pack(fill="both", expand=True, padx=0, pady=0)

        self._scrollbar = tk.Scrollbar(container, orient="vertical")
        self._scrollbar.pack(side="right", fill="y")

        self.canvas = tk.Canvas(
            container,
            bg=COLORS["panel"],
            highlightthickness=0,
            bd=0,
            yscrollcommand=self._on_yscroll,
        )
        self.canvas.pack(side="left", fill="both", expand=True)
        self._scrollbar.configure(command=self.canvas.yview)

        self.canvas.bind("<Configure>", lambda _e: self._schedule_redraw())
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Button-1>", self._on_canvas_press)
        self.canvas.bind("<B1-Motion>", self._on_canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        self.canvas.bind("<Button-3>", self._on_canvas_right_click)

        self._ctx_menu = tk.Menu(
            self,
            tearoff=0,
            bg=COLORS["panel"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent"],
            activeforeground=COLORS["text_primary"],
            font=font_body(),
        )
        self._ctx_page: int = 0
        self._ctx_menu.add_command(label="Delete Page(s)", command=self._ctx_delete)
        self._ctx_menu.add_command(label="Duplicate Page", command=lambda: self.on_duplicate_page(self._ctx_page))
        self._ctx_menu.add_command(label="Extract Page...", command=lambda: self.on_extract_page(self._ctx_page))
        self._ctx_menu.add_separator()
        self._ctx_menu.add_command(
            label="Export Page as Image...",
            command=lambda: self.on_export_page_image(self._ctx_page),
        )

    def scaled_width(self) -> int:
        return max(1, round(self._apply_widget_scaling(self.TARGET_WIDTH)))

    def _on_slot_resized(self) -> None:
        self._relayout_job = None
        if self._on_slot_resized_cb is None:
            return
        try:
            self._on_slot_resized_cb()
        except Exception as exc:
            logger.warning("on_slot_resized callback failed: %s", exc)

    def _schedule_slot_resized(self) -> None:
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except Exception:
                pass
            self._relayout_job = None
        self._relayout_job = self.after(60, self._on_slot_resized)

    def set_open(self, should_open: bool, animate: bool = True) -> None:
        if should_open == self._is_open:
            return
        self._is_open = should_open
        if should_open:
            self.configure(width=self.TARGET_WIDTH)
            self.grid(row=0, column=0, sticky="nsew")
            self.master.grid_columnconfigure(0, minsize=self.scaled_width())
        else:
            self.grid_remove()
            self.master.grid_columnconfigure(0, minsize=0)
        self._schedule_slot_resized()

    @property
    def is_open(self) -> bool:
        return self._is_open

    def load_document(self, doc: Optional[PDFDocumentWrapper], current_page: int = 0) -> None:
        t0 = time.perf_counter() if PERF_ENABLED else 0.0
        self._doc = doc
        self._page_count = doc.page_count if doc is not None else 0
        self._current_page = max(0, min(current_page, self._page_count - 1)) if self._page_count else 0
        self._selected_pages = {self._current_page} if doc else set()
        self._load_generation += 1
        self._thumb_cache.clear()
        self._pending_thumbs.clear()
        self.canvas.delete("all")

        total_h = max(1, self._page_count * ROW_HEIGHT + CARD_GAP_Y)
        self.canvas.configure(scrollregion=(0, 0, self.TARGET_WIDTH, total_h))
        self._scroll_to_page(self._current_page)
        self._redraw_visible()
        if PERF_ENABLED:
            logger.info("PERF ThumbnailPanel.load_document pages=%d total=%.1fms", self._page_count, (time.perf_counter() - t0) * 1000.0)

    def _on_yscroll(self, first: str, last: str) -> None:
        self._scrollbar.set(first, last)
        self._schedule_redraw()

    def _on_mousewheel(self, event: tk.Event) -> None:
        if self._page_count == 0:
            return
        delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta * 3, "units")
        self._schedule_redraw()

    def _schedule_redraw(self) -> None:
        if self._redraw_job is not None:
            return
        self._redraw_job = self.after(16, self._redraw_visible)

    def _visible_range(self) -> tuple[int, int]:
        if self._page_count == 0:
            return (0, -1)
        top_y = self.canvas.canvasy(0)
        h = max(1, self.canvas.winfo_height())
        bot_y = top_y + h
        first = max(0, int(top_y // ROW_HEIGHT) - OVERSCAN_ROWS)
        last = min(self._page_count - 1, int(bot_y // ROW_HEIGHT) + OVERSCAN_ROWS)
        return (first, last)

    def _scroll_to_page(self, page_num: int) -> None:
        if self._page_count == 0:
            return
        total_h = max(1, self._page_count * ROW_HEIGHT + CARD_GAP_Y)
        ch = max(1, self.canvas.winfo_height())
        y_top = page_num * ROW_HEIGHT
        y_bot = y_top + ROW_HEIGHT
        cur_top = self.canvas.canvasy(0)
        cur_bot = cur_top + ch
        if y_top < cur_top or y_bot > cur_bot:
            target = max(0.0, min(1.0, (y_top - ch * 0.25) / total_h))
            self.canvas.yview_moveto(target)

    def _border_for(self, pno: int) -> str:
        if pno == self._current_page:
            return COLORS["highlight"]
        if pno in self._selected_pages:
            return "#4fc3f7"
        return COLORS["border"]

    def _redraw_visible(self) -> None:
        self._redraw_job = None
        if self._doc is None or self._page_count == 0:
            self.canvas.delete("all")
            return
        cw = max(120, self.canvas.winfo_width())
        first, last = self._visible_range()
        self.canvas.delete("all")
        for pno in range(first, last + 1):
            y0 = pno * ROW_HEIGHT + CARD_GAP_Y // 2
            y1 = y0 + ROW_HEIGHT - CARD_GAP_Y
            x0 = CARD_PAD_X
            x1 = cw - CARD_PAD_X
            cx = (x0 + x1) // 2
            border = self._border_for(pno)
            self.canvas.create_rectangle(
                x0, y0, x1, y1,
                fill=COLORS["surface"],
                outline=border,
                width=2,
                tags=(f"card_{pno}",),
            )
            photo = self._thumb_cache.get(pno)
            if photo is not None:
                self._thumb_cache.move_to_end(pno)
                self.canvas.create_image(cx, y0 + (y1 - y0) // 2 - 10, image=photo, anchor="center")
            else:
                self.canvas.create_rectangle(
                    x0 + 10, y0 + 10, x1 - 10, y1 - 26,
                    fill=COLORS["bg"],
                    outline="",
                )
                self.canvas.create_text(
                    cx, y0 + (y1 - y0) // 2 - 8,
                    text=f"Page {pno + 1}\nLoading...",
                    fill=COLORS["text_secondary"],
                    font=font_body(),
                    justify="center",
                )
                self._queue_thumbnail(pno)
            self.canvas.create_text(
                cx, y1 - 12,
                text=str(pno + 1),
                fill=COLORS["text_primary"],
                font=font_body(bold=True),
            )

    def _queue_thumbnail(self, page_num: int) -> None:
        if self._doc is None or page_num in self._thumb_cache or page_num in self._pending_thumbs:
            return
        doc = self._doc
        gen = self._load_generation
        self._pending_thumbs.add(page_num)

        def worker(p: int = page_num, g: int = gen) -> None:
            try:
                if self._should_yield is not None:
                    waited = 0
                    while self._should_yield() and waited < 300:
                        if g != self._load_generation or doc.is_closed:
                            return
                        time.sleep(0.015)
                        waited += 15
                if g != self._load_generation or doc.is_closed:
                    return
                pil_img = doc.render_thumbnail(p, max_width=134)
                if g != self._load_generation or doc.is_closed:
                    return
                self.after(0, lambda pn=p, im=pil_img, gg=g: self._set_thumb_image(pn, im, gg))
            except Exception:
                pass
            finally:
                self._pending_thumbs.discard(p)

        self._executor.submit(worker)

    def _set_thumb_image(self, page_num: int, pil_img: Image.Image, gen: int) -> None:
        if gen != self._load_generation or not self.winfo_exists():
            return
        photo = ImageTk.PhotoImage(pil_img)
        self._thumb_cache[page_num] = photo
        self._thumb_cache.move_to_end(page_num)
        while len(self._thumb_cache) > MAX_THUMB_CACHE:
            self._thumb_cache.popitem(last=False)
        first, last = self._visible_range()
        if first <= page_num <= last:
            self._schedule_redraw()

    def set_current_page(self, page_num: int) -> None:
        if self._current_page == page_num and self._selected_pages == {page_num}:
            return
        self._current_page = page_num
        if page_num not in self._selected_pages:
            self._selected_pages = {page_num}
        self._scroll_to_page(page_num)
        self._schedule_redraw()

    def _page_at_y(self, event_y: int) -> Optional[int]:
        if self._page_count == 0:
            return None
        cy = self.canvas.canvasy(event_y)
        pno = int(cy // ROW_HEIGHT)
        if 0 <= pno < self._page_count:
            return pno
        return None

    # ------------------------------------------------------------------
    # Click, Multi-select, Drag & Drop Reorder, Context Menu
    # ------------------------------------------------------------------
    def _on_canvas_press(self, event: tk.Event) -> None:
        page_num = self._page_at_y(event.y)
        if page_num is None:
            return
        ctrl = bool(event.state & 0x0004)
        shift = bool(event.state & 0x0001)
        if ctrl:
            if page_num in self._selected_pages and len(self._selected_pages) > 1:
                self._selected_pages.remove(page_num)
            else:
                self._selected_pages.add(page_num)
        elif shift and self._selected_pages:
            anchor = self._current_page
            lo, hi = min(anchor, page_num), max(anchor, page_num)
            self._selected_pages = set(range(lo, hi + 1))
        else:
            self._selected_pages = {page_num}
            self._drag_source_page = page_num
            self._drag_target_index = None

        self._schedule_redraw()
        if not ctrl:
            self.on_select_page(page_num)

    def _on_canvas_drag(self, event: tk.Event) -> None:
        if self._drag_source_page is None or self._page_count == 0:
            return
        cy = self.canvas.canvasy(event.y)
        idx = max(0, min(self._page_count, int(round(cy / ROW_HEIGHT))))
        self._drag_target_index = idx
        self.canvas.delete("drop_bar")
        y_bar = idx * ROW_HEIGHT
        cw = max(60, self.canvas.winfo_width())
        self.canvas.create_line(6, y_bar, cw - 6, y_bar, fill=COLORS["highlight"], width=3, tags=("drop_bar",))

    def _on_canvas_release(self, _event: tk.Event) -> None:
        self.canvas.delete("drop_bar")
        src = self._drag_source_page
        dst = self._drag_target_index
        self._drag_source_page = None
        self._drag_target_index = None

        if src is None or dst is None or self._doc is None:
            return
        total = self._doc.page_count
        if dst == src or dst == src + 1:
            return

        order = list(range(total))
        order.remove(src)
        insert_at = dst if dst < src else dst - 1
        insert_at = max(0, min(len(order), insert_at))
        order.insert(insert_at, src)
        if order != list(range(total)):
            self.on_reorder_pages(order)

    def _on_canvas_right_click(self, event: tk.Event) -> None:
        page_num = self._page_at_y(event.y)
        if page_num is None:
            return
        self._ctx_page = page_num
        if page_num not in self._selected_pages:
            self._selected_pages = {page_num}
            self._schedule_redraw()
        try:
            self._ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ctx_menu.grab_release()

    def _ctx_delete(self) -> None:
        pages = sorted(self._selected_pages) if self._selected_pages else [self._ctx_page]
        self.on_delete_pages(pages)

    def _delete_selected_clicked(self) -> None:
        pages = sorted(self._selected_pages) if self._selected_pages else [self._current_page]
        self.on_delete_pages(pages)
