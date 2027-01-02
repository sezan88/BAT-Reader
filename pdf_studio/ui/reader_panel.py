"""Interactive PDF reader & annotation canvas with continuous vertical scrolling, search, and tools."""

from __future__ import annotations

import io
import logging
import os
import time
import tkinter as tk
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from core.annotations import (
    AnyAnnotation,
    HighlightAnnot,
    ImageAnnot,
    PenStrokeAnnot,
    ShapeAnnot,
    StickyNoteAnnot,
    TextBoxAnnot,
    hex_to_rgba_int,
    smooth_bezier_points,
)
from core.pdf_engine import DocumentClosedError, PDFDocumentWrapper
from ui.themes import COLORS, font_body, font_label, resolve_tool_cursor
from ui.highlight_blend import apply_highlights_multiply
from ui.toolbar import ToolState, clamp_highlight_opacity

logger = logging.getLogger("pdf_studio.reader_panel")

PAGE_GAP = 18
PAGE_PAD = 24
MAX_TK_PHOTO_CACHE = 8
MAX_LATEST_PREVIEWS = 12
PROFILE_ZOOM = os.environ.get("BATREADER_PROFILE_ZOOM") == "1"

# Middle-button auto-scroll tuning constants
AUTOSCROLL_SECONDS_PER_PAGE = 3.75
AUTOSCROLL_DEADZONE_PX = 12.0
AUTOSCROLL_MID_PX = 200.0
AUTOSCROLL_MAX_MULT = 1.0
AUTOSCROLL_TICK_MS = 16


def compute_autoscroll_speed(dy_px: float, viewport_h_px: float) -> float:
    """Return signed auto-scroll speed (px/s) for vertical distance dy_px from anchor."""
    dist = abs(dy_px)
    if dist <= AUTOSCROLL_DEADZONE_PX:
        return 0.0
    base = max(1.0, float(viewport_h_px)) / AUTOSCROLL_SECONDS_PER_PAGE
    if dist <= AUTOSCROLL_MID_PX:
        t = (dist - AUTOSCROLL_DEADZONE_PX) / max(1e-6, AUTOSCROLL_MID_PX - AUTOSCROLL_DEADZONE_PX)
        mag = base * t
    else:
        mag = base * AUTOSCROLL_MAX_MULT
    return mag if dy_px > 0 else -mag

EDGE_HIGHLIGHT_COLORS: List[Tuple[str, str]] = [
    ("Yellow", "#FFFF99"),
    ("Green", "#A5D6A7"),
    ("Blue", "#80DEEA"),
    ("Pink", "#F48FB1"),
]


def merge_line_rects(
    rects: List[Tuple[float, float, float, float]],
) -> List[Tuple[float, float, float, float]]:
    """Merge selected word bounding boxes on the same text line into one rect per line."""
    if not rects:
        return []
    ordered = sorted(rects, key=lambda r: ((r[1] + r[3]) * 0.5, r[0]))
    lines: List[List[Tuple[float, float, float, float]]] = []
    for r in ordered:
        x0, y0, x1, y1 = min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3])
        if x1 <= x0 or y1 <= y0:
            continue
        cy = (y0 + y1) * 0.5
        h = y1 - y0
        placed = False
        for line in lines:
            l_cy = sum((lr[1] + lr[3]) * 0.5 for lr in line) / len(line)
            l_h = max(lr[3] - lr[1] for lr in line)
            if abs(cy - l_cy) <= max(h, l_h) * 0.5:
                line.append((x0, y0, x1, y1))
                placed = True
                break
        if not placed:
            lines.append([(x0, y0, x1, y1)])

    merged: List[Tuple[float, float, float, float]] = []
    for line in lines:
        lx0 = min(r[0] for r in line)
        ly0 = min(r[1] for r in line)
        lx1 = max(r[2] for r in line)
        ly1 = max(r[3] for r in line)
        merged.append((lx0, ly0, lx1, ly1))
    return merged


def select_words_reading_order(
    words: List[Tuple[float, float, float, float, str]],
    start_pt: Tuple[float, float],
    end_pt: Tuple[float, float],
) -> Tuple[List[Tuple[float, float, float, float]], str]:
    """Select words in reading order between start_pt and end_pt using PyMuPDF word ordering."""
    if not words:
        return ([], "")

    def _dist_sq(w: Tuple[float, float, float, float, str], pt: Tuple[float, float]) -> float:
        wx0, wy0, wx1, wy1 = w[0], w[1], w[2], w[3]
        px, py = pt
        dx = 0.0 if wx0 <= px <= wx1 else min(abs(px - wx0), abs(px - wx1))
        dy = 0.0 if wy0 <= py <= wy1 else min(abs(py - wy0), abs(py - wy1))
        return dx * dx + dy * dy

    i0 = min(range(len(words)), key=lambda i: _dist_sq(words[i], start_pt))
    i1 = min(range(len(words)), key=lambda i: _dist_sq(words[i], end_pt))
    lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
    chosen = words[lo : hi + 1]
    return ([(w[0], w[1], w[2], w[3]) for w in chosen], " ".join(w[4] for w in chosen))


class ReaderPanel(ctk.CTkFrame):
    """Continuous-scroll PDF viewing & editing canvas with search bar and Bengali translation panel."""

    def __init__(
        self,
        master: tk.Widget,
        tool_state: ToolState,
        on_page_changed: Optional[Callable[[int], None]] = None,
        on_zoom_changed: Optional[Callable[[float], None]] = None,
        on_annotations_changed: Optional[Callable[[], None]] = None,
        on_ai_summarize: Optional[Callable[[str, bool], None]] = None,
        on_export_page_image: Optional[Callable[[int], None]] = None,
        on_focus_gained: Optional[Callable[["ReaderPanel"], None]] = None,
    ) -> None:
        super().__init__(master, fg_color=COLORS["bg"], corner_radius=0)
        self.tool_state = tool_state
        self.on_page_changed = on_page_changed
        self.on_zoom_changed = on_zoom_changed
        self.on_annotations_changed = on_annotations_changed
        self.on_ai_summarize = on_ai_summarize
        self.on_export_page_image = on_export_page_image
        self.on_focus_gained = on_focus_gained

        self.doc: Optional[PDFDocumentWrapper] = None
        self.current_page: int = 0
        self.zoom: float = 1.0
        self.reading_mode: str = "dark"
        self.split_flip_enabled: bool = False

        self._render_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="PDFRender")
        self._render_gen: int = 0

        # Continuous scroll virtual layout: [(ox, oy, w_px, h_px), ...]
        self._page_layouts: List[Tuple[float, float, int, int]] = []
        self._total_scroll_w: int = 1
        self._total_scroll_h: int = 1

        # Bounded caches for visible pages
        self._page_photos: OrderedDict[Tuple[int, int, str], Tuple[Image.Image, ImageTk.PhotoImage]] = OrderedDict()
        self._pending_renders: Set[Tuple[int, int, str]] = set()
        self._drawn_pages: Set[int] = set()
        self._drawn_rendered: Set[int] = set()
        self._overlay_photos: Dict[int, ImageTk.PhotoImage] = {}
        self._embedded_photos: List[ImageTk.PhotoImage] = []
        self._preview_photos: List[ImageTk.PhotoImage] = []
        self._zoom_render_job: Optional[str] = None
        self._redraw_job: Optional[str] = None
        self._last_layout_size: Tuple[int, int] = (0, 0)
        self.fit_width_active: bool = False
        self._page_sizes_pt: List[Tuple[float, float]] = []
        self._last_zoom_ts: float = 0.0
        self._latest_by_page: OrderedDict[Tuple[int, str], Tuple[int, Image.Image]] = OrderedDict()
        self._word_boxes_cache: Dict[int, List[Tuple[float, float, float, float, str]]] = {}

        # Selection / Search / TTS highlight state
        self._selected_word_page: Optional[int] = None
        self._selected_word_rects: List[Tuple[float, float, float, float]] = []
        self._selected_text: str = ""
        self._search_matches: List[Tuple[int, Tuple[float, float, float, float]]] = []
        self._search_index: int = -1
        self._tts_page: Optional[int] = None
        self._tts_rects: List[Tuple[float, float, float, float]] = []

        # Interactive drawing / manipulation state
        self._drag_mode: Optional[str] = None
        self._interact_page: int = 0
        self._drag_start_pdf: Tuple[float, float] = (0.0, 0.0)
        self._drag_start_canvas: Tuple[float, float] = (0.0, 0.0)
        self._temp_canvas_item: Optional[int] = None
        self._pen_points_pdf: List[Tuple[float, float]] = []
        self._eraser_dirty: bool = False
        self._selected_annot_id: Optional[str] = None
        self._resize_corner: Optional[str] = None
        self._orig_bbox: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._inline_editor_win: Optional[int] = None
        self._inline_widget: Optional[tk.Widget] = None

        self._flip_animating: bool = False
        self._flip_photo: Optional[ImageTk.PhotoImage] = None
        self._scroll_check_pending: bool = False
        self._configure_after_id: Optional[str] = None

        self._build_ui()

    def _build_ui(self) -> None:
        self._search_open: bool = False
        self._last_search_query: Optional[str] = None
        if not hasattr(self, "search_host"):
            self.search_host: Any = None

        # Canvas + Scrollbars Container
        self.canvas_wrap = ctk.CTkFrame(self, fg_color=COLORS["bg"], corner_radius=0)
        self.canvas_wrap.pack(fill="both", expand=True)
        self.canvas_wrap.grid_rowconfigure(0, weight=1)
        self.canvas_wrap.grid_columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(
            self.canvas_wrap,
            bg=COLORS["bg"],
            highlightthickness=0,
            bd=0,
            yscrollincrement=20,
            xscrollincrement=20,
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")

        self.v_scroll = ctk.CTkScrollbar(
            self.canvas_wrap,
            orientation="vertical",
            command=self._on_vscroll,
            fg_color=COLORS["bg"],
            button_color=COLORS["surface"],
            button_hover_color=COLORS["accent"],
        )
        self.v_scroll.grid(row=0, column=1, sticky="ns")

        self.h_scroll = ctk.CTkScrollbar(
            self.canvas_wrap,
            orientation="horizontal",
            command=self.canvas.xview,
            fg_color=COLORS["bg"],
            button_color=COLORS["surface"],
            button_hover_color=COLORS["accent"],
        )
        self.h_scroll.grid(row=1, column=0, sticky="ew")

        self.canvas.configure(
            yscrollcommand=self._on_canvas_yscroll,
            xscrollcommand=self.h_scroll.set,
        )

        # Canvas event bindings
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Control-MouseWheel>", self._on_ctrl_mousewheel)
        self.canvas.bind("<Prior>", lambda _e: self.canvas.yview_scroll(-1, "pages"))
        self.canvas.bind("<Next>", lambda _e: self.canvas.yview_scroll(1, "pages"))
        self.canvas.bind("<Up>", lambda _e: self.canvas.yview_scroll(-3, "units"))
        self.canvas.bind("<Down>", lambda _e: self.canvas.yview_scroll(3, "units"))
        self.canvas.bind("<Button-1>", self._on_mouse_down)
        self.canvas.bind("<Motion>", self._on_mouse_motion)
        self.canvas.bind("<Leave>", lambda _e: self.canvas.delete("eraser_ring"))
        self.canvas.bind("<B1-Motion>", self._on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_up)
        self.canvas.bind("<Double-Button-1>", self._on_double_click)
        self.canvas.bind("<Button-3>", self._on_right_click)
        self.canvas.bind("<Button-2>", self._on_middle_down)
        self.canvas.bind("<B2-Motion>", self._on_middle_drag)
        self.canvas.bind("<ButtonRelease-2>", self._on_middle_release)
        self.canvas.bind("<Escape>", lambda _e: self._stop_autoscroll(), add="+")
        self.canvas.bind("<FocusOut>", lambda _e: self._stop_autoscroll(), add="+")
        self.canvas.bind("<KeyPress-Delete>", lambda _e: self.delete_selected_annotation())

        # Context menu
        self._ctx_menu = tk.Menu(
            self,
            tearoff=0,
            bg=COLORS["panel"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent"],
            activeforeground=COLORS["text_primary"],
            font=font_body(),
        )

        # 3. Collapsible Bengali Translation Panel below PDF
        self.translate_panel = ctk.CTkFrame(
            self, fg_color=COLORS["panel"], height=190, corner_radius=0
        )
        t_head = ctk.CTkFrame(self.translate_panel, fg_color=COLORS["surface"], height=30)
        t_head.pack(fill="x")
        t_head.pack_propagate(False)
        ctk.CTkLabel(
            t_head,
            text="Bengali Translation (বাংলা অনুবাদ)",
            font=font_label(bold=True),
            text_color=COLORS["text_primary"],
        ).pack(side="left", padx=10)
        ctk.CTkButton(
            t_head,
            text="✕",
            width=26,
            height=22,
            fg_color="transparent",
            hover_color=COLORS["btn_hover"],
            command=self.hide_translation,
        ).pack(side="right", padx=6)
        ctk.CTkButton(
            t_head,
            text="Copy",
            width=50,
            height=22,
            fg_color=COLORS["accent"],
            font=font_body(),
            command=self._copy_translation,
        ).pack(side="right", padx=4)

        self.translate_box = ctk.CTkTextbox(
            self.translate_panel,
            font=("Nirmala UI", 12),
            fg_color=COLORS["bg"],
            text_color=COLORS["text_primary"],
            wrap="word",
        )
        self.translate_box.pack(fill="both", expand=True, padx=8, pady=6)

        self.apply_cursor()

    # ------------------------------------------------------------------
    # Public Document / Navigation / Zoom Controls
    # ------------------------------------------------------------------
    def set_document(
        self,
        doc: Optional[PDFDocumentWrapper],
        page_num: int = 0,
        zoom: float = 1.5,
        reading_mode: str = "dark",
    ) -> None:
        self._close_inline_editor(commit=False)
        self._hide_sel_toolbar()
        self._stop_autoscroll()
        self.doc = doc
        self.current_page = max(0, min(page_num, (doc.page_count - 1) if doc else 0))
        self.zoom = max(0.5, min(4.0, zoom))
        self.reading_mode = reading_mode
        self.canvas.configure(bg="#141526" if reading_mode == "dark" else COLORS["bg"])

        self._render_gen += 1
        self._page_photos.clear()
        self._pending_renders.clear()
        self._drawn_pages.clear()
        self._drawn_rendered.clear()
        self._overlay_photos.clear()
        self._word_boxes_cache.clear()
        self._latest_by_page.clear()
        self._page_sizes_pt = (
            [doc.get_page_size(pno) for pno in range(doc.page_count)] if doc is not None else []
        )
        self._selected_annot_id = None
        self._selected_word_page = None
        self._selected_word_rects.clear()
        self._selected_text = ""
        self._search_matches.clear()
        self._tts_page = None
        self._tts_rects.clear()

        if doc is None:
            self._page_layouts.clear()
            self.canvas.delete("all")
            return

        self._rebuild_layout()
        self._scroll_to_page_offset(self.current_page)
        self.redraw_canvas()

    def goto_page(self, page_num: int, y_pdf_offset: Optional[float] = None) -> None:
        if self.doc is None:
            return
        target = max(0, min(page_num, self.doc.page_count - 1))
        self._close_inline_editor(commit=True)
        self._hide_sel_toolbar()
        if getattr(self, "_autoscroll_active", False):
            self._stop_autoscroll()
            return

        old_key = (self.current_page, int(round(self.zoom * 100)), self.reading_mode)
        old_entry = self._page_photos.get(old_key)
        direction = 1 if target >= self.current_page else -1

        self.current_page = target
        self._scroll_to_page_offset(target, y_pdf_offset=y_pdf_offset)

        if self.split_flip_enabled and old_entry is not None and y_pdf_offset is None:
            self._render_with_page_flip(old_entry[0], target, direction)
        else:
            self.redraw_canvas()

        if self.on_page_changed:
            self.on_page_changed(self.current_page)

    def next_page(self) -> None:
        if self.doc and self.current_page < self.doc.page_count - 1:
            self.goto_page(self.current_page + 1)

    def prev_page(self) -> None:
        if self.doc and self.current_page > 0:
            self.goto_page(self.current_page - 1)

    def set_zoom(self, new_zoom: float, smooth: bool = False, _from_fit: bool = False) -> None:
        if not _from_fit:
            self.fit_width_active = False
        clamped = round(max(0.5, min(4.0, new_zoom)), 2)
        if abs(clamped - self.zoom) < 0.005:
            return

        if PROFILE_ZOOM:
            self._prof_zoom_t0 = time.perf_counter()
            self._prof_crisp_logged = False
        anchor_page = self.current_page
        self.zoom = clamped
        self._after_zoom_changed(anchor_page)

    def _after_zoom_changed(self, anchor_page: int) -> None:
        if self._zoom_render_job is not None:
            try:
                self.after_cancel(self._zoom_render_job)
            except Exception:
                pass
            self._zoom_render_job = None
        self._last_zoom_ts = time.monotonic()
        self._render_gen += 1
        self._pending_renders.clear()
        t_lay0 = time.perf_counter()
        self._rebuild_layout()
        t_lay_ms = (time.perf_counter() - t_lay0) * 1000.0
        self._scroll_to_page_offset(anchor_page)
        t_red0 = time.perf_counter()
        self.redraw_canvas(skip_render=True)
        t_red_ms = (time.perf_counter() - t_red0) * 1000.0
        if PROFILE_ZOOM and getattr(self, "_prof_zoom_t0", None) is not None:
            t_first_ms = (time.perf_counter() - self._prof_zoom_t0) * 1000.0
            logger.info(
                "PROFILE_ZOOM: _rebuild_layout=%.1fms redraw(skip_render=True)=%.1fms first_redraw=%.1fms",
                t_lay_ms, t_red_ms, t_first_ms,
            )
        if self.on_zoom_changed:
            self.on_zoom_changed(self.zoom)
        self._zoom_render_job = self.after(30, self._commit_zoom_render)

    def _commit_zoom_render(self) -> None:
        self._zoom_render_job = None
        if getattr(self, "_closing", False) or not self.winfo_exists():
            return
        self._render_gen += 1
        self._pending_renders.clear()
        self.redraw_canvas()

    def set_reading_mode(self, mode: str) -> None:
        self.reading_mode = mode
        self.canvas.configure(bg="#141526" if mode == "dark" else COLORS["bg"])
        self._render_gen += 1
        self._pending_renders.clear()
        self.redraw_canvas()

    def apply_cursor(self) -> None:
        if self.tool_state.active_tool != "eraser":
            self.canvas.delete("eraser_ring")
        spec = resolve_tool_cursor(self.tool_state.active_tool, self.canvas)
        if spec == getattr(self, "_last_cursor", ""):
            return
        try:
            self.canvas.configure(cursor=spec)
            self._last_cursor = spec
        except Exception:
            try:
                self.canvas.configure(cursor="arrow")
            except Exception:
                pass
            self._last_cursor = "arrow"

    def request_render(self) -> None:
        """Refresh layout & visible pages (used after structural edits, undo/redo, or resize)."""
        if self.doc is None:
            return
        self._render_gen += 1
        self._pending_renders.clear()
        self._page_photos.clear()
        self._word_boxes_cache.clear()
        self._latest_by_page.clear()
        self._page_sizes_pt = [self.doc.get_page_size(pno) for pno in range(self.doc.page_count)]
        self._rebuild_layout()
        self.redraw_canvas()

    # ------------------------------------------------------------------
    # Virtual Page Layout & Scroll Tracking
    # ------------------------------------------------------------------
    def _rebuild_layout(self) -> None:
        self._page_layouts.clear()
        if self.doc is None:
            self._total_scroll_w = 1
            self._total_scroll_h = 1
            self.canvas.configure(scrollregion=(0, 0, 1, 1))
            return

        cw = max(200, self.canvas.winfo_width())
        y = float(PAGE_PAD)
        max_w = cw

        if len(self._page_sizes_pt) != self.doc.page_count:
            self._page_sizes_pt = [self.doc.get_page_size(pno) for pno in range(self.doc.page_count)]

        for pno in range(self.doc.page_count):
            pw_pt, ph_pt = self._page_sizes_pt[pno]
            w_px = max(1, int(round(pw_pt * self.zoom)))
            h_px = max(1, int(round(ph_pt * self.zoom)))
            ox = max(float(PAGE_PAD), (cw - w_px) / 2.0)
            self._page_layouts.append((ox, y, w_px, h_px))
            max_w = max(max_w, w_px + PAGE_PAD * 2)
            y += h_px + PAGE_GAP

        total_h = max(int(y - PAGE_GAP + PAGE_PAD), self.canvas.winfo_height(), 1)
        self._total_scroll_w = int(max_w)
        self._total_scroll_h = int(total_h)
        self.canvas.configure(scrollregion=(0, 0, self._total_scroll_w, self._total_scroll_h))

    def _scroll_to_page_offset(self, page_num: int, y_pdf_offset: Optional[float] = None) -> None:
        if not (0 <= page_num < len(self._page_layouts)):
            return
        _, oy, _, _ = self._page_layouts[page_num]
        target_y = oy - 14.0
        if y_pdf_offset is not None:
            vh = max(1, self.canvas.winfo_height())
            target_y = oy + y_pdf_offset * self.zoom - vh * 0.35
        frac = max(0.0, min(1.0, target_y / max(1, self._total_scroll_h)))
        self.canvas.yview_moveto(frac)

    def _on_vscroll(self, *args) -> None:
        self.canvas.yview(*args)
        self._schedule_scroll_sync()

    def _on_canvas_yscroll(self, first: str, last: str) -> None:
        self.v_scroll.set(first, last)
        self._schedule_scroll_sync()

    def _schedule_scroll_sync(self) -> None:
        if self._scroll_check_pending or self.doc is None:
            return
        self._scroll_check_pending = True
        self.after(16, self._process_scroll_sync)

    def _process_scroll_sync(self) -> None:
        if time.monotonic() - self._last_zoom_ts < 0.12:
            self._scroll_check_pending = False
            return
        self._scroll_check_pending = False
        if self.doc is None or not self._page_layouts or self._flip_animating:
            return

        vis = self._get_visible_pages(margin=120)
        best = self._detect_primary_visible_page()
        if best is not None and best != self.current_page:
            self.current_page = best
            if self.on_page_changed:
                self.on_page_changed(best)

        # Only redraw canvas if new pages entered viewport or unrendered pages need queuing
        zoom_pct = int(round(self.zoom * 100))
        needs_redraw = set(vis) != self._drawn_pages
        if not needs_redraw:
            for pno in vis:
                key = (pno, zoom_pct, self.reading_mode)
                if key in self._page_photos and pno not in self._drawn_rendered:
                    needs_redraw = True
                    break
        if needs_redraw:
            self.redraw_canvas()
        else:
            self._queue_missing_visible_pages(vis)

    def _get_visible_pages(self, margin: int = 80) -> List[int]:
        if not self._page_layouts:
            return []
        y0 = self.canvas.canvasy(0) - margin
        ch = max(200, self.canvas.winfo_height())
        y1 = self.canvas.canvasy(ch) + margin

        # Binary search starting page for fast 1000-page PDFs
        lo, hi = 0, len(self._page_layouts) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            _, oy, _, h = self._page_layouts[mid]
            if oy + h < y0:
                lo = mid + 1
            else:
                hi = mid

        vis: List[int] = []
        for idx in range(lo, len(self._page_layouts)):
            _, oy, _, h = self._page_layouts[idx]
            if oy > y1:
                break
            if oy + h >= y0:
                vis.append(idx)
        return vis or [min(self.current_page, len(self._page_layouts) - 1)]

    def _detect_primary_visible_page(self) -> Optional[int]:
        if not self._page_layouts:
            return None
        ch = max(1, self.canvas.winfo_height())
        vt = self.canvas.canvasy(0)
        vb = self.canvas.canvasy(ch)
        best_p: Optional[int] = None
        best_overlap = -1.0
        for idx in self._get_visible_pages(margin=0):
            _, oy, _, h = self._page_layouts[idx]
            overlap = min(vb, oy + h) - max(vt, oy)
            if overlap > best_overlap:
                best_overlap = overlap
                best_p = idx
        return best_p

    # ------------------------------------------------------------------
    # Background Rendering & Page Flip Animation
    # ------------------------------------------------------------------
    def _queue_missing_visible_pages(self, vis_pages: List[int]) -> None:
        if self.doc is None:
            return
        doc = self.doc
        zoom = self.zoom
        zoom_pct = int(round(zoom * 100))
        mode = self.reading_mode
        gen = self._render_gen

        # Visible pages + 1 lookahead below/above
        targets = list(vis_pages)
        if vis_pages:
            nxt = vis_pages[-1] + 1
            prv = vis_pages[0] - 1
            if nxt < doc.page_count:
                targets.append(nxt)
            if prv >= 0:
                targets.append(prv)

        for pno in targets:
            key = (pno, zoom_pct, mode)
            if key in self._page_photos or key in self._pending_renders:
                continue
            self._pending_renders.add(key)

            def worker(p=pno, k=key) -> None:
                try:
                    if gen != self._render_gen or doc.is_closed:
                        self._pending_renders.discard(k)
                        return
                    t_r0 = time.perf_counter()
                    img = doc.render_page(p, zoom=zoom, reading_mode=mode)
                    t_r_ms = (time.perf_counter() - t_r0) * 1000.0
                    words = self._word_boxes_cache.get(p)
                    if gen == self._render_gen:
                        try:
                            self.after(0, lambda: self._on_page_rendered(p, k, img, words, gen))
                        except RuntimeError:
                            pass
                    if words is None and gen == self._render_gen and not doc.is_closed:
                        def _text_worker(pno=p, g=gen) -> None:
                            try:
                                if g != self._render_gen or doc.is_closed:
                                    return
                                computed_words = doc.get_word_boxes(pno)
                                if g == self._render_gen:
                                    try:
                                        self.after(
                                            0,
                                            lambda pn=pno, w=computed_words, gg=g: self._store_word_boxes(pn, w, gg),
                                        )
                                    except RuntimeError:
                                        pass
                            except Exception:
                                pass

                        if not hasattr(self, "_text_executor"):
                            from concurrent.futures import ThreadPoolExecutor
                            self._text_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="PDFText")
                        self._text_executor.submit(_text_worker)
                    elif PROFILE_ZOOM:
                        logger.info("PROFILE_ZOOM: p.%s render_page=%.1fms get_word_boxes=cached", p + 1, t_r_ms)
                except DocumentClosedError:
                    self._pending_renders.discard(k)
                    return
                except Exception as exc:
                    if gen != self._render_gen:
                        return
                    self._pending_renders.discard(k)
                    msg = str(exc)
                    if "main loop" not in msg:
                        logger.exception("Page render failed for p.%s: %s", p + 1, exc)

            self._render_executor.submit(worker)

    def _store_word_boxes(
        self,
        page_num: int,
        words: List[Tuple[float, float, float, float, str]],
        gen: int,
    ) -> None:
        if gen != self._render_gen or not self.winfo_exists():
            return
        self._word_boxes_cache[page_num] = words
        if len(self._word_boxes_cache) > 12:
            for k in list(self._word_boxes_cache.keys())[:-12]:
                self._word_boxes_cache.pop(k, None)

    def _on_page_rendered(
        self,
        page_num: int,
        key: Tuple[int, int, str],
        img: Image.Image,
        words: Optional[List[Tuple[float, float, float, float, str]]],
        gen: int,
    ) -> None:
        self._pending_renders.discard(key)
        if gen != self._render_gen or not self.winfo_exists():
            return

        t_p0 = time.perf_counter()
        photo = ImageTk.PhotoImage(img)
        t_p_ms = (time.perf_counter() - t_p0) * 1000.0
        if PROFILE_ZOOM:
            logger.info("PROFILE_ZOOM: p.%s ImageTk.PhotoImage=%.1fms", page_num + 1, t_p_ms)
            if not getattr(self, "_prof_crisp_logged", True) and getattr(self, "_prof_zoom_t0", None) is not None and page_num in self._get_visible_pages(margin=120):
                self._prof_crisp_logged = True
                logger.info(
                    "PROFILE_ZOOM: start->first_crisp=%.1fms",
                    (time.perf_counter() - self._prof_zoom_t0) * 1000.0,
                )
        self._page_photos[key] = (img, photo)
        self._page_photos.move_to_end(key)
        while len(self._page_photos) > MAX_TK_PHOTO_CACHE:
            self._page_photos.popitem(last=False)
        latest_key = (page_num, key[2])
        self._latest_by_page[latest_key] = (key[1], img)
        self._latest_by_page.move_to_end(latest_key)
        while len(self._latest_by_page) > MAX_LATEST_PREVIEWS:
            self._latest_by_page.popitem(last=False)

        if words is not None:
            self._word_boxes_cache[page_num] = words
            if len(self._word_boxes_cache) > 12:
                for k in list(self._word_boxes_cache.keys())[:-12]:
                    self._word_boxes_cache.pop(k, None)

        if page_num in self._get_visible_pages(margin=120):
            if getattr(self, "_redraw_job", None) is None:
                self._redraw_job = self.after(40, self._run_coalesced_redraw)

    def _run_coalesced_redraw(self) -> None:
        self._redraw_job = None
        if getattr(self, "_closing", False) or not self.winfo_exists():
            return
        self.redraw_canvas()

    def _render_with_page_flip(self, old_img: Image.Image, target_page: int, direction: int) -> None:
        """Feature 6: Smooth CSS-style page turn animation via Pillow frame interpolation."""
        if self.doc is None:
            return
        doc = self.doc
        zoom = self.zoom
        mode = self.reading_mode
        gen = self._render_gen

        def worker() -> None:
            try:
                new_img = doc.render_page(target_page, zoom=zoom, reading_mode=mode)
                words = doc.get_word_boxes(target_page)
                if gen == self._render_gen:
                    try:
                        self.after(
                            0,
                            lambda: self._play_flip_frames(
                                old_img, new_img, words, target_page, direction, gen
                            ),
                        )
                    except RuntimeError:
                        pass
            except Exception as exc:
                logger.warning("Flip render failed: %s", exc)
                try:
                    self.after(0, self.redraw_canvas)
                except RuntimeError:
                    pass

        self._render_executor.submit(worker)

    def _play_flip_frames(
        self,
        old_img: Image.Image,
        new_img: Image.Image,
        words: List[Tuple[float, float, float, float, str]],
        target_page: int,
        direction: int,
        gen: int,
    ) -> None:
        if gen != self._render_gen or not self.winfo_exists():
            return
        if not (0 <= target_page < len(self._page_layouts)):
            self.redraw_canvas()
            return

        ox, oy, _, _ = self._page_layouts[target_page]
        w, h = new_img.size
        old_resized = old_img.resize((w, h), Image.Resampling.BILINEAR) if old_img.size != (w, h) else old_img
        total_frames = 8
        self._flip_animating = True

        def draw_frame(idx: int) -> None:
            if gen != self._render_gen or not self.winfo_exists():
                self._flip_animating = False
                return
            t = idx / total_frames
            frame = Image.new("RGB", (w, h), (26, 26, 46))
            if t < 0.5:
                prog = 1.0 - (t * 2.0)
                fold_w = max(2, int(w * prog))
                sliced = old_resized.resize((fold_w, h), Image.Resampling.BILINEAR)
                shade = int(45 * (1.0 - prog))
                if shade > 0:
                    overlay = Image.new("RGB", (fold_w, h), (0, 0, 0))
                    sliced = Image.blend(sliced, overlay, min(0.45, shade / 255.0))
                x_pos = 0 if direction > 0 else (w - fold_w)
                frame.paste(new_img, (0, 0))
                frame.paste(sliced, (x_pos, 0))
            else:
                prog = (t - 0.5) * 2.0
                fold_w = max(2, int(w * prog))
                sliced = new_img.resize((fold_w, h), Image.Resampling.BILINEAR)
                x_pos = (w - fold_w) if direction > 0 else 0
                frame.paste(old_resized, (0, 0))
                frame.paste(sliced, (x_pos, 0))

            self._flip_photo = ImageTk.PhotoImage(frame)
            self.canvas.delete("all")
            self.canvas.create_image(ox, oy, anchor="nw", image=self._flip_photo)
            if idx < total_frames:
                self.after(16, lambda: draw_frame(idx + 1))
            else:
                self._flip_animating = False
                key = (target_page, int(round(self.zoom * 100)), self.reading_mode)
                self._on_page_rendered(target_page, key, new_img, words, gen)

        draw_frame(1)

    def fit_width_zoom(self) -> Optional[float]:
        """Zoom at which the current page exactly fills the canvas width. None if not computable."""
        if self.doc is None:
            return None
        cw = self.canvas.winfo_width()
        if cw < 120:
            return None
        if len(self._page_sizes_pt) != self.doc.page_count:
            self._page_sizes_pt = [self.doc.get_page_size(p) for p in range(self.doc.page_count)]
        idx = max(0, min(self.current_page, len(self._page_sizes_pt) - 1))
        page_w_pt = self._page_sizes_pt[idx][0]
        if page_w_pt <= 0:
            return None
        return round(max(0.5, min(4.0, (cw - 2 * PAGE_PAD) / page_w_pt)), 2)

    def fit_width(self, enable_auto: bool = True) -> None:
        """Fit page width to this pane now. While fit_width_active is True it re-fits after every resize."""
        z = self.fit_width_zoom()
        if z is None:
            return
        self.fit_width_active = enable_auto
        if abs(z - self.zoom) < 0.005:
            self.relayout_now()
        else:
            self.set_zoom(z, _from_fit=True)

    def _clamp_xview(self) -> None:
        """Reset horizontal scroll to 0 when content fits, otherwise clamp it into the valid range."""
        try:
            cw = max(1, self.canvas.winfo_width())
            if self._total_scroll_w <= cw:
                self.canvas.xview_moveto(0.0)
            else:
                first, _last = self.canvas.xview()
                max_first = max(0.0, 1.0 - cw / float(self._total_scroll_w))
                self.canvas.xview_moveto(max(0.0, min(first, max_first)))
        except tk.TclError:
            pass

    def relayout_now(self) -> None:
        """Synchronously re-layout for the current canvas size (used by panel animations)."""
        if self.doc is None or not self.winfo_exists():
            return
        if self._configure_after_id is not None:
            try:
                self.after_cancel(self._configure_after_id)
            except Exception:
                pass
            self._configure_after_id = None
        self._apply_configure()

    def _on_canvas_configure(self, _event=None) -> None:
        if self.doc is None or self._flip_animating or not self.winfo_exists():
            return
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        lw, lh = self._last_layout_size
        if abs(w - lw) < 2 and abs(h - lh) < 2:
            return
        if self._configure_after_id is not None:
            try:
                self.after_cancel(self._configure_after_id)
            except Exception:
                pass
        self._configure_after_id = self.after(120, self._apply_configure)

    def _apply_configure(self) -> None:
        self._configure_after_id = None
        if self.doc is None or self._flip_animating or not self.winfo_exists():
            return
        self._last_layout_size = (self.canvas.winfo_width(), self.canvas.winfo_height())
        if self.fit_width_active:
            z = self.fit_width_zoom()
            if z is not None and abs(z - self.zoom) >= 0.01:
                self.set_zoom(z, _from_fit=True)
                self._clamp_xview()
                return
        anchor = self.current_page
        self._rebuild_layout()
        self._scroll_to_page_offset(anchor)
        self._clamp_xview()
        self.redraw_canvas()

    # ------------------------------------------------------------------
    # Multi-page Coordinate Transforms
    # ------------------------------------------------------------------
    def _canvas_to_pdf_page(self, cx_ev: float, cy_ev: float) -> Tuple[int, float, float]:
        canvas_x = self.canvas.canvasx(cx_ev)
        canvas_y = self.canvas.canvasy(cy_ev)
        if not self._page_layouts:
            return (0, 0.0, 0.0)

        best_p = self.current_page
        best_dist = float("inf")
        for idx, (ox, oy, _, h_px) in enumerate(self._page_layouts):
            if oy <= canvas_y <= oy + h_px:
                best_p = idx
                break
            dist = min(abs(canvas_y - oy), abs(canvas_y - (oy + h_px)))
            if dist < best_dist:
                best_dist = dist
                best_p = idx

        ox, oy, _, _ = self._page_layouts[best_p]
        return (best_p, (canvas_x - ox) / self.zoom, (canvas_y - oy) / self.zoom)

    def _canvas_to_pdf_for_page(self, cx_ev: float, cy_ev: float, page_num: int) -> Tuple[float, float]:
        canvas_x = self.canvas.canvasx(cx_ev)
        canvas_y = self.canvas.canvasy(cy_ev)
        if 0 <= page_num < len(self._page_layouts):
            ox, oy, _, _ = self._page_layouts[page_num]
            return ((canvas_x - ox) / self.zoom, (canvas_y - oy) / self.zoom)
        return (0.0, 0.0)

    def _pdf_to_canvas(self, page_num: int, px: float, py: float) -> Tuple[float, float]:
        if 0 <= page_num < len(self._page_layouts):
            ox, oy, _, _ = self._page_layouts[page_num]
            return (ox + px * self.zoom, oy + py * self.zoom)
        return (px * self.zoom, py * self.zoom)

    # ------------------------------------------------------------------
    # Redraw Visible Pages + RGBA Overlays + Vector Annotations
    # ------------------------------------------------------------------
    def redraw_canvas(self, skip_render: bool = False) -> None:
        if self.doc is None or not self._page_layouts or self._flip_animating:
            return

        self.canvas.delete("all")
        self._embedded_photos.clear()
        self._overlay_photos.clear()
        self._preview_photos.clear()

        vis_pages = self._get_visible_pages(margin=120)
        fast_pages = set(self._get_visible_pages(margin=0)) if skip_render else set(vis_pages)
        self._drawn_pages = set(vis_pages)
        self._drawn_rendered = set()

        zoom_pct = int(round(self.zoom * 100))
        paper_bg = {"dark": "#1e1e2e", "sepia": "#f4ecd8", "light": "#ffffff"}.get(
            self.reading_mode, "#1e1e2e"
        )
        border_col = "#2e3554" if self.reading_mode == "dark" else COLORS["border"]

        for pno in vis_pages:
            ox, oy, pw, ph = self._page_layouts[pno]

            # Shadow behind PDF page
            self.canvas.create_rectangle(
                ox + 5, oy + 5, ox + pw + 5, oy + ph + 5,
                fill="#0b0c16", outline="", tags=("shadow", f"p_{pno}"),
            )

            key = (pno, zoom_pct, self.reading_mode)
            entry = self._page_photos.get(key)
            annots = self.doc.annotations.get_page_annotations(pno)
            use_multiply = self.reading_mode in ("light", "sepia") and entry is not None and any(
                isinstance(a, HighlightAnnot) for a in annots
            )

            if entry is not None:
                self._page_photos.move_to_end(key)
                self._drawn_rendered.add(pno)
                if use_multiply:
                    page_copy = entry[0].copy()
                    hl_groups = [
                        (
                            [(r[0] * self.zoom, r[1] * self.zoom, r[2] * self.zoom, r[3] * self.zoom) for r in item.rects],
                            item.color,
                            item.opacity,
                        )
                        for item in annots
                        if isinstance(item, HighlightAnnot)
                    ]
                    if hl_groups:
                        apply_highlights_multiply(page_copy, hl_groups)
                    hl_tk = ImageTk.PhotoImage(page_copy)
                    self._preview_photos.append(hl_tk)
                    self.canvas.create_image(ox, oy, anchor="nw", image=hl_tk, tags=("page", f"p_{pno}"))
                else:
                    self.canvas.create_image(ox, oy, anchor="nw", image=entry[1], tags=("page", f"p_{pno}"))
            else:
                preview_pil = None
                if pno in fast_pages:
                    latest_key = (pno, self.reading_mode)
                    latest = self._latest_by_page.get(latest_key)
                    if latest is not None:
                        self._latest_by_page.move_to_end(latest_key)
                        preview_pil = latest[1]
                if preview_pil is not None:
                    resample = Image.Resampling.NEAREST if skip_render else Image.Resampling.BILINEAR
                    scaled = preview_pil.resize((max(1, pw), max(1, ph)), resample)
                    preview_tk = ImageTk.PhotoImage(scaled)
                    self._preview_photos.append(preview_tk)
                    self.canvas.create_image(ox, oy, anchor="nw", image=preview_tk, tags=("page", f"p_{pno}"))
                else:
                    # Instant crisp placeholder so 60fps scroll never stalls
                    self.canvas.create_rectangle(
                        ox, oy, ox + pw, oy + ph,
                        fill=paper_bg, outline="", tags=("placeholder", f"p_{pno}"),
                    )
                    self.canvas.create_text(
                        ox + pw / 2,
                        oy + ph / 2,
                        text=f"Loading page {pno + 1}...",
                        fill=COLORS["text_secondary"],
                        font=font_body(),
                    )

            self.canvas.create_rectangle(
                ox - 1, oy - 1, ox + pw + 1, oy + ph + 1,
                outline=border_col, width=1, tags=("page_border", f"p_{pno}"),
            )

            # Build RGBA overlay only if this page actually has alpha-blended items
            has_search = any(m_pno == pno for m_pno, _ in self._search_matches)
            has_sel = self._selected_word_page == pno and bool(self._selected_word_rects)
            has_tts = self._tts_page == pno and bool(self._tts_rects)
            has_alpha_annot = any(
                (isinstance(a, HighlightAnnot) and not use_multiply)
                or (isinstance(a, ShapeAnnot) and a.fill_color and a.fill_opacity > 0.01 and a.shape_type in ("rect", "ellipse"))
                for a in annots
            )

            if has_search or has_sel or has_tts or has_alpha_annot:
                ops: List[Tuple[int, float, float, float, float, int, int, int, int]] = []

                for idx, (m_pno, r) in enumerate(self._search_matches):
                    if m_pno != pno:
                        continue
                    is_active = idx == self._search_index
                    fr, fg, fb, fa = (255, 152, 0, 130) if is_active else (255, 235, 59, 110)
                    ops.append((0, r[0] * self.zoom, r[1] * self.zoom, r[2] * self.zoom, r[3] * self.zoom, fr, fg, fb, fa))

                if has_sel:
                    for r in self._selected_word_rects:
                        ops.append((0, r[0] * self.zoom, r[1] * self.zoom, r[2] * self.zoom, r[3] * self.zoom, 66, 165, 245, 95))

                if has_tts:
                    for r in self._tts_rects:
                        ops.append((0, r[0] * self.zoom, r[1] * self.zoom, r[2] * self.zoom, r[3] * self.zoom, 233, 69, 96, 85))

                for item in annots:
                    if isinstance(item, HighlightAnnot) and not use_multiply:
                        fr, fg, fb, fa = hex_to_rgba_int(item.color, item.opacity)
                        for r in item.rects:
                            ops.append((
                                0,
                                min(r[0], r[2]) * self.zoom,
                                min(r[1], r[3]) * self.zoom,
                                max(r[0], r[2]) * self.zoom,
                                max(r[1], r[3]) * self.zoom,
                                fr, fg, fb, fa,
                            ))
                    elif isinstance(item, ShapeAnnot) and item.fill_color and item.fill_opacity > 0.01:
                        if item.shape_type in ("rect", "ellipse"):
                            fr, fg, fb, fa = hex_to_rgba_int(item.fill_color, item.fill_opacity)
                            kind = 0 if item.shape_type == "rect" else 1
                            ops.append((
                                kind,
                                min(item.x0, item.x1) * self.zoom,
                                min(item.y0, item.y1) * self.zoom,
                                max(item.x0, item.x1) * self.zoom,
                                max(item.y0, item.y1) * self.zoom,
                                fr, fg, fb, fa,
                            ))

                if ops:
                    try:
                        import batfx_dark as _bd
                    except Exception:
                        _bd = None
                    if _bd is None or not hasattr(_bd, "paint_overlay"):
                        if not getattr(self, "_overlay_missing_warned", False):
                            self._overlay_missing_warned = True
                            logger.warning("batfx_dark.paint_overlay missing; skipping overlay")
                    else:
                        ov_res = _bd.paint_overlay(max(1, pw), max(1, ph), ops)
                        if ov_res is not None:
                            obx, oby, obw, obh, obytes = ov_res
                            ov_img = Image.frombytes("RGBA", (obw, obh), obytes)
                            o_photo = ImageTk.PhotoImage(ov_img)
                            self._overlay_photos[pno] = o_photo
                            self.canvas.create_image(ox + obx, oy + oby, anchor="nw", image=o_photo, tags="overlay")

            for item in annots:
                self._draw_annotation_item(item)

            if self._selected_annot_id:
                sel = self.doc.annotations.get_by_id(self._selected_annot_id)
                if sel and sel.page == pno:
                    self._draw_selection_handles(sel)

        if self._drag_mode == "select_text":
            self._draw_live_selection()

        if not skip_render:
            self._queue_missing_visible_pages(vis_pages)

    def _draw_live_selection(self) -> None:
        self.canvas.delete("sel_live")
        pno = self._selected_word_page
        if pno is None or not self._selected_word_rects:
            return
        if not (0 <= pno < len(self._page_layouts)):
            return
        ox, oy, _, _ = self._page_layouts[pno]
        z = self.zoom
        for wx0, wy0, wx1, wy1 in self._selected_word_rects:
            self.canvas.create_rectangle(
                ox + wx0 * z,
                oy + wy0 * z,
                ox + wx1 * z,
                oy + wy1 * z,
                fill="#42a5f5",
                stipple="gray50",
                outline="#42a5f5",
                width=1,
                tags="sel_live",
            )
        self.canvas.tag_raise("sel_live")

    def _flush_live_selection(self, draw: bool = True) -> None:
        self._sel_live_job = None
        pending = getattr(self, "_sel_live_pending", None)
        self._sel_live_pending = None
        if pending is None:
            return
        pno, px, py = pending
        words = self._word_boxes_cache.get(pno, [])
        chosen_rects, chosen_text = select_words_reading_order(
            words, self._drag_start_pdf, (px, py)
        )
        self._selected_word_page = pno
        self._selected_word_rects = chosen_rects
        self._selected_text = chosen_text
        if draw:
            self._draw_live_selection()

    def _draw_annotation_item(self, item: AnyAnnotation) -> None:
        z = self.zoom
        pno = item.page
        if isinstance(item, PenStrokeAnnot):
            if len(item.points) >= 2:
                smoothed = (
                    smooth_bezier_points(item.points, steps_per_segment=4)
                    if len(item.points) <= 300
                    else item.points
                )
                flat: List[float] = []
                for px, py in smoothed:
                    cx, cy = self._pdf_to_canvas(pno, px, py)
                    flat.extend((cx, cy))
                self.canvas.create_line(
                    *flat,
                    fill=item.color,
                    width=max(1.0, item.width * z),
                    capstyle=tk.ROUND,
                    joinstyle=tk.ROUND,
                    smooth=True,
                )

        elif isinstance(item, ShapeAnnot):
            x0, y0 = self._pdf_to_canvas(pno, item.x0, item.y0)
            x1, y1 = self._pdf_to_canvas(pno, item.x1, item.y1)
            w = max(1.0, item.stroke_width * z)
            if item.shape_type == "rect":
                self.canvas.create_rectangle(
                    min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1),
                    outline=item.border_color, width=w,
                )
            elif item.shape_type == "ellipse":
                self.canvas.create_oval(
                    min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1),
                    outline=item.border_color, width=w,
                )
            elif item.shape_type == "line":
                self.canvas.create_line(x0, y0, x1, y1, fill=item.border_color, width=w, capstyle=tk.ROUND)
            elif item.shape_type == "arrow":
                self.canvas.create_line(
                    x0, y0, x1, y1,
                    fill=item.border_color,
                    width=w,
                    arrow=tk.LAST,
                    arrowshape=(10 + w * 2, 13 + w * 2, 5 + w),
                )

        elif isinstance(item, ImageAnnot):
            if not getattr(item, "visible", True):
                return
            try:
                pil = Image.open(io.BytesIO(item.image_bytes)).convert("RGBA")
                tw = max(4, int(round(item.width * z)))
                th = max(4, int(round(item.height * z)))
                resized = pil.resize((tw, th), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(resized)
                self._embedded_photos.append(photo)
                cx, cy = self._pdf_to_canvas(pno, item.x, item.y)
                self.canvas.create_image(cx, cy, anchor="nw", image=photo)
            except Exception as exc:
                logger.warning("Failed rendering embedded image: %s", exc)

        elif isinstance(item, TextBoxAnnot):
            cx, cy = self._pdf_to_canvas(pno, item.x, item.y)
            style_parts = []
            if item.bold:
                style_parts.append("bold")
            if item.italic:
                style_parts.append("italic")
            if item.underline:
                style_parts.append("underline")
            font_spec = (item.font_family, max(6, int(round(item.font_size * z))), " ".join(style_parts))
            self.canvas.create_text(
                cx,
                cy,
                anchor="nw",
                text=item.text,
                fill=item.color,
                font=font_spec,
                width=max(40, item.width * z),
            )

        elif isinstance(item, StickyNoteAnnot):
            cx, cy = self._pdf_to_canvas(pno, item.x, item.y)
            if item.collapsed:
                sz = item.ICON_SIZE * z
                self.canvas.create_rectangle(
                    cx, cy, cx + sz, cy + sz,
                    fill="#FFF59D", outline="#FBC02D", width=2,
                )
                self.canvas.create_line(cx + 4, cy + sz * 0.35, cx + sz - 4, cy + sz * 0.35, fill="#795548", width=1.5)
                self.canvas.create_line(cx + 4, cy + sz * 0.60, cx + sz - 6, cy + sz * 0.60, fill="#795548", width=1.5)
            else:
                w = item.width * z
                h = item.height * z
                self.canvas.create_rectangle(
                    cx, cy, cx + w, cy + h,
                    fill="#FFF9C4", outline="#FBC02D", width=2,
                )
                self.canvas.create_rectangle(
                    cx, cy, cx + w, cy + 18 * z,
                    fill="#FFEE58", outline="#FBC02D", width=1,
                )
                self.canvas.create_text(
                    cx + 6 * z, cy + 9 * z, anchor="w",
                    text="📝 Note",
                    fill="#5d4037",
                    font=("Segoe UI", max(7, int(8 * z)), "bold"),
                )
                self.canvas.create_text(
                    cx + 6 * z,
                    cy + 24 * z,
                    anchor="nw",
                    text=item.text or "(empty note)",
                    fill="#212121",
                    font=("Segoe UI", max(8, int(10 * z))),
                    width=max(40, w - 12 * z),
                )

    def _draw_selection_handles(self, item: AnyAnnotation) -> None:
        x0, y0, x1, y1 = item.bounding_box()
        cx0, cy0 = self._pdf_to_canvas(item.page, x0, y0)
        cx1, cy1 = self._pdf_to_canvas(item.page, x1, y1)
        self.canvas.create_rectangle(
            cx0 - 2, cy0 - 2, cx1 + 2, cy1 + 2,
            outline="#4fc3f7", width=1.5, dash=(4, 3),
        )
        if isinstance(item, (ImageAnnot, ShapeAnnot)):
            hs = 5
            for hx, hy in ((cx0, cy0), (cx1, cy0), (cx0, cy1), (cx1, cy1)):
                self.canvas.create_rectangle(
                    hx - hs, hy - hs, hx + hs, hy + hs,
                    fill="#ffffff", outline="#0f3460", width=1.5,
                )

    # ------------------------------------------------------------------
    # Mouse & Tool Interactions (Across Any Page)
    # ------------------------------------------------------------------
    def _is_point_over_text(self, pno: int, px: float, py: float, pad: float = 3.0) -> bool:
        if self.doc is None:
            return False
        if pno not in self._word_boxes_cache:
            self._word_boxes_cache[pno] = self.doc.get_word_boxes(pno)
        for wx0, wy0, wx1, wy1, _ in self._word_boxes_cache[pno]:
            if (wx0 - pad) <= px <= (wx1 + pad) and (wy0 - pad) <= py <= (wy1 + pad):
                return True
        return False

    def _on_mouse_motion(self, event: tk.Event) -> None:
        if self.doc is None or self._drag_mode is not None:
            return
        if self.tool_state.active_tool == "eraser":
            self._draw_eraser_ring(event.x, event.y)
            return
        self.canvas.delete("eraser_ring")
        if self.tool_state.active_tool != "arrow":
            return
        pno, px, py = self._canvas_to_pdf_page(event.x, event.y)
        if self.doc.annotations.find_topmost_at(pno, px, py) is not None:
            self.canvas.configure(cursor="hand2")
        elif self._is_point_over_text(pno, px, py):
            self.canvas.configure(cursor="xterm")
        else:
            self.canvas.configure(cursor="arrow")

    # ------------------------------------------------------------------
    # Middle-Button Auto-Scroll (Microsoft Edge style)
    # ------------------------------------------------------------------
    def _on_middle_down(self, event: tk.Event) -> str:
        if getattr(self, "_autoscroll_active", False):
            self._stop_autoscroll()
            return "break"
        if self.doc is None:
            return "break"
        self.canvas.focus_set()
        self._autoscroll_active = True
        self._autoscroll_anchor_ev = (float(event.x), float(event.y))
        self._autoscroll_cur_ev = (float(event.x), float(event.y))
        self._draw_autoscroll_anchor()
        self._autoscroll_dragged = False
        self._autoscroll_accum_px = 0.0
        self._autoscroll_last_ts = time.perf_counter()
        self._draw_autoscroll_anchor("neutral")
        self.canvas.configure(cursor="none")
        if getattr(self, "_autoscroll_job", None) is not None:
            try:
                self.after_cancel(self._autoscroll_job)
            except Exception:
                pass
        self._autoscroll_job = self.after(AUTOSCROLL_TICK_MS, self._autoscroll_tick)
        return "break"

    def _on_middle_drag(self, event: tk.Event) -> None:
        if not getattr(self, "_autoscroll_active", False):
            return
        ax, ay = self._autoscroll_anchor_ev
        if abs(event.x - ax) > 4 or abs(event.y - ay) > 4:
            self._autoscroll_dragged = True
        self._autoscroll_cur_ev = (float(event.x), float(event.y))
        self._draw_autoscroll_anchor()

    def _on_middle_release(self, _event: tk.Event) -> None:
        if getattr(self, "_autoscroll_active", False) and getattr(self, "_autoscroll_dragged", False):
            self._stop_autoscroll()

    def _get_autoscroll_icon(self, state: str) -> ImageTk.PhotoImage:
        cache = getattr(self, "_autoscroll_icons", None)
        if cache is None:
            cache = {}
            self._autoscroll_icons = cache
        if state in cache:
            return cache[state]

        size = 32
        ss = 4
        s = size * ss
        im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        cx = cy = s // 2
        pad = int(2.5 * ss)
        cyan = (0, 229, 255, 255)
        bg = (32, 33, 36, 225)
        d.ellipse([pad, pad, s - pad, s - pad], fill=bg, outline=cyan, width=int(1.6 * ss))

        if state == "neutral":
            r = int(2.2 * ss)
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=cyan)
            d.polygon(
                [(cx, cy - 10 * ss), (cx - 4.5 * ss, cy - 4.5 * ss), (cx + 4.5 * ss, cy - 4.5 * ss)],
                fill=cyan,
            )
            d.polygon(
                [(cx, cy + 10 * ss), (cx - 4.5 * ss, cy + 4.5 * ss), (cx + 4.5 * ss, cy + 4.5 * ss)],
                fill=cyan,
            )
        elif state == "up":
            d.polygon(
                [(cx, cy - 9 * ss), (cx - 7 * ss, cy + 2 * ss), (cx + 7 * ss, cy + 2 * ss)],
                fill=cyan,
            )
            d.rectangle(
                [cx - 2.6 * ss, cy + 1.5 * ss, cx + 2.6 * ss, cy + 8.5 * ss],
                fill=cyan,
            )
        else:
            d.polygon(
                [(cx, cy + 9 * ss), (cx - 7 * ss, cy - 2 * ss), (cx + 7 * ss, cy - 2 * ss)],
                fill=cyan,
            )
            d.rectangle(
                [cx - 2.6 * ss, cy - 8.5 * ss, cx + 2.6 * ss, cy - 1.5 * ss],
                fill=cyan,
            )

        photo = ImageTk.PhotoImage(im.resize((size, size), Image.Resampling.LANCZOS), master=self.canvas)
        cache[state] = photo
        return photo

    def _draw_autoscroll_anchor(self, state: Optional[str] = None) -> None:
        self.canvas.delete("autoscroll_anchor")
        if not getattr(self, "_autoscroll_active", False):
            return
        if state is None:
            state = getattr(self, "_autoscroll_state", "neutral")
        else:
            self._autoscroll_state = state
        mx, my = self._autoscroll_cur_ev
        cx = self.canvas.canvasx(mx)
        cy = self.canvas.canvasy(my)
        photo = self._get_autoscroll_icon(state)
        self.canvas.create_image(cx, cy, image=photo, anchor="center", tags="autoscroll_anchor")
        self.canvas.tag_raise("autoscroll_anchor")

    def _autoscroll_tick(self) -> None:
        self._autoscroll_job = None
        if not getattr(self, "_autoscroll_active", False) or self.doc is None:
            self._stop_autoscroll()
            return
        now = time.perf_counter()
        dt = max(0.0, min(0.1, now - self._autoscroll_last_ts))
        self._autoscroll_last_ts = now

        # Refresh cursor position relative to canvas
        try:
            mx = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
            my = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
            self._autoscroll_cur_ev = (float(mx), float(my))
        except Exception:
            pass

        dy = self._autoscroll_cur_ev[1] - self._autoscroll_anchor_ev[1]
        viewport_h = max(1.0, float(self.canvas.winfo_height()))
        speed = compute_autoscroll_speed(dy, viewport_h)

        state = "down" if speed > 0 else ("up" if speed < 0 else "neutral")
        self.canvas.configure(cursor="none")

        if speed != 0.0:
            first, last = self.canvas.yview()
            if (speed < 0 and first <= 0.0) or (speed > 0 and last >= 1.0):
                self._stop_autoscroll()
                return
            self._autoscroll_accum_px += speed * dt
            step = int(self._autoscroll_accum_px)
            if step != 0:
                self._autoscroll_accum_px -= step
                self.canvas.yview_scroll(step, "units")
        self._draw_autoscroll_anchor(state)
        self._autoscroll_job = self.after(AUTOSCROLL_TICK_MS, self._autoscroll_tick)

    def _stop_autoscroll(self) -> None:
        job = getattr(self, "_autoscroll_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
            self._autoscroll_job = None
        if getattr(self, "_autoscroll_active", False):
            self._autoscroll_active = False
            self._autoscroll_dragged = False
            self._autoscroll_accum_px = 0.0
            try:
                self.canvas.delete("autoscroll_anchor")
                self.apply_cursor()
            except Exception:
                pass

    def _on_mouse_down(self, event: tk.Event) -> None:
        if self.on_focus_gained:
            self.on_focus_gained(self)
        self.canvas.focus_set()

        if self.doc is None:
            return

        self._close_inline_editor(commit=True)
        self._hide_sel_toolbar()
        if getattr(self, "_autoscroll_active", False):
            self._stop_autoscroll()
            return

        pno, px, py = self._canvas_to_pdf_page(event.x, event.y)
        self._interact_page = pno
        if pno != self.current_page:
            self.current_page = pno
            if self.on_page_changed:
                self.on_page_changed(pno)

        tool = self.tool_state.active_tool

        if tool == "arrow":
            if self._selected_annot_id:
                sel = self.doc.annotations.get_by_id(self._selected_annot_id)
                if sel and sel.page == pno and isinstance(sel, (ImageAnnot, ShapeAnnot)):
                    corner = self._hit_resize_corner(sel, event.x, event.y)
                    if corner:
                        self._drag_mode = "resize_annot"
                        self._resize_corner = corner
                        self._orig_bbox = sel.bounding_box()
                        self._drag_start_pdf = (px, py)
                        return

            hit = self.doc.annotations.find_topmost_at(pno, px, py)
            if hit is not None:
                self._selected_annot_id = hit.id
                if isinstance(hit, StickyNoteAnnot):
                    if hit.collapsed:
                        hit.collapsed = False
                        self.doc.push_undo_state()
                    else:
                        bx0, by0, bx1, _ = hit.bounding_box()
                        if px >= bx1 - 24 and py <= by0 + 22:
                            hit.collapsed = True
                self._drag_mode = "move_annot"
                self._drag_start_pdf = (px, py)
                self.redraw_canvas()
                return

            collapsed_any = False
            for a in self.doc.annotations.get_page_annotations(pno):
                if isinstance(a, StickyNoteAnnot) and not a.collapsed:
                    a.collapsed = True
                    collapsed_any = True
            self._selected_annot_id = None
            if collapsed_any:
                self.redraw_canvas()

            if self._is_point_over_text(pno, px, py):
                self._drag_mode = "select_text"
                self._drag_start_pdf = (px, py)
                self._selected_word_page = pno
                self._selected_word_rects.clear()
                self._selected_text = ""
                self.redraw_canvas()
                return

            self._drag_mode = "pan"
            self.canvas.scan_mark(event.x, event.y)
            return

        if tool == "select":
            if pno not in self._word_boxes_cache:
                self._word_boxes_cache[pno] = self.doc.get_word_boxes(pno)
            self._drag_mode = "select_text"
            self._drag_start_pdf = (px, py)
            self._selected_word_page = pno
            self._selected_word_rects.clear()
            self._selected_text = ""
            self.redraw_canvas()
            return

        if tool == "highlighter":
            self._drag_mode = "draw_highlight"
            self._drag_start_pdf = (px, py)
            self._drag_start_canvas = (self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
            return

        if tool == "pen":
            self._drag_mode = "draw_pen"
            self._pen_points_pdf = [(px, py)]
            return

        if tool == "eraser":
            self._drag_mode = "erase"
            self._eraser_dirty = False
            self._last_erase_pdf = (pno, px, py)
            self._perform_erase(pno, px, py)
            self._draw_eraser_ring(event.x, event.y)
            return

        if tool == "text":
            self._create_or_edit_textbox(pno, px, py)
            return

        if tool == "sticky":
            note = StickyNoteAnnot(page=pno, x=px, y=py, text="", collapsed=False)
            self.doc.annotations.add(note)
            self._selected_annot_id = note.id
            self.doc.push_undo_state()
            self.redraw_canvas()
            self._open_sticky_editor(note)
            if self.on_annotations_changed:
                self.on_annotations_changed()
            return

        if tool == "shape":
            self._drag_mode = "draw_shape"
            self._drag_start_pdf = (px, py)
            self._drag_start_canvas = (self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
            return

    def _on_mouse_drag(self, event: tk.Event) -> None:
        if self.doc is None or not self._drag_mode:
            return
        pno = self._interact_page
        px, py = self._canvas_to_pdf_for_page(event.x, event.y, pno)
        cx, cy = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)

        if self._drag_mode == "pan":
            self.canvas.scan_dragto(event.x, event.y, gain=1)
            self._schedule_scroll_sync()
            return

        if self._drag_mode == "move_annot" and self._selected_annot_id:
            sel = self.doc.annotations.get_by_id(self._selected_annot_id)
            if sel is None:
                return
            px_s, py_s = self._canvas_to_pdf_for_page(event.x, event.y, sel.page)
            dx = px_s - self._drag_start_pdf[0]
            dy = py_s - self._drag_start_pdf[1]
            self._drag_start_pdf = (px_s, py_s)
            self._move_annotation(sel, dx, dy)
            self.redraw_canvas()
            return

        if self._drag_mode == "resize_annot" and self._selected_annot_id:
            sel = self.doc.annotations.get_by_id(self._selected_annot_id)
            if sel is None:
                return
            px_s, py_s = self._canvas_to_pdf_for_page(event.x, event.y, sel.page)
            self._resize_annotation(sel, px_s, py_s)
            self.redraw_canvas()
            return

        if self._drag_mode == "select_text":
            self._sel_live_pending = (pno, px, py)
            if getattr(self, "_sel_live_job", None) is None:
                # Draw the first update immediately, then throttle later updates
                self._flush_live_selection(draw=True)
                self._sel_live_job = self.after(16, self._flush_live_selection)
            return

        if self._drag_mode == "draw_highlight":
            if self._temp_canvas_item:
                self.canvas.delete(self._temp_canvas_item)
            sx, sy = self._drag_start_canvas
            op = clamp_highlight_opacity(self.tool_state.highlight_opacity)
            stipple = (
                "gray12" if op <= 0.18
                else "gray25" if op <= 0.37
                else "gray50" if op <= 0.62
                else "gray75"
            )
            self._temp_canvas_item = self.canvas.create_rectangle(
                sx, sy, cx, cy,
                fill=self.tool_state.highlight_color,
                stipple=stipple,
                outline=self.tool_state.highlight_color,
                width=2,
                dash=(3, 2),
            )
            return

        if self._drag_mode == "draw_pen":
            last_x, last_y = self._pen_points_pdf[-1]
            if abs(px - last_x) + abs(py - last_y) >= 1.2:
                lcx, lcy = self._pdf_to_canvas(pno, last_x, last_y)
                self._pen_points_pdf.append((px, py))
                self.canvas.create_line(
                    lcx, lcy, cx, cy,
                    fill=self.tool_state.pen_color,
                    width=max(1.0, self.tool_state.pen_width * self.zoom),
                    capstyle=tk.ROUND,
                    joinstyle=tk.ROUND,
                    tags="live_pen",
                )
            return

        if self._drag_mode == "erase":
            ep, epx, epy = self._canvas_to_pdf_page(event.x, event.y)
            lpno, lpx, lpy = getattr(self, "_last_erase_pdf", (ep, epx, epy))
            any_erased = False
            if lpno == ep:
                dist = ((epx - lpx) ** 2 + (epy - lpy) ** 2) ** 0.5
                step = max(2.0, (self.tool_state.eraser_size / max(0.5, self.zoom)) * 0.5)
                steps = min(25, max(1, int(dist / step)))
                for i in range(1, steps + 1):
                    t = i / steps
                    if self._perform_erase(ep, lpx + (epx - lpx) * t, lpy + (epy - lpy) * t, redraw=False):
                        any_erased = True
            else:
                any_erased = self._perform_erase(ep, epx, epy, redraw=False)
            if any_erased:
                self.redraw_canvas()
            self._last_erase_pdf = (ep, epx, epy)
            self._draw_eraser_ring(event.x, event.y)
            return

        if self._drag_mode == "draw_shape":
            if self._temp_canvas_item:
                self.canvas.delete(self._temp_canvas_item)
            sx, sy = self._drag_start_canvas
            st = self.tool_state.shape_type
            w = max(1.0, self.tool_state.shape_stroke_width * self.zoom)
            col = self.tool_state.shape_border_color
            if st == "rect":
                self._temp_canvas_item = self.canvas.create_rectangle(sx, sy, cx, cy, outline=col, width=w)
            elif st == "ellipse":
                self._temp_canvas_item = self.canvas.create_oval(sx, sy, cx, cy, outline=col, width=w)
            elif st == "line":
                self._temp_canvas_item = self.canvas.create_line(sx, sy, cx, cy, fill=col, width=w)
            elif st == "arrow":
                self._temp_canvas_item = self.canvas.create_line(
                    sx, sy, cx, cy, fill=col, width=w, arrow=tk.LAST
                )

    def _on_mouse_up(self, event: tk.Event) -> None:
        if self.doc is None or not self._drag_mode:
            return
        mode = self._drag_mode
        self._drag_mode = None
        if self._temp_canvas_item:
            self.canvas.delete(self._temp_canvas_item)
            self._temp_canvas_item = None

        pno = self._interact_page
        px, py = self._canvas_to_pdf_for_page(event.x, event.y, pno)

        if mode == "select_text":
            job = getattr(self, "_sel_live_job", None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                self._sel_live_job = None
            if getattr(self, "_sel_live_pending", None) is not None:
                self._flush_live_selection(draw=False)
            self.canvas.delete("sel_live")
            self.redraw_canvas()
            if self._selected_text and self._selected_word_rects:
                self._show_sel_toolbar()
            else:
                self._hide_sel_toolbar()
            return

        if mode in ("move_annot", "resize_annot"):
            self.doc.annotations.dirty = True
            self.doc.push_undo_state()
            if self.on_annotations_changed:
                self.on_annotations_changed()
            return

        if mode == "draw_highlight":
            sx, sy = self._drag_start_pdf
            if abs(px - sx) > 3 and abs(py - sy) > 3:
                hl = HighlightAnnot(
                    page=pno,
                    rects=[(min(sx, px), min(sy, py), max(sx, px), max(sy, py))],
                    color=self.tool_state.highlight_color,
                    opacity=clamp_highlight_opacity(self.tool_state.highlight_opacity),
                )
                self.doc.annotations.add(hl)
                self.doc.push_undo_state()
                self.redraw_canvas()
                if self.on_annotations_changed:
                    self.on_annotations_changed()
            return

        if mode == "draw_pen":
            if len(self._pen_points_pdf) >= 2:
                stroke = PenStrokeAnnot(
                    page=pno,
                    points=list(self._pen_points_pdf),
                    color=self.tool_state.pen_color,
                    width=float(self.tool_state.pen_width),
                )
                self.doc.annotations.add(stroke)
                self.doc.push_undo_state()
                self.redraw_canvas()
                if self.on_annotations_changed:
                    self.on_annotations_changed()
            self._pen_points_pdf.clear()
            return

        if mode == "erase":
            self.canvas.delete("eraser_ring")
            if self._eraser_dirty:
                self.doc.push_undo_state()
                if self.on_annotations_changed:
                    self.on_annotations_changed()
            return

        if mode == "draw_shape":
            sx, sy = self._drag_start_pdf
            if abs(px - sx) > 3 or abs(py - sy) > 3:
                shape = ShapeAnnot(
                    page=pno,
                    shape_type=self.tool_state.shape_type,
                    x0=sx,
                    y0=sy,
                    x1=px,
                    y1=py,
                    border_color=self.tool_state.shape_border_color,
                    fill_color=self.tool_state.shape_fill_color,
                    fill_opacity=self.tool_state.shape_fill_opacity,
                    stroke_width=float(self.tool_state.shape_stroke_width),
                )
                self.doc.annotations.add(shape)
                self._selected_annot_id = shape.id
                self.doc.push_undo_state()
                self.redraw_canvas()
                if self.on_annotations_changed:
                    self.on_annotations_changed()

    def _on_double_click(self, event: tk.Event) -> None:
        if self.doc is None:
            return
        pno, px, py = self._canvas_to_pdf_page(event.x, event.y)
        hit = self.doc.annotations.find_topmost_at(pno, px, py)
        if isinstance(hit, TextBoxAnnot):
            self._open_textbox_editor(hit)
        elif isinstance(hit, StickyNoteAnnot):
            hit.collapsed = False
            self.redraw_canvas()
            self._open_sticky_editor(hit)

    def _draw_eraser_ring(self, ev_x: float, ev_y: float) -> None:
        self.canvas.delete("eraser_ring")
        cx = self.canvas.canvasx(ev_x)
        cy = self.canvas.canvasy(ev_y)
        r = max(4.0, float(self.tool_state.eraser_size))
        self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            outline="#e94560", width=1.5, dash=(3, 2), tags="eraser_ring",
        )

    def _perform_erase(self, pno: int, px: float, py: float, redraw: bool = True) -> bool:
        if self.doc is None:
            return False
        radius = float(self.tool_state.eraser_size) / max(0.5, self.zoom)
        removed = self.doc.annotations.erase_at(pno, px, py, radius=radius)
        if removed:
            self._eraser_dirty = True
            if self._selected_annot_id in {r.id for r in removed}:
                self._selected_annot_id = None
            self.doc.invalidate_page_cache(pno)
            if redraw:
                self.redraw_canvas()
            return True
        return False

    def _move_annotation(self, item: AnyAnnotation, dx: float, dy: float) -> None:
        if isinstance(item, (TextBoxAnnot, ImageAnnot, StickyNoteAnnot)):
            item.x += dx
            item.y += dy
        elif isinstance(item, ShapeAnnot):
            item.x0 += dx
            item.y0 += dy
            item.x1 += dx
            item.y1 += dy
        elif isinstance(item, HighlightAnnot):
            item.rects = [(r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy) for r in item.rects]
        elif isinstance(item, PenStrokeAnnot):
            item.points = [(p[0] + dx, p[1] + dy) for p in item.points]

    def _hit_resize_corner(
        self, item: AnyAnnotation, canvas_x_ev: float, canvas_y_ev: float
    ) -> Optional[str]:
        cx = self.canvas.canvasx(canvas_x_ev)
        cy = self.canvas.canvasy(canvas_y_ev)
        x0, y0, x1, y1 = item.bounding_box()
        pno = item.page
        corners = {
            "nw": self._pdf_to_canvas(pno, x0, y0),
            "ne": self._pdf_to_canvas(pno, x1, y0),
            "sw": self._pdf_to_canvas(pno, x0, y1),
            "se": self._pdf_to_canvas(pno, x1, y1),
        }
        for name, (hx, hy) in corners.items():
            if abs(cx - hx) <= 9 and abs(cy - hy) <= 9:
                return name
        return None

    def _resize_annotation(self, item: AnyAnnotation, px: float, py: float) -> None:
        ox0, oy0, ox1, oy1 = self._orig_bbox
        c = self._resize_corner or "se"
        nx0, ny0, nx1, ny1 = ox0, oy0, ox1, oy1
        if "w" in c:
            nx0 = min(px, ox1 - 12)
        if "e" in c:
            nx1 = max(px, ox0 + 12)
        if "n" in c:
            ny0 = min(py, oy1 - 12)
        if "s" in c:
            ny1 = max(py, oy0 + 12)

        if isinstance(item, ImageAnnot):
            orig_w = max(1.0, ox1 - ox0)
            orig_h = max(1.0, oy1 - oy0)
            aspect = orig_w / orig_h
            new_w = max(16.0, nx1 - nx0)
            new_h = new_w / aspect
            if "n" in c:
                ny0 = oy1 - new_h
            else:
                ny1 = ny0 + new_h
            if "w" in c:
                nx0 = ox1 - new_w
            item.x = nx0
            item.y = ny0
            item.width = new_w
            item.height = new_h
        elif isinstance(item, ShapeAnnot):
            item.x0, item.y0, item.x1, item.y1 = nx0, ny0, nx1, ny1

    def delete_selected_annotation(self) -> None:
        if self.doc is None or not self._selected_annot_id:
            return
        removed = self.doc.annotations.remove_by_id(self._selected_annot_id)
        self._selected_annot_id = None
        if removed:
            self.doc.invalidate_page_cache(removed.page)
            self.doc.push_undo_state()
            self.redraw_canvas()
            if self.on_annotations_changed:
                self.on_annotations_changed()

    def insert_image_bytes(self, img_bytes: bytes) -> None:
        """Feature 12 & 24: Insert image centered on current page."""
        if self.doc is None:
            return
        with Image.open(io.BytesIO(img_bytes)) as pil:
            iw, ih = pil.size
        pw, ph = self.doc.get_page_size(self.current_page)
        max_w = pw * 0.55
        max_h = ph * 0.55
        scale = min(1.0, max_w / max(1, iw), max_h / max(1, ih))
        w = max(24.0, iw * scale)
        h = max(24.0, ih * scale)
        annot = ImageAnnot(
            page=self.current_page,
            x=(pw - w) / 2.0,
            y=(ph - h) / 2.0,
            width=w,
            height=h,
            image_bytes=img_bytes,
        )
        self.doc.annotations.add(annot)
        self._selected_annot_id = annot.id
        self.doc.push_undo_state()
        self.redraw_canvas()
        if self.on_annotations_changed:
            self.on_annotations_changed()

    # ------------------------------------------------------------------
    # Inline Editors for Side Text & Sticky Notes
    # ------------------------------------------------------------------
    def _create_or_edit_textbox(self, pno: int, px: float, py: float) -> None:
        if self.doc is None:
            return
        hit = self.doc.annotations.find_topmost_at(pno, px, py)
        if isinstance(hit, TextBoxAnnot):
            self._open_textbox_editor(hit)
            return
        tb = TextBoxAnnot(
            page=pno,
            x=px,
            y=py,
            text="",
            font_family=self.tool_state.text_font,
            font_size=self.tool_state.text_size,
            color=self.tool_state.text_color,
            bold=self.tool_state.text_bold,
            italic=self.tool_state.text_italic,
            underline=self.tool_state.text_underline,
        )
        self.doc.annotations.add(tb)
        self._selected_annot_id = tb.id
        self._open_textbox_editor(tb, is_new=True)

    def _open_textbox_editor(self, tb: TextBoxAnnot, is_new: bool = False) -> None:
        self._close_inline_editor(commit=True)
        self._hide_sel_toolbar()
        if getattr(self, "_autoscroll_active", False):
            self._stop_autoscroll()
            return
        cx, cy = self._pdf_to_canvas(tb.page, tb.x, tb.y)
        paper_bg = {"dark": "#1e1e2e", "sepia": "#f4ecd8", "light": "#ffffff"}.get(
            self.reading_mode, "#1e1e2e"
        )
        txt = tk.Text(
            self.canvas,
            width=26,
            height=max(2, min(10, tb.text.count("\n") + 2)),
            bg=paper_bg,
            fg=tb.color,
            insertbackground=tb.color,
            font=(tb.font_family, max(9, int(tb.font_size * self.zoom))),
            bd=0,
            highlightthickness=1,
            highlightbackground="#e94560",
            highlightcolor="#e94560",
            wrap="word",
        )
        txt.insert("1.0", tb.text)
        txt.focus_set()

        def _auto_resize(_event=None) -> None:
            if not txt.winfo_exists():
                return
            lines = txt.get("1.0", "end").count("\n")
            txt.configure(height=max(2, min(12, lines + 1)))

        txt.bind("<KeyRelease>", _auto_resize)

        def commit(_event=None) -> None:
            if not txt.winfo_exists():
                return
            content = txt.get("1.0", "end").rstrip("\n")
            w_px = max(40, txt.winfo_width())
            h_px = max(24, txt.winfo_height())
            self._destroy_inline_widget()
            if content.strip():
                tb.text = content
                tb.font_family = self.tool_state.text_font
                tb.font_size = self.tool_state.text_size
                tb.color = self.tool_state.text_color
                tb.bold = self.tool_state.text_bold
                tb.italic = self.tool_state.text_italic
                tb.underline = self.tool_state.text_underline
                tb.width = max(tb.width, w_px / max(0.25, self.zoom))
                tb.height = max(20.0, h_px / max(0.25, self.zoom))
                if self.doc:
                    self.doc.push_undo_state()
            elif self.doc:
                self.doc.annotations.remove_by_id(tb.id)
                if self._selected_annot_id == tb.id:
                    self._selected_annot_id = None
                if not is_new:
                    self.doc.push_undo_state()
            self.redraw_canvas()
            if self.on_annotations_changed:
                self.on_annotations_changed()

        txt.bind("<Escape>", commit)
        self._inline_commit_fn = commit
        self._inline_widget = txt
        self._inline_editor_win = self.canvas.create_window(cx, cy, anchor="nw", window=txt)

    def _open_sticky_editor(self, note: StickyNoteAnnot) -> None:
        self._close_inline_editor(commit=True)
        self._hide_sel_toolbar()
        if getattr(self, "_autoscroll_active", False):
            self._stop_autoscroll()
            return
        cx, cy = self._pdf_to_canvas(note.page, note.x, note.y)
        z = max(0.5, self.zoom)
        w_px = max(140, int(round(note.width * z)))
        h_px = max(90, int(round(note.height * z)))
        frame = tk.Frame(
            self.canvas, bg="#FFF9C4", bd=0,
            highlightthickness=1, highlightbackground="#FBC02D", highlightcolor="#FBC02D",
            width=w_px, height=h_px,
        )
        frame.pack_propagate(False)
        head = tk.Frame(frame, bg="#FFEE58")
        head.pack(fill="x")
        tk.Label(
            head, text="Note (Esc / Ctrl+Enter)", bg="#FFEE58", fg="#5d4037",
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=4)

        txt = tk.Text(
            frame,
            bg="#FFF9C4",
            fg="#212121",
            insertbackground="#212121",
            font=("Segoe UI", max(9, int(round(10 * z)))),
            bd=0,
            wrap="word",
        )
        txt.insert("1.0", note.text)
        txt.pack(fill="both", expand=True, padx=4, pady=3)
        txt.focus_set()

        def delete_note(_event=None) -> None:
            self._destroy_inline_widget()
            if self.doc:
                self.doc.annotations.remove_by_id(note.id)
                if self._selected_annot_id == note.id:
                    self._selected_annot_id = None
                self.doc.push_undo_state()
            self.redraw_canvas()
            if self.on_annotations_changed:
                self.on_annotations_changed()

        def commit(_event=None) -> None:
            if not frame.winfo_exists():
                return
            content = txt.get("1.0", "end-1c")
            self._destroy_inline_widget()
            if content.strip():
                note.text = content
                if self.doc:
                    self.doc.push_undo_state()
            elif self.doc:
                self.doc.annotations.remove_by_id(note.id)
                if self._selected_annot_id == note.id:
                    self._selected_annot_id = None
            self.redraw_canvas()
            if self.on_annotations_changed:
                self.on_annotations_changed()

        tk.Button(
            head, text="✓", bg="#FBC02D", fg="#212121", bd=0, padx=5, command=commit
        ).pack(side="right")
        tk.Button(
            head, text="🗑", bg="#FFEE58", fg="#b71c1c", bd=0, padx=4, command=delete_note
        ).pack(side="right")
        txt.bind("<Escape>", commit)
        txt.bind("<Control-Return>", commit)
        self._inline_commit_fn = commit
        self._inline_widget = frame
        self._inline_editor_win = self.canvas.create_window(cx, cy, anchor="nw", window=frame)

    def _destroy_inline_widget(self) -> None:
        if self._inline_editor_win is not None:
            try:
                self.canvas.delete(self._inline_editor_win)
            except Exception:
                pass
            self._inline_editor_win = None
        if self._inline_widget is not None:
            try:
                self._inline_widget.destroy()
            except Exception:
                pass
            self._inline_widget = None

    def _close_inline_editor(self, commit: bool = True) -> None:
        if self._inline_widget is None:
            return
        if commit and hasattr(self, "_inline_commit_fn"):
            self._inline_commit_fn()
        else:
            self._destroy_inline_widget()

    # ------------------------------------------------------------------
    # Scroll, Zoom, Clipboard, Context Menu
    # ------------------------------------------------------------------
    def _on_mousewheel(self, event: tk.Event) -> None:
        if event.state & 0x0004:
            self._on_ctrl_mousewheel(event)
            return
        steps = int(round(-event.delta / 40))
        if steps == 0:
            steps = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(steps, "units")
        self._schedule_scroll_sync()

    def _on_ctrl_mousewheel(self, event: tk.Event) -> None:
        step = 0.1 if event.delta > 0 else -0.1
        self.set_zoom(self.zoom + step, smooth=False)

    def _hide_sel_toolbar(self) -> None:
        tb = getattr(self, "_sel_toolbar", None)
        if tb is not None:
            try:
                tb.place_forget()
                tb.destroy()
            except Exception:
                pass
            self._sel_toolbar = None

    def _show_sel_toolbar(self) -> None:
        self._hide_sel_toolbar()
        pno = self._selected_word_page
        if pno is None or not self._selected_word_rects or not (0 <= pno < len(self._page_layouts)):
            return
        ox, oy, _, _ = self._page_layouts[pno]
        sel_min_x = min(r[0] for r in self._selected_word_rects)
        sel_min_y = min(r[1] for r in self._selected_word_rects)
        sel_max_y = max(r[3] for r in self._selected_word_rects)
        # Viewport coordinates relative to the canvas widget
        sel_left_c = ox + sel_min_x * self.zoom - self.canvas.canvasx(0)
        sel_top_c = oy + sel_min_y * self.zoom - self.canvas.canvasy(0)
        sel_bot_c = oy + sel_max_y * self.zoom - self.canvas.canvasy(0)

        tb = ctk.CTkFrame(
            self,
            fg_color=COLORS["panel"],
            border_width=1,
            border_color=COLORS["tool_active_border"],
            corner_radius=12,
        )
        inner = tk.Frame(tb, bg=COLORS["panel"], highlightthickness=0, bd=0)
        inner.pack(padx=8, pady=5)
        for _name, hex_c in EDGE_HIGHLIGHT_COLORS:
            sw = tk.Canvas(inner, width=18, height=18, bg=COLORS["panel"], highlightthickness=0, cursor="hand2")
            sw.create_oval(2, 2, 16, 16, fill=hex_c, outline=COLORS["border"], width=1)
            sw.pack(side="left", padx=2)
            sw.bind("<Button-1>", lambda _e, col=hex_c: self.highlight_selection(color=col))

        copy_btn = ctk.CTkButton(
            inner,
            text="Copy",
            width=46,
            height=22,
            corner_radius=6,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            text_color=COLORS["text_primary"],
            font=font_body(),
            command=lambda: (self.copy_selected_text(), self._hide_sel_toolbar()),
        )
        copy_btn.pack(side="left", padx=(6, 0))

        self.update_idletasks()
        tb.update_idletasks()
        tb_w = max(1, tb.winfo_reqwidth())
        tb_h = max(1, tb.winfo_reqheight())
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        canvas_offset_x = self.canvas.winfo_rootx() - self.winfo_rootx()
        canvas_offset_y = self.canvas.winfo_rooty() - self.winfo_rooty()

        pad = 8
        gap = 6
        needed = tb_h + gap + pad
        vis_top = max(0.0, min(float(ch), sel_top_c))
        vis_bot = max(0.0, min(float(ch), sel_bot_c))
        space_above = vis_top
        space_below = ch - vis_bot
        sel_center_y = 0.5 * (vis_top + vis_bot)
        prefer_below = sel_center_y < (ch / 3.0)

        if prefer_below:
            if space_below >= needed:
                y_c = vis_bot + gap
            elif space_above >= needed:
                y_c = vis_top - tb_h - gap
            elif space_below >= space_above:
                y_c = vis_bot + gap
            else:
                y_c = vis_top - tb_h - gap
        else:
            if space_above >= needed:
                y_c = vis_top - tb_h - gap
            elif space_below >= needed:
                y_c = vis_bot + gap
            elif space_above >= space_below:
                y_c = vis_top - tb_h - gap
            else:
                y_c = vis_bot + gap

        x_c = max(pad, min(max(pad, cw - tb_w - pad), sel_left_c))
        y_c = max(pad, min(max(pad, ch - tb_h - pad), y_c))
        # Use tk.Widget.place directly so raw pixel coords are not double-scaled by CTk DPI scaling
        tx = int(canvas_offset_x + x_c)
        ty = int(canvas_offset_y + y_c)
        tk.Widget.place(tb, x=tx, y=ty)
        tb.lift()
        self._sel_toolbar = tb

    def highlight_selection(self, color: Optional[str] = None) -> bool:
        """Create a single HighlightAnnot from the currently selected words (merged per line)."""
        if (
            self.doc is None
            or self._selected_word_page is None
            or not self._selected_word_rects
        ):
            return False
        pno = self._selected_word_page
        merged = merge_line_rects(self._selected_word_rects)
        if not merged:
            return False
        hl = HighlightAnnot(
            page=pno,
            rects=merged,
            color=color or self.tool_state.highlight_color,
            opacity=clamp_highlight_opacity(self.tool_state.highlight_opacity),
        )
        self.doc.annotations.add(hl)
        self.doc.push_undo_state()
        self._selected_word_page = None
        self._selected_word_rects = []
        self._selected_text = ""
        self.canvas.delete("sel_live")
        self._hide_sel_toolbar()
        self.redraw_canvas()
        if self.on_annotations_changed:
            self.on_annotations_changed()
        return True

    def _remove_highlight_annot(self, annot_id: str, page_num: int) -> None:
        if self.doc is None:
            return
        removed = self.doc.annotations.remove_by_id(annot_id)
        if removed:
            self.doc.invalidate_page_cache(page_num)
            self.doc.push_undo_state()
            self.redraw_canvas()
            if self.on_annotations_changed:
                self.on_annotations_changed()

    def copy_selected_text(self) -> bool:
        if not self._selected_text:
            return False
        try:
            self.clipboard_clear()
            self.clipboard_append(self._selected_text)
            return True
        except Exception:
            return False

    def _on_right_click(self, event: tk.Event) -> None:
        if getattr(self, "_autoscroll_active", False):
            self._stop_autoscroll()
            return
        if self.doc is None:
            return
        pno, px, py = self._canvas_to_pdf_page(event.x, event.y)
        self._ctx_menu.delete(0, "end")
        if self._selected_text:
            self._ctx_menu.add_command(
                label="Copy Selected Text (Ctrl+C)", command=self.copy_selected_text
            )
            self._ctx_menu.add_command(
                label="Highlight",
                command=lambda: self.highlight_selection(color="#FFFF99"),
            )
        hit = self.doc.annotations.find_topmost_at(pno, px, py)
        if isinstance(hit, HighlightAnnot):
            self._ctx_menu.add_command(
                label="Remove Highlight",
                command=lambda aid=hit.id, pg=pno: self._remove_highlight_annot(aid, pg),
            )
        if self.on_ai_summarize:
            label = (
                "Summarize with AI (Selection)"
                if self._selected_text
                else f"Summarize Page {pno + 1} with AI"
            )
            text_to_sum = self._selected_text or self.doc.get_page_text(pno)
            is_sel = bool(self._selected_text)
            self._ctx_menu.add_command(
                label=label,
                command=lambda t=text_to_sum, s=is_sel: self.on_ai_summarize(t, s),
            )
        if self.on_export_page_image:
            self._ctx_menu.add_separator()
            self._ctx_menu.add_command(
                label=f"Export Page {pno + 1} as Image...",
                command=lambda p=pno: self.on_export_page_image(p),
            )
        try:
            self._ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ctx_menu.grab_release()

    # ------------------------------------------------------------------
    # Search Inside PDF (Ctrl+F)
    # ------------------------------------------------------------------
    def _set_search_count(self, text: str) -> None:
        if self.search_host is not None and hasattr(self.search_host, "set_search_count_text"):
            self.search_host.set_search_count_text(text)

    def search_visible(self) -> bool:
        return bool(self._search_open)

    def show_search(self) -> None:
        self._search_open = True
        if self.search_host is not None and hasattr(self.search_host, "show_search_ui"):
            self.search_host.show_search_ui()
        if self.search_host is not None and hasattr(self.search_host, "focus_search_entry"):
            self.search_host.focus_search_entry(select_all=True)

    def hide_search(self) -> None:
        self._search_open = False
        self._last_search_query = None
        self._search_matches.clear()
        self._search_index = -1
        if self.search_host is not None and hasattr(self.search_host, "hide_search_ui"):
            self.search_host.hide_search_ui()
        self.redraw_canvas()

    def set_search_query(self, text: str) -> None:
        q = text.strip()
        if q == self._last_search_query:
            return
        self._last_search_query = q
        self._run_search(q)

    def _run_search(self, query: Optional[str] = None) -> None:
        if self.doc is None:
            return
        q = (query if query is not None else (self._last_search_query or "")).strip()
        if not q:
            self._search_matches.clear()
            self._search_index = -1
            self._set_search_count("0 of 0")
            self.redraw_canvas()
            return
        self._search_matches = self.doc.search_text(q)
        if self._search_matches:
            self._search_index = 0
            self._jump_to_search_match()
        else:
            self._search_index = -1
            self._set_search_count("0 of 0")
            self.redraw_canvas()

    def next_search_match(self) -> None:
        if not self._search_matches:
            return
        self._search_index = (self._search_index + 1) % len(self._search_matches)
        self._jump_to_search_match()

    def prev_search_match(self) -> None:
        if not self._search_matches:
            return
        self._search_index = (self._search_index - 1) % len(self._search_matches)
        self._jump_to_search_match()

    search_next = next_search_match
    search_prev = prev_search_match

    def _jump_to_search_match(self) -> None:
        total = len(self._search_matches)
        self._set_search_count(f"{self._search_index + 1} of {total}")
        page_num, rect = self._search_matches[self._search_index]
        self.goto_page(page_num, y_pdf_offset=rect[1])

    # ------------------------------------------------------------------
    # Bengali Translation Panel & TTS Sentence Highlight
    # ------------------------------------------------------------------
    def show_translation_loading(self) -> None:
        self.translate_panel.pack(fill="x", side="bottom", after=self.canvas_wrap)
        self.translate_box.configure(state="normal")
        self.translate_box.delete("1.0", "end")
        self.translate_box.insert("1.0", "Translating page to Bengali (বাংলা)... Please wait.")
        self.translate_box.configure(state="disabled")

    def show_translation_result(self, text: str) -> None:
        self.translate_panel.pack(fill="x", side="bottom", after=self.canvas_wrap)
        self.translate_box.configure(state="normal")
        self.translate_box.delete("1.0", "end")
        self.translate_box.insert("1.0", text)
        self.translate_box.configure(state="disabled")

    def hide_translation(self) -> None:
        self.translate_panel.pack_forget()

    def _copy_translation(self) -> None:
        try:
            content = self.translate_box.get("1.0", "end").strip()
            self.clipboard_clear()
            self.clipboard_append(content)
        except Exception:
            pass

    def highlight_tts_sentence(self, sentence: str) -> None:
        if self.doc is None:
            return
        if not sentence:
            self._tts_page = None
            self._tts_rects.clear()
        else:
            self._tts_page = self.current_page
            self._tts_rects = self.doc.search_phrase_rects(self.current_page, sentence)
        self.redraw_canvas()
