"""Virtualized, responsive square-tile grid for recent PDFs on the Home screen."""

from __future__ import annotations

import hashlib
import io
import logging
import math
import os
import tkinter as tk
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

import pymupdf
from PIL import Image, ImageDraw, ImageTk

from ui.themes import COLORS

logger = logging.getLogger("pdf_studio.recent_grid")

GAP = 16
SIDE_MARGIN = 32
MIN_TILE = 200
MAX_TILE = 260
PAD = 8
TEXT_H = 44
SCROLLBAR_ALLOWANCE = 18


def compute_layout(
    canvas_width: int, n_items: int, scale: float = 1.0
) -> Tuple[int, int, int, int, int]:
    """Compute (cols, tile, x0, rows, content_height) for square tiles."""
    gap = max(4, int(round(GAP * scale)))
    margin = max(8, int(round(SIDE_MARGIN * scale)))
    min_t = max(80, int(round(MIN_TILE * scale)))
    max_t = max(min_t, int(round(MAX_TILE * scale)))
    sb = int(round(SCROLLBAR_ALLOWANCE * scale))

    avail = max(min_t, int(canvas_width) - 2 * margin - sb)
    cols = max(1, (avail + gap) // (min_t + gap))
    raw_tile = (avail - gap * (cols - 1)) // cols
    tile = max(min_t, min(max_t, raw_tile))

    grid_w = cols * tile + gap * (cols - 1)
    x0 = max(margin, (int(canvas_width) - sb - grid_w) // 2)
    rows = math.ceil(n_items / cols) if n_items > 0 else 0
    content_h = (rows * tile + gap * max(0, rows - 1) + 2 * margin) if rows > 0 else 120
    return (cols, tile, x0, rows, content_h)


def _middle_ellipsis(name: str, max_chars: int = 22) -> str:
    if len(name) <= max_chars:
        return name
    keep = max_chars - 1
    head = keep // 2 + keep % 2
    tail = keep // 2
    return f"{name[:head]}…{name[-tail:]}" if tail else f"{name[:head]}…"


class RecentGrid(tk.Frame):
    """Plain tk.Canvas + vertical scrollbar responsive matrix of square PDF cards."""

    def __init__(
        self,
        master: tk.Misc,
        on_open_file: Callable[[str], None],
        on_remove_recent: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(master, bg=COLORS["bg"], highlightthickness=0, bd=0)
        self.on_open_file = on_open_file
        self.on_remove_recent = on_remove_recent

        try:
            self._scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        except Exception:
            self._scale = 1.0

        self.canvas = tk.Canvas(self, bg=COLORS["bg"], highlightthickness=0, bd=0)
        self.vbar = tk.Scrollbar(self, orient="vertical", command=self._on_yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self._entries: List[Dict[str, Any]] = []
        self._canvas_w: int = 900
        self._layout: Tuple[int, int, int, int, int] = (1, MIN_TILE, SIDE_MARGIN, 0, 120)
        self._relayout_job: Optional[str] = None
        self._gen: int = 0
        self._hover_idx: Optional[int] = None

        self._tile_bg_cache: Dict[Tuple[int, str], ImageTk.PhotoImage] = {}
        self._thumb_src_cache: OrderedDict[str, Image.Image] = OrderedDict()
        self._thumb_tk_cache: OrderedDict[Tuple[str, int, int], ImageTk.PhotoImage] = OrderedDict()
        self._inflight_thumbs: set[str] = set()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="HomeThumb")
        self._item_rects: List[Tuple[int, int, int, int]] = []

        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._on_mousewheel))
        self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"), add="+")

    def _on_yview(self, *args) -> None:
        self.canvas.yview(*args)
        self._render_visible()

    def _on_mousewheel(self, event: tk.Event) -> None:
        steps = int(round(-event.delta / 120))
        if steps == 0:
            steps = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(steps * 3, "units")
        self._render_visible()

    def set_entries(self, entries: List[Dict[str, Any]]) -> None:
        self._entries = list(entries)
        self._gen += 1
        self._hover_idx = None
        self._recompute_and_draw(force=True)

    def _on_configure(self, event: tk.Event) -> None:
        w = int(event.width)
        if w < 50 or w == self._canvas_w:
            return
        self._canvas_w = w
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except Exception:
                pass
        self._relayout_job = self.after(60, lambda: self._recompute_and_draw(force=False))

    def _recompute_and_draw(self, force: bool = False) -> None:
        self._relayout_job = None
        if not self.winfo_exists():
            return
        new_layout = compute_layout(self._canvas_w, len(self._entries), self._scale)
        changed = force or (new_layout[0] != self._layout[0] or new_layout[1] != self._layout[1] or new_layout[2] != self._layout[2])
        self._layout = new_layout
        _, _, _, _, content_h = new_layout
        self.canvas.configure(scrollregion=(0, 0, max(1, self._canvas_w - 20), max(1, content_h)))
        if changed:
            self._render_visible()

    def _get_tile_bg(self, tile: int, state: str) -> ImageTk.PhotoImage:
        key = (tile, state)
        cached = self._tile_bg_cache.get(key)
        if cached is not None:
            return cached
        ss = 4
        im = Image.new("RGBA", (tile * ss, tile * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        fill = COLORS["surface_hi"] if state == "hover" else COLORS["surface"]
        border = COLORS["cyan_dim"] if state == "hover" else COLORS["border"]
        d.rounded_rectangle(
            [0, 0, tile * ss - 1, tile * ss - 1],
            radius=10 * ss,
            fill=fill,
            outline=border,
            width=ss,
        )
        photo = ImageTk.PhotoImage(im.resize((tile, tile), Image.Resampling.LANCZOS), master=self.canvas)
        self._tile_bg_cache[key] = photo
        return photo

    def _render_visible(self) -> None:
        self.canvas.delete("all")
        self._item_rects.clear()
        if not self._entries:
            self.canvas.create_text(
                max(200, self._canvas_w // 2),
                60,
                text="No recent PDFs yet. Click 'Open PDF' or drag a file here to begin.",
                fill=COLORS["text_secondary"],
                font=("Segoe UI", 11),
            )
            return

        cols, tile, x0, rows, _ = self._layout
        gap = max(4, int(round(GAP * self._scale)))
        margin = max(8, int(round(SIDE_MARGIN * self._scale)))
        pad = max(4, int(round(PAD * self._scale)))
        text_h = int(round(TEXT_H * self._scale))
        plate_w = max(20, tile - 2 * pad)
        plate_h = max(20, tile - 2 * pad - text_h)

        for idx, entry in enumerate(self._entries):
            r = idx // cols
            c = idx % cols
            x = x0 + c * (tile + gap)
            y = margin + r * (tile + gap)
            self._item_rects.append((x, y, x + tile, y + tile))

        # Virtualize: draw only rows intersecting viewport +- 1 row
        y_top = self.canvas.canvasy(0)
        y_bot = self.canvas.canvasy(max(1, self.canvas.winfo_height()))
        row_h = tile + gap
        r_start = max(0, int((y_top - margin) // row_h) - 1)
        r_end = min(rows - 1, int((y_bot - margin) // row_h) + 1)

        for r in range(r_start, r_end + 1):
            for c in range(cols):
                idx = r * cols + c
                if idx >= len(self._entries):
                    break
                entry = self._entries[idx]
                x, y, _, _ = self._item_rects[idx]
                state = "hover" if idx == self._hover_idx else "normal"
                bg_img = self._get_tile_bg(tile, state)
                self.canvas.create_image(x, y, anchor="nw", image=bg_img, tags=("card", f"card_{idx}"))

                # Plate
                px0, py0 = x + pad, y + pad
                self.canvas.create_rectangle(
                    px0, py0, px0 + plate_w, py0 + plate_h,
                    fill=COLORS["panel"], outline=COLORS["border"], width=1,
                )

                fpath = str(entry.get("file_path", ""))
                exists = bool(fpath and os.path.isfile(fpath))
                if exists:
                    tk_thumb = self._thumb_tk_cache.get((fpath, plate_w, plate_h))
                    if tk_thumb is not None:
                        self.canvas.create_image(
                            px0 + plate_w // 2, py0 + plate_h // 2, anchor="center", image=tk_thumb
                        )
                    else:
                        self.canvas.create_text(
                            px0 + plate_w // 2, py0 + plate_h // 2, text="PDF", fill=COLORS["text_secondary"], font=("Segoe UI", 11, "bold")
                        )
                        self._request_thumb(fpath, plate_w, plate_h, self._gen)
                else:
                    self.canvas.create_text(
                        px0 + plate_w // 2, py0 + plate_h // 2, text="File not found", fill=COLORS["warning"], font=("Segoe UI", 9)
                    )

                fname = str(entry.get("file_name") or os.path.basename(fpath) or "Untitled.pdf")
                self.canvas.create_text(
                    x + pad,
                    y + pad + plate_h + 6,
                    anchor="nw",
                    text=_middle_ellipsis(fname, 22),
                    fill=COLORS["text_primary"] if exists else COLORS["text_disabled"],
                    font=("Segoe UI", 10, "bold"),
                    width=plate_w,
                )
                pages = entry.get("page_count") or "?"
                self.canvas.create_text(
                    x + pad,
                    y + tile - pad - 14,
                    anchor="nw",
                    text=f"{pages} pages",
                    fill=COLORS["text_secondary"],
                    font=("Segoe UI", 9),
                )

    def _request_thumb(self, fpath: str, pw: int, ph: int, gen: int) -> None:
        if fpath in self._thumb_src_cache:
            src = self._thumb_src_cache[fpath]
            self._store_scaled_thumb(fpath, src, pw, ph)
            return
        if fpath in self._inflight_thumbs:
            return
        self._inflight_thumbs.add(fpath)

        def worker() -> None:
            try:
                if gen != self._gen:
                    return
                doc = pymupdf.open(fpath)
                try:
                    if doc.needs_pass or doc.page_count == 0:
                        return
                    pg = doc[0]
                    scale = min(0.35, 320.0 / max(1.0, max(pg.rect.width, pg.rect.height)))
                    pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                finally:
                    doc.close()
                if gen == self._gen and self.winfo_exists():
                    self.after(0, lambda: self._on_thumb_ready(fpath, im, pw, ph, gen))
            except Exception as exc:
                logger.debug("Thumbnail worker failed for %s: %s", fpath, exc)
            finally:
                self._inflight_thumbs.discard(fpath)

        self._executor.submit(worker)

    def _store_scaled_thumb(self, fpath: str, src: Image.Image, pw: int, ph: int) -> None:
        im = src.copy()
        im.thumbnail((max(8, pw - 4), max(8, ph - 4)), Image.Resampling.LANCZOS)
        key = (fpath, pw, ph)
        self._thumb_tk_cache[key] = ImageTk.PhotoImage(im, master=self.canvas)
        self._thumb_tk_cache.move_to_end(key)
        while len(self._thumb_tk_cache) > 300:
            self._thumb_tk_cache.popitem(last=False)

    def destroy(self) -> None:
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        super().destroy()

    def _on_thumb_ready(self, fpath: str, im: Image.Image, pw: int, ph: int, gen: int) -> None:
        if gen != self._gen or not self.winfo_exists():
            return
        self._thumb_src_cache[fpath] = im
        while len(self._thumb_src_cache) > 200:
            self._thumb_src_cache.popitem(last=False)
        self._store_scaled_thumb(fpath, im, pw, ph)
        self._render_visible()

    def _hit_index(self, event: tk.Event) -> Optional[int]:
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        for idx, (x0, y0, x1, y1) in enumerate(self._item_rects):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return idx
        return None

    def _on_motion(self, event: tk.Event) -> None:
        hit = self._hit_index(event)
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.canvas.configure(cursor="hand2" if hit is not None else "")
            self._render_visible()

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hover_idx is not None:
            self._hover_idx = None
            self.canvas.configure(cursor="")
            self._render_visible()

    def _on_click(self, event: tk.Event) -> None:
        hit = self._hit_index(event)
        if hit is not None and 0 <= hit < len(self._entries):
            fpath = str(self._entries[hit].get("file_path", ""))
            if fpath:
                self.on_open_file(fpath)

    def debug_layout(self) -> Dict[str, Any]:
        cols, tile, x0, rows, content_h = self._layout
        return {
            "cols": cols,
            "tile": tile,
            "x_positions": sorted({r[0] for r in self._item_rects}),
            "y_positions": sorted({r[1] for r in self._item_rects}),
            "item_count": len(self._entries),
            "rows": rows,
            "content_height": content_h,
        }
