"""Left collapsible page thumbnail panel with progressive loading, multi-select, and drag-reorder."""

from __future__ import annotations

import logging
import os
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional, Set, Tuple

import customtkinter as ctk
from PIL import ImageTk

from core.pdf_engine import PDFDocumentWrapper
from ui.icons import ICON_RESTING, get_icon
from ui.themes import COLORS, CTkTooltip, font_body, font_label

logger = logging.getLogger("pdf_studio.thumbnails")

THUMB_ANIM_MS = 0


class ThumbnailPanel(ctk.CTkFrame):
    """Scrollable page thumbnails with Ctrl+click multi-select, drag reorder, and context menu."""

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

        self._doc: Optional[PDFDocumentWrapper] = None
        self._current_page: int = 0
        self._selected_pages: Set[int] = {0}
        self._thumb_images: Dict[int, ImageTk.PhotoImage] = {}
        self._cards: Dict[int, ctk.CTkFrame] = {}
        self._load_generation: int = 0
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="PDFThumb")
        self._drag_source_page: Optional[int] = None
        self._drag_target_index: Optional[int] = None
        self._drop_indicator: Optional[tk.Frame] = None
        self._is_open: bool = True
        self._relayout_job: Optional[str] = None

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

        # Scrollable container
        self.scroll_frame = ctk.CTkScrollableFrame(
            self,
            fg_color=COLORS["panel"],
            scrollbar_button_color=COLORS["surface"],
            scrollbar_button_hover_color=COLORS["accent"],
        )
        self.scroll_frame.pack(fill="both", expand=True, padx=2, pady=2)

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
        self._doc = doc
        self._current_page = current_page
        self._selected_pages = {current_page} if doc else set()
        self._pending_thumbs.clear()
        self._load_generation += 1
        gen = self._load_generation

        for child in self.scroll_frame.winfo_children():
            child.destroy()
        self._cards.clear()
        self._thumb_images.clear()
        self._drop_indicator = None

        if doc is None:
            return

        total = doc.page_count
        for pno in range(total):
            card = ctk.CTkFrame(
                self.scroll_frame,
                fg_color=COLORS["surface"],
                border_width=2,
                border_color=self._border_for(pno),
                corner_radius=8,
            )
            card.pack(fill="x", padx=8, pady=5)

            thumb_lbl = tk.Label(
                card,
                text=f"Page {pno + 1}\nLoading...",
                bg=COLORS["bg"],
                fg=COLORS["text_secondary"],
                font=font_body(),
                width=16,
                height=8,
                cursor="hand2",
            )
            thumb_lbl.pack(padx=6, pady=(6, 2))

            num_lbl = ctk.CTkLabel(
                card,
                text=f"{pno + 1}",
                font=font_body(bold=True),
                text_color=COLORS["text_primary"],
            )
            num_lbl.pack(pady=(0, 4))

            for w in (card, thumb_lbl, num_lbl):
                w.bind("<Button-1>", lambda e, p=pno: self._on_card_press(e, p))
                w.bind("<B1-Motion>", lambda e, p=pno: self._on_card_drag(e, p))
                w.bind("<ButtonRelease-1>", lambda e, p=pno: self._on_card_release(e, p))
                w.bind("<Button-3>", lambda e, p=pno: self._on_right_click(e, p))

            card._thumb_lbl = thumb_lbl  # type: ignore[attr-defined]
            self._cards[pno] = card

        # Progressive background thumbnail rendering
        def render_worker() -> None:
            for pno in range(total):
                if gen != self._load_generation:
                    return
                try:
                    pil_img = doc.render_thumbnail(pno, max_width=134)
                except Exception:
                    continue
                if gen != self._load_generation:
                    return
                try:
                    self.after(0, lambda p=pno, im=pil_img, g=gen: self._set_thumb_image(p, im, g))
                except RuntimeError:
                    return

        self._executor.submit(render_worker)

    def _set_thumb_image(self, page_num: int, pil_img, gen: int) -> None:
        if gen != self._load_generation or page_num not in self._cards:
            return
        card = self._cards[page_num]
        if not card.winfo_exists():
            return
        photo = ImageTk.PhotoImage(pil_img)
        self._thumb_images[page_num] = photo
        lbl = getattr(card, "_thumb_lbl", None)
        if lbl is not None:
            lbl.configure(
                image=photo,
                text="",
                width=pil_img.width,
                height=pil_img.height,
            )

    def set_current_page(self, page_num: int) -> None:
        if self._current_page == page_num and self._selected_pages == {page_num}:
            return
        self._current_page = page_num
        if page_num not in self._selected_pages:
            self._selected_pages = {page_num}
        self._refresh_borders()

    def _border_for(self, pno: int) -> str:
        if pno == self._current_page:
            return COLORS["highlight"]
        if pno in self._selected_pages:
            return "#4fc3f7"
        return COLORS["border"]

    def _refresh_borders(self) -> None:
        for pno, card in self._cards.items():
            if card.winfo_exists():
                card.configure(border_color=self._border_for(pno))

    # ------------------------------------------------------------------
    # Click, Multi-select, Drag & Drop Reorder, Context Menu
    # ------------------------------------------------------------------
    def _on_card_press(self, event: tk.Event, page_num: int) -> None:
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

        self._refresh_borders()
        if not ctrl:
            self.on_select_page(page_num)

    def _on_card_drag(self, event: tk.Event, _page_num: int) -> None:
        if self._drag_source_page is None or not self._cards:
            return
        y_root = event.y_root
        target_idx = len(self._cards)
        target_y_widget: Optional[ctk.CTkFrame] = None
        place_above = True

        for pno in sorted(self._cards):
            card = self._cards[pno]
            if not card.winfo_exists():
                continue
            cy = card.winfo_rooty()
            ch = card.winfo_height()
            mid = cy + ch / 2
            if y_root < mid:
                target_idx = pno
                target_y_widget = card
                place_above = True
                break
            target_y_widget = card
            place_above = False

        self._drag_target_index = target_idx
        self._show_drop_indicator(target_y_widget, place_above)

    def _show_drop_indicator(self, card: Optional[ctk.CTkFrame], above: bool) -> None:
        if self._drop_indicator is None or not self._drop_indicator.winfo_exists():
            self._drop_indicator = tk.Frame(
                self.scroll_frame,
                height=3,
                bg=COLORS["highlight"],
            )
        if card is None:
            return
        # Place visual drop bar relative to scroll_frame
        rel_y = card.winfo_y() + (0 if above else card.winfo_height() + 2)
        self._drop_indicator.place(x=6, y=rel_y, width=max(40, self.scroll_frame.winfo_width() - 12))
        self._drop_indicator.lift()

    def _on_card_release(self, _event: tk.Event, _page_num: int) -> None:
        if self._drop_indicator is not None and self._drop_indicator.winfo_exists():
            self._drop_indicator.place_forget()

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

    def _on_right_click(self, event: tk.Event, page_num: int) -> None:
        self._ctx_page = page_num
        if page_num not in self._selected_pages:
            self._selected_pages = {page_num}
            self._refresh_borders()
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
