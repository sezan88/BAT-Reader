"""Split View container hosting two independent, resizable PDF ReaderPanels."""

from __future__ import annotations

import logging
import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

logger = logging.getLogger("pdf_studio.split_view")

from core.pdf_engine import PDFDocumentWrapper
from ui.icons import ICON_RESTING, get_icon
from ui.reader_panel import ReaderPanel
from ui.themes import COLORS, font_body
from ui.toolbar import ToolState


class SplitViewContainer(ctk.CTkFrame):
    """Manages Single vs Split View with resizable divider and independent panels."""

    def __init__(
        self,
        master: tk.Widget,
        tool_state: ToolState,
        on_active_state_changed: Callable[[], None],
        on_annotations_changed: Callable[[], None],
        on_ai_summarize: Callable[[str, bool], None],
        on_export_page_image: Callable[[int], None],
        on_open_secondary: Callable[[], None],
        on_close_split: Optional[Callable[[], None]] = None,
        on_before_close_split: Optional[Callable[[], bool]] = None,
    ) -> None:
        super().__init__(master, fg_color=COLORS["bg"], corner_radius=0)
        self.tool_state = tool_state
        self.on_active_state_changed = on_active_state_changed
        self.on_annotations_changed = on_annotations_changed
        self.on_ai_summarize = on_ai_summarize
        self.on_export_page_image = on_export_page_image
        self.on_open_secondary = on_open_secondary
        self.on_close_split = on_close_split
        self.on_before_close_split = on_before_close_split

        self.is_split: bool = False
        self._is_closing: bool = False
        self._pre_split_zoom: Optional[float] = None
        self._equalize_job: Optional[str] = None
        self.paned = tk.PanedWindow(
            self,
            orient=tk.HORIZONTAL,
            bg=COLORS["bg"],
            sashwidth=6,
            sashrelief=tk.FLAT,
            bd=0,
            opaqueresize=False,
        )
        self.paned.pack(fill="both", expand=True)

        self.left_wrap = ctk.CTkFrame(self.paned, fg_color=COLORS["bg"], corner_radius=0)
        self.right_wrap = ctk.CTkFrame(self.paned, fg_color=COLORS["bg"], corner_radius=0)

        self.left_header = ctk.CTkFrame(
            self.left_wrap, fg_color=COLORS["panel"], height=30, corner_radius=0
        )
        self.left_header.pack_propagate(False)
        self.left_title = ctk.CTkLabel(
            self.left_header, text="Primary Pane", font=font_body(bold=True), text_color=COLORS["text_primary"]
        )
        self.left_title.pack(side="left", padx=8)

        # Mini header for right split pane (shows file + Open Different PDF + Prev/Next + Close)
        self.right_header = ctk.CTkFrame(
            self.right_wrap, fg_color=COLORS["panel"], height=30, corner_radius=0
        )
        self.right_header.pack(fill="x")
        self.right_header.pack_propagate(False)
        self.right_title = ctk.CTkLabel(
            self.right_header, text="Split Pane", font=font_body(bold=True), text_color=COLORS["text_primary"]
        )
        self.right_title.pack(side="left", padx=8)
        self._close_btn = ctk.CTkButton(
            self.right_header,
            text="",
            image=get_icon("close", 14, ICON_RESTING),
            width=26,
            height=22,
            fg_color="transparent",
            hover_color=COLORS["btn_hover"],
            command=self._on_close_split_clicked,
        )
        self._close_btn.pack(side="right", padx=(2, 6), pady=4)
        ctk.CTkButton(
            self.right_header,
            text="Open PDF...",
            width=82,
            height=22,
            font=("Segoe UI", 10),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            command=self.on_open_secondary,
        ).pack(side="right", padx=6, pady=4)
        ctk.CTkButton(
            self.right_header,
            text="▶",
            width=26,
            height=22,
            font=("Segoe UI", 10),
            fg_color=COLORS["surface"],
            command=lambda: self.right_panel.next_page(),
        ).pack(side="right", padx=2)
        ctk.CTkButton(
            self.right_header,
            text="◀",
            width=26,
            height=22,
            font=("Segoe UI", 10),
            fg_color=COLORS["surface"],
            command=lambda: self.right_panel.prev_page(),
        ).pack(side="right", padx=2)

        self.left_panel = ReaderPanel(
            self.left_wrap,
            tool_state=tool_state,
            on_page_changed=lambda _p: self._on_panel_update(self.left_panel),
            on_zoom_changed=lambda _z: self._on_panel_update(self.left_panel),
            on_annotations_changed=on_annotations_changed,
            on_ai_summarize=on_ai_summarize,
            on_export_page_image=on_export_page_image,
            on_focus_gained=self._set_active_panel,
        )
        self.left_panel.pack(fill="both", expand=True)

        self.right_panel = ReaderPanel(
            self.right_wrap,
            tool_state=tool_state,
            on_page_changed=lambda _p: self._on_panel_update(self.right_panel),
            on_zoom_changed=lambda _z: self._on_panel_update(self.right_panel),
            on_annotations_changed=on_annotations_changed,
            on_ai_summarize=on_ai_summarize,
            on_export_page_image=on_export_page_image,
            on_focus_gained=self._set_active_panel,
        )
        self.right_panel.pack(fill="both", expand=True)

        self.active_panel: ReaderPanel = self.left_panel
        self.paned.add(self.left_wrap, stretch="always", minsize=240, sticky="nsew")

    def _pane_names(self) -> list[str]:
        return [str(p) for p in self.paned.panes()]

    def _collapse_to_single_pane(self) -> None:
        """Remove the right pane and make the left pane fill the whole PanedWindow again."""
        names = self._pane_names()
        for wrap in (self.right_wrap, self.left_wrap):
            if str(wrap) in names:
                try:
                    self.paned.forget(wrap)
                except tk.TclError:
                    pass
        self.paned.add(self.left_wrap, stretch="always", minsize=240, sticky="nsew")
        self.paned.configure(bg=COLORS["bg"])
        self.after_idle(self._ensure_single_pane_fills)

    def _ensure_single_pane_fills(self, attempt: int = 0) -> None:
        if not self.winfo_exists() or self.is_split:
            return
        total = self.paned.winfo_width()
        if total > 1 and abs(self.left_wrap.winfo_width() - total) > 2:
            try:
                self.paned.paneconfigure(self.left_wrap, width=total)
            except tk.TclError:
                pass
            if attempt < 4:
                self.after(30, lambda: self._ensure_single_pane_fills(attempt + 1))
                return
        self.left_panel.relayout_now()

    def _cancel_job(self, attr: str) -> None:
        job = getattr(self, attr, None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
            setattr(self, attr, None)

    def _on_close_split_clicked(self) -> None:
        self.close_split_view()

    def close_split_view(self, confirm: bool = True) -> None:
        if self._is_closing or not self.winfo_exists():
            return
        if not self.is_split:
            if str(self.right_wrap) in self._pane_names():
                self._collapse_to_single_pane()
            return
        if confirm and self.on_before_close_split is not None:
            try:
                if not self.on_before_close_split():
                    return
            except Exception:
                logger.warning("Split close confirmation failed", exc_info=True)
        self._is_closing = True
        try:
            self._close_btn.configure(state="disabled")
        except Exception:
            pass
        rp = self.right_panel
        sec_doc = rp.doc
        prim_doc = self.left_panel.doc
        try:
            self._cancel_job("_equalize_job")
            rp.fit_width_active = False
            for attr in ("_redraw_job", "_zoom_render_job", "_configure_after_id"):
                job = getattr(rp, attr, None)
                if job is not None:
                    try:
                        rp.after_cancel(job)
                    except tk.TclError:
                        pass
                    setattr(rp, attr, None)

            # 1) UI first: unmap the pane and let the primary reader fill the space
            try:
                self.set_split_mode(False)
            except Exception:
                logger.warning("set_split_mode(False) failed; forcing pane removal", exc_info=True)
                self.is_split = False
                self._collapse_to_single_pane()

            # 2) release the secondary document and its caches
            try:
                rp.set_document(None)
                self._refresh_titles()
            except Exception:
                logger.warning("Clearing right panel failed", exc_info=True)
            if sec_doc is not None and sec_doc is not prim_doc:
                try:
                    sec_doc.close()
                except Exception:
                    pass

            # 3) app-level cleanup
            if self.on_close_split is not None:
                try:
                    self.on_close_split()
                except Exception:
                    logger.warning("on_close_split callback failed", exc_info=True)
        finally:
            if self.winfo_exists():
                self._is_closing = False
                try:
                    self._close_btn.configure(state="normal")
                except Exception:
                    pass

    def relayout_now(self) -> None:
        if not self.winfo_exists():
            return
        self.left_panel.relayout_now()
        if self.is_split:
            self.right_panel.relayout_now()

    def _set_active_panel(self, panel: ReaderPanel) -> None:
        if self.active_panel is not panel:
            self.active_panel = panel
            self.on_active_state_changed()

    @staticmethod
    def _short_name(name: str, max_chars: int = 32) -> str:
        """Middle-ellipsis so a long file name never pushes the header buttons out of a narrow pane."""
        if len(name) <= max_chars:
            return name
        keep = max_chars - 1
        head = keep // 2 + keep % 2
        tail = keep // 2
        return f"{name[:head]}…{name[-tail:]}" if tail else f"{name[:head]}…"

    def _refresh_titles(self) -> None:
        """Single place that writes both pane headings: '<file name> — p.<current page>'."""
        if not self.winfo_exists():
            return
        lp, rp = self.left_panel, self.right_panel
        if lp.doc is not None:
            self.left_title.configure(
                text=f"{self._short_name(lp.doc.file_name)} — p.{lp.current_page + 1}"
            )
        else:
            self.left_title.configure(text="Primary Pane")
        if rp.doc is not None:
            self.right_title.configure(
                text=f"{self._short_name(rp.doc.file_name)} — p.{rp.current_page + 1}"
            )
        else:
            self.right_title.configure(text="Split Pane")

    def _on_panel_update(self, panel: ReaderPanel) -> None:
        self._refresh_titles()
        if panel is self.active_panel:
            self.on_active_state_changed()

    def set_split_mode(self, enabled: bool) -> None:
        if self.is_split == enabled:
            return
        self.is_split = enabled
        self.left_panel.split_flip_enabled = enabled
        self.right_panel.split_flip_enabled = enabled

        if enabled:
            self._pre_split_zoom = self.left_panel.zoom
            self.left_header.pack(fill="x", before=self.left_panel)
            if str(self.right_wrap) not in self._pane_names():
                if str(self.left_wrap) in self._pane_names():
                    self.paned.forget(self.left_wrap)
                self.paned.add(self.left_wrap, stretch="always", minsize=240, sticky="nsew")
                self.paned.add(self.right_wrap, stretch="always", minsize=240, sticky="nsew")
            self.paned.configure(bg=COLORS["border"])
            # Mirror primary document if right pane doesn't have one yet
            if self.right_panel.doc is None and self.left_panel.doc is not None:
                self.right_panel.set_document(
                    self.left_panel.doc,
                    page_num=min(self.left_panel.current_page + 1, self.left_panel.doc.page_count - 1),
                    zoom=self.left_panel.zoom,
                    reading_mode=self.left_panel.reading_mode,
                )
            self._refresh_titles()
            self._schedule_equalize()
        else:
            self._cancel_job("_equalize_job")
            was_fit = self.left_panel.fit_width_active
            self.left_panel.fit_width_active = False
            self.right_panel.fit_width_active = False
            self.left_header.pack_forget()
            self._collapse_to_single_pane()
            self.active_panel = self.left_panel
            prev_zoom, self._pre_split_zoom = self._pre_split_zoom, None
            if self.left_panel.doc is not None:
                if was_fit and prev_zoom is not None:
                    self.left_panel.set_zoom(prev_zoom)
                self.left_panel.relayout_now()
            self.on_active_state_changed()

    def _schedule_equalize(self, attempt: int = 0) -> None:
        self._cancel_job("_equalize_job")
        self._equalize_job = self.after(30 if attempt else 1, lambda: self._equalize_panes(attempt))

    def _equalize_panes(self, attempt: int = 0) -> None:
        self._equalize_job = None
        if not self.winfo_exists() or not self.is_split or self._is_closing:
            return
        total = self.paned.winfo_width()
        if total < 2 * 240 + 10:
            if attempt < 10:
                self._schedule_equalize(attempt + 1)
            return
        sash_w = int(float(self.paned.cget("sashwidth")))
        half = (total - sash_w) // 2
        try:
            self.paned.sash_place(0, half, 0)
        except tk.TclError:
            return
        self.after(40, self._fit_both_panes)

    def _fit_both_panes(self) -> None:
        if not self.winfo_exists() or not self.is_split or self._is_closing:
            return
        self.left_panel.fit_width()
        if self.right_panel.doc is not None:
            self.right_panel.fit_width()

    def set_primary_document(
        self,
        doc: Optional[PDFDocumentWrapper],
        page_num: int = 0,
        zoom: float = 1.0,
        reading_mode: str = "dark",
    ) -> None:
        self.left_panel.set_document(doc, page_num=page_num, zoom=zoom, reading_mode=reading_mode)
        if self.is_split and doc is not None and self.right_panel.doc is None:
            self.right_panel.set_document(doc, page_num=0, zoom=zoom, reading_mode=reading_mode)
        self.active_panel = self.left_panel
        self._refresh_titles()

    def set_secondary_document(self, doc: PDFDocumentWrapper, reading_mode: str = "dark") -> None:
        self.right_panel.set_document(doc, page_num=0, zoom=self.left_panel.zoom, reading_mode=reading_mode)
        self._refresh_titles()
        if self.is_split:
            self.after(40, lambda: self.right_panel.winfo_exists() and self.right_panel.fit_width())

    def apply_cursor_all(self) -> None:
        self.left_panel.apply_cursor()
        self.right_panel.apply_cursor()

    def set_reading_mode_all(self, mode: str) -> None:
        self.left_panel.set_reading_mode(mode)
        if self.right_panel.doc is not None:
            self.right_panel.set_reading_mode(mode)
