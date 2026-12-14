"""Split View container hosting two independent, resizable PDF ReaderPanels."""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from core.pdf_engine import PDFDocumentWrapper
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
    ) -> None:
        super().__init__(master, fg_color=COLORS["bg"], corner_radius=0)
        self.tool_state = tool_state
        self.on_active_state_changed = on_active_state_changed
        self.on_annotations_changed = on_annotations_changed
        self.on_ai_summarize = on_ai_summarize
        self.on_export_page_image = on_export_page_image
        self.on_open_secondary = on_open_secondary

        self.is_split: bool = False
        self.paned = tk.PanedWindow(
            self,
            orient=tk.HORIZONTAL,
            bg=COLORS["border"],
            sashwidth=6,
            sashrelief=tk.FLAT,
            bd=0,
        )
        self.paned.pack(fill="both", expand=True)

        self.left_wrap = ctk.CTkFrame(self.paned, fg_color=COLORS["bg"], corner_radius=0)
        self.right_wrap = ctk.CTkFrame(self.paned, fg_color=COLORS["bg"], corner_radius=0)

        # Mini header for right split pane (shows file + Open Different PDF + Prev/Next)
        self.right_header = ctk.CTkFrame(
            self.right_wrap, fg_color=COLORS["panel"], height=30, corner_radius=0
        )
        self.right_header.pack(fill="x")
        self.right_header.pack_propagate(False)
        self.right_title = ctk.CTkLabel(
            self.right_header, text="Split Pane", font=font_body(bold=True), text_color=COLORS["text_primary"]
        )
        self.right_title.pack(side="left", padx=8)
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
        self.paned.add(self.left_wrap, stretch="always", minsize=240)

    def relayout_now(self) -> None:
        self.left_panel.relayout_now()
        if self.is_split:
            self.right_panel.relayout_now()

    def _set_active_panel(self, panel: ReaderPanel) -> None:
        if self.active_panel is not panel:
            self.active_panel = panel
            self.on_active_state_changed()

    def _on_panel_update(self, panel: ReaderPanel) -> None:
        if panel is self.right_panel and self.right_panel.doc is not None:
            self.right_title.configure(
                text=f"{self.right_panel.doc.file_name} — p.{self.right_panel.current_page + 1}"
            )
        if panel is self.active_panel:
            self.on_active_state_changed()

    def set_split_mode(self, enabled: bool) -> None:
        if self.is_split == enabled:
            return
        self.is_split = enabled
        self.left_panel.split_flip_enabled = enabled
        self.right_panel.split_flip_enabled = enabled

        if enabled:
            if str(self.right_wrap) not in self.paned.panes():
                self.paned.add(self.right_wrap, stretch="always", minsize=240)
            # Mirror primary document if right pane doesn't have one yet
            if self.right_panel.doc is None and self.left_panel.doc is not None:
                self.right_panel.set_document(
                    self.left_panel.doc,
                    page_num=min(self.left_panel.current_page + 1, self.left_panel.doc.page_count - 1),
                    zoom=self.left_panel.zoom,
                    reading_mode=self.left_panel.reading_mode,
                )
                self.right_title.configure(
                    text=f"{self.left_panel.doc.file_name} — p.{self.right_panel.current_page + 1}"
                )
        else:
            if str(self.right_wrap) in self.paned.panes():
                self.paned.forget(self.right_wrap)
            self.active_panel = self.left_panel
            self.on_active_state_changed()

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

    def set_secondary_document(self, doc: PDFDocumentWrapper, reading_mode: str = "dark") -> None:
        self.right_panel.set_document(doc, page_num=0, zoom=self.left_panel.zoom, reading_mode=reading_mode)
        self.right_title.configure(text=f"{doc.file_name} — p.1")

    def apply_cursor_all(self) -> None:
        self.left_panel.apply_cursor()
        self.right_panel.apply_cursor()

    def set_reading_mode_all(self, mode: str) -> None:
        self.left_panel.set_reading_mode(mode)
        if self.right_panel.doc is not None:
            self.right_panel.set_reading_mode(mode)
