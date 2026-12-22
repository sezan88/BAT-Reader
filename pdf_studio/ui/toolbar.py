"""Top toolbar and contextual tool-options strip with tooltips, dividers, and active states."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import colorchooser
from typing import Any, Callable, Dict, List, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw

from core.annotations import FONT_FAMILIES, HIGHLIGHT_COLORS, hex_to_rgba_int
from ui.icons import ICON_PRIMARY, ICON_RESTING, get_icon
from ui.themes import COLORS, CTkTooltip, font_body, font_label

HIGHLIGHT_OPACITY_MIN = 0.10
HIGHLIGHT_OPACITY_MAX = 1.00
HIGHLIGHT_OPACITY_STEP = 0.05
HIGHLIGHT_OPACITY_DEFAULT = 0.20


def clamp_highlight_opacity(value: Any) -> float:
    """Clamp highlight opacity to [0.10, 0.80] in 0.05 steps; non-finite -> 0.20."""
    if isinstance(value, bool):
        return HIGHLIGHT_OPACITY_DEFAULT
    try:
        num = float(value)
    except (TypeError, ValueError):
        return HIGHLIGHT_OPACITY_DEFAULT
    if not math.isfinite(num):
        return HIGHLIGHT_OPACITY_DEFAULT
    clamped = max(HIGHLIGHT_OPACITY_MIN, min(HIGHLIGHT_OPACITY_MAX, num))
    stepped = round(clamped / HIGHLIGHT_OPACITY_STEP) * HIGHLIGHT_OPACITY_STEP
    return round(max(HIGHLIGHT_OPACITY_MIN, min(HIGHLIGHT_OPACITY_MAX, stepped)), 2)


def format_opacity_percent(opacity: float) -> str:
    """Format an opacity float (e.g. 0.20) as a percentage string ('20%')."""
    return f"{int(round(clamp_highlight_opacity(opacity) * 100))}%"


class ToolState:
    """Shared active tool & formatting configuration."""

    def __init__(self, default_font: str = "Inter", default_font_size: int = 13) -> None:
        self.active_tool: str = "arrow"  # arrow, select, highlighter, pen, eraser, text, image, sticky, shape
        self.highlight_color: str = "#FFFF99"
        self.highlight_opacity: float = HIGHLIGHT_OPACITY_DEFAULT
        self.pen_color: str = "#e94560"
        self.pen_width: int = 3
        self.eraser_size: int = 12
        self.text_font: str = default_font if default_font in FONT_FAMILIES else "Inter"
        self.text_size: int = max(8, min(72, int(default_font_size)))
        self.text_color: str = "#e94560"
        self.text_bold: bool = False
        self.text_italic: bool = False
        self.text_underline: bool = False
        self.shape_type: str = "rect"  # rect, ellipse, arrow, line
        self.shape_border_color: str = "#e94560"
        self.shape_fill_color: str = "#0f3460"
        self.shape_fill_opacity: float = 0.25
        self.shape_stroke_width: int = 2


class Toolbar(ctk.CTkFrame):
    """Two-tier modern toolbar: primary action groups + dynamic contextual options bar."""

    def __init__(
        self,
        master: tk.Widget,
        tool_state: ToolState,
        callbacks: Dict[str, Callable[..., Any]],
    ) -> None:
        super().__init__(master, fg_color=COLORS["panel"], corner_radius=0)
        self.tool_state = tool_state
        self.cb = callbacks
        self._tool_buttons: Dict[str, ctk.CTkButton] = {}
        self._action_buttons: Dict[str, ctk.CTkButton] = {}
        self._tts_visible: bool = False
        self._last_doc_sig = None
        self._last_btn_sig = None

        # Primary Bar
        self.primary = ctk.CTkFrame(self, fg_color=COLORS["panel"], height=42, corner_radius=0)
        self.primary.pack(fill="x", padx=6, pady=(4, 2))

        # Divider line
        tk.Frame(self, height=1, bg=COLORS["border"]).pack(fill="x")

        # Contextual Bar
        self.context_bar = ctk.CTkFrame(self, fg_color=COLORS["bg"], height=36, corner_radius=0)
        self.context_bar.pack(fill="x", padx=6, pady=2)
        self.context_bar.pack_propagate(False)

        tk.Frame(self, height=1, bg=COLORS["border"]).pack(fill="x")

        self._search_state: Dict[str, Any] = {"open": False, "query": "", "count": "0 of 0"}
        self._search_debounce_id: Optional[str] = None
        self._tool_before_search: Optional[str] = None
        self._search_had_focus: bool = False
        self._search_caret: int = 0
        self._search_host: Any = None
        self._search_entry: Optional[ctk.CTkEntry] = None
        self._search_count_lbl: Optional[ctk.CTkLabel] = None
        self._nav_search_group: Optional[ctk.CTkFrame] = None

        self._build_primary_bar()
        self.rebuild_context_bar()

    def _add_divider(self, parent: tk.Widget) -> None:
        tk.Frame(parent, width=1, height=22, bg=COLORS["divider"]).pack(
            side="left", padx=5, pady=4
        )

    def _make_btn(
        self,
        parent: tk.Widget,
        text: str,
        tooltip: str,
        command: Callable[[], None],
        width: int = 34,
        key: Optional[str] = None,
        is_tool: bool = False,
    ) -> ctk.CTkButton:
        _ICON_MAP = {
            "open": "open", "save": "save", "undo": "undo", "redo": "redo",
            "search": "search", "zoom_out": "zoom_out", "zoom_in": "zoom_in",
            "split_view": "split", "focus": "focus",
            "settings": "settings", "pointer": "pointer", "arrow": "pointer", "select": "select",
            "highlighter": "highlighter", "pen": "pen", "eraser": "eraser",
            "text": "text", "image": "image", "sticky": "sticky", "shape": "shape",
            "tts": "tts", "screenshot": "screenshot",
        }
        img = get_icon(_ICON_MAP[key], 18) if key in _ICON_MAP else None
        btn = ctk.CTkButton(
            parent,
            text="" if img is not None else text,
            image=img,
            width=width,
            height=30,
            corner_radius=6,
            fg_color="transparent",
            hover_color=COLORS["btn_hover"],
            text_color=COLORS["text_primary"],
            font=font_body(bold=True),
            command=command,
        )
        btn.pack(side="left", padx=2)
        CTkTooltip(btn, tooltip)
        if key:
            if is_tool:
                self._tool_buttons[key] = btn
            else:
                self._action_buttons[key] = btn
        return btn

    def _build_primary_bar(self) -> None:
        p = self.primary

        # File group
        self._make_btn(p, "📂", "Open PDF (Ctrl+O)", self.cb["open"], key="open")
        self._make_btn(p, "💾", "Save with Annotations (Ctrl+S)", self.cb["save"], key="save")
        self._make_btn(p, "Save As", "Save As...", self.cb["save_as"], width=62, key="save_as")
        self._make_btn(p, "Merge", "Merge multiple PDFs", self.cb["merge"], width=54)
        self._make_btn(p, "Split", "Split PDF by page range", self.cb["split"], width=46, key="split")
        self._make_btn(p, "Export", "Export current page as PNG/JPG", self.cb["export_img"], width=54, key="export_img")
        self._add_divider(p)

        # History & Search
        self._make_btn(p, "↩", "Undo (Ctrl+Z)", self.cb["undo"], key="undo")
        self._make_btn(p, "↪", "Redo (Ctrl+Y)", self.cb["redo"], key="redo")
        self._make_btn(p, "🔍", "Search inside PDF (Ctrl+F)", self.cb["search"], key="search")
        self._add_divider(p)

        # View group
        self._make_btn(p, "−", "Zoom Out (Ctrl+-)", self.cb["zoom_out"], width=28, key="zoom_out")
        self._zoom_editing = False
        self._last_zoom_value = 1.0
        self.zoom_var = tk.StringVar(value="100%")
        self.zoom_entry = ctk.CTkEntry(
            p, width=60, height=28, textvariable=self.zoom_var, justify="center",
            fg_color=COLORS["surface"], border_color=COLORS["border"], border_width=1,
            text_color=COLORS["text_primary"], font=font_body(),
        )
        self.zoom_entry.pack(side="left", padx=2)
        self.zoom_entry.bind("<Return>", self._on_zoom_entry_commit)
        self.zoom_entry.bind("<KP_Enter>", self._on_zoom_entry_commit)
        self.zoom_entry.bind("<FocusIn>", self._on_zoom_entry_focus_in)
        self.zoom_entry.bind("<FocusOut>", self._on_zoom_entry_revert)
        self.zoom_entry.bind("<Escape>", self._on_zoom_entry_revert)
        self.zoom_entry.bind("<Double-Button-1>", lambda _e: self.cb["zoom_reset"]())
        CTkTooltip(self.zoom_entry, "Type a zoom % (50-400) and press Enter. Double-click: reset to 100%")
        self._make_btn(p, "+", "Zoom In (Ctrl++)", self.cb["zoom_in"], width=28, key="zoom_in")
        self.mode_btn = self._make_btn(
            p, "Dark", "Cycle Reading Mode (Dark / Sepia / Light)", self.cb["cycle_mode"], width=74, key="mode"
        )
        self.mode_btn.configure(image=get_icon("mode_dark", 16), compound="left")
        self._make_btn(p, "◫ Split", "Toggle Split View", self.cb["toggle_split"], width=56, key="split_view")
        self._make_btn(p, "⛶", "Focus / Distraction-Free Mode (F11)", self.cb["focus_mode"], key="focus")
        self._add_divider(p)

        # Annotation Tools
        tools = [
            ("🖱", "Default Pointer / Pan", "arrow", 32),
            ("I", "Select & Copy Text", "select", 30),
            ("🖍", "Highlighter (5 colors, adjustable opacity)", "highlighter", 34),
            ("✒", "Freehand Smooth Pen", "pen", 32),
            ("⌫", "Eraser (Click/drag to remove annotations)", "eraser", 32),
            ("T", "Typewriter", "text", 30),
            ("🖼", "Insert Image (PNG/JPG/WEBP)", "image", 32),
            ("📝", "Sticky Note", "sticky", 32),
            ("⬭", "Shape Tools (Rect/Ellipse/Arrow/Line)", "shape", 32),
        ]
        for icon, tip, key, w in tools:
            self._make_btn(
                p,
                icon,
                tip,
                lambda k=key: self._select_tool(k),
                width=w,
                key=key,
                is_tool=True,
            )
        self._add_divider(p)

        # Smart, Cloud, Security & Settings
        self._make_btn(p, "📸", "Screenshot to PDF (3s countdown)", self.cb["screenshot"], key="screenshot")
        self._make_btn(p, "🔊", "Text-to-Speech Controls", self._toggle_tts_bar, key="tts")
        self._make_btn(p, "বাং", "Translate Page to Bengali", self.cb["translate_bn"], width=38, key="translate")
        self._make_btn(p, "✨ AI", "Toggle AI Assistant Sidebar", self.cb["toggle_ai"], width=48, key="ai")
        self._make_btn(p, "☁ Sync", "Sync with Google Drive", self.cb["cloud_sync"], width=58, key="sync")
        self._make_btn(p, "🛡 Security", "Security Tools (Signatures, Steganography, Metadata)", self._open_security_menu, width=78, key="security")
        self._make_btn(p, "⚙", "Settings", self.cb["settings"], key="settings")

        self._update_tool_highlights()

    def _select_tool(self, tool_key: str) -> None:
        if tool_key == "image":
            # Image tool triggers insert dialog immediately and selects pointer
            self.cb["insert_image"]()
            return
        if tool_key == self.tool_state.active_tool and not self._tts_visible:
            return
        self.tool_state.active_tool = tool_key
        self._tts_visible = False
        self._update_tool_highlights()
        self.rebuild_context_bar()
        self.cb["tool_changed"](tool_key)

    def set_active_tool(self, tool_key: str) -> None:
        self.tool_state.active_tool = tool_key
        self._update_tool_highlights()
        self.rebuild_context_bar()

    def _update_tool_highlights(self) -> None:
        for k, btn in self._tool_buttons.items():
            active = k == self.tool_state.active_tool
            btn.configure(
                fg_color=COLORS["tool_active"] if active else "transparent",
                hover_color=COLORS["tool_active_hover"] if active else COLORS["btn_hover"],
                border_width=1 if active else 0,
                border_color=COLORS["tool_active_border"] if active else COLORS["panel"],
                text_color=COLORS["tool_active_text"] if active else COLORS["text_primary"],
            )

    def _toggle_tts_bar(self) -> None:
        self._tts_visible = not self._tts_visible
        self.rebuild_context_bar()

    def _open_security_menu(self) -> None:
        btn = self._action_buttons["security"]
        menu = tk.Menu(
            self,
            tearoff=0,
            bg=COLORS["panel"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent"],
            activeforeground=COLORS["text_primary"],
            font=font_body(),
        )
        menu.add_command(label="Verify Digital Signatures...", command=self.cb["verify_sigs"])
        menu.add_command(label="Steganography Scan...", command=self.cb["stego_scan"])
        menu.add_command(label="Strip PDF Metadata...", command=self.cb["strip_meta"])
        try:
            x = btn.winfo_rootx()
            y = btn.winfo_rooty() + btn.winfo_height()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _on_zoom_entry_focus_in(self, _e=None) -> None:
        self._zoom_editing = True
        self.zoom_entry.after(10, lambda: self.zoom_entry.select_range(0, "end"))

    def _on_zoom_entry_revert(self, _e=None) -> None:
        self._zoom_editing = False
        self.update_zoom_label(self._last_zoom_value)

    def _on_zoom_entry_commit(self, _e=None) -> str:
        raw = self.zoom_var.get().strip().replace("%", "").replace(",", ".")
        self._zoom_editing = False
        try:
            pct = float(raw)
        except ValueError:
            self.update_zoom_label(self._last_zoom_value)
            return "break"
        pct = max(50.0, min(400.0, pct))
        self.cb["zoom_set"](pct)
        self.winfo_toplevel().focus_set()
        return "break"

    def update_zoom_label(self, zoom: float) -> None:
        self._last_zoom_value = zoom
        if getattr(self, "_zoom_editing", False):
            return
        self.zoom_var.set(f"{int(round(zoom * 100))}%")

    def update_mode_label(self, mode: str) -> None:
        labels = {"dark": "Dark", "sepia": "Sepia", "light": "Light"}
        icon_name = f"mode_{mode}" if mode in labels else "mode_dark"
        self.mode_btn.configure(text=labels.get(mode, "Dark"), image=get_icon(icon_name, 16), compound="left")

    def set_split_active(self, active: bool) -> None:
        btn = self._action_buttons.get("split_view")
        if btn:
            btn.configure(fg_color=COLORS["accent"] if active else "transparent")

    def set_document_state(
        self,
        has_doc: bool,
        can_undo: bool = False,
        can_redo: bool = False,
        page_num: int = 0,
        page_count: int = 0,
    ) -> None:
        sig = (has_doc, can_undo, can_redo, page_num, page_count)
        if sig == getattr(self, "_last_doc_sig", None):
            return
        self._last_doc_sig = sig

        btn_sig = (has_doc, can_undo, can_redo)
        if btn_sig != getattr(self, "_last_btn_sig", None):
            self._last_btn_sig = btn_sig
            state_doc = "normal" if has_doc else "disabled"
            for key in (
                "save",
                "save_as",
                "split",
                "export_img",
                "search",
                "zoom_out",
                "zoom_in",
                "split_view",
                "focus",
                "screenshot",
                "tts",
                "translate",
                "sync",
            ):
                btn = self._action_buttons.get(key)
                if btn:
                    btn.configure(
                        state=state_doc,
                        text_color=COLORS["text_primary"] if has_doc else COLORS["text_disabled"],
                    )
            if hasattr(self, "zoom_entry"):
                self.zoom_entry.configure(state=state_doc)
            for btn in self._tool_buttons.values():
                btn.configure(
                    state=state_doc,
                    text_color=COLORS["text_primary"] if has_doc else COLORS["text_disabled"],
                )

            if "undo" in self._action_buttons:
                self._action_buttons["undo"].configure(
                    state="normal" if (has_doc and can_undo) else "disabled",
                    text_color=COLORS["text_primary"] if (has_doc and can_undo) else COLORS["text_disabled"],
                )
            if "redo" in self._action_buttons:
                self._action_buttons["redo"].configure(
                    state="normal" if (has_doc and can_redo) else "disabled",
                    text_color=COLORS["text_primary"] if (has_doc and can_redo) else COLORS["text_disabled"],
                )

        prev_total = getattr(self, "_cur_total", -1)
        self._cur_page = page_num
        self._cur_total = page_count
        if not self._tts_visible and self.tool_state.active_tool in ("arrow", "select", "sticky"):
            entry = getattr(self, "_nav_page_entry", None)
            tot_lbl = getattr(self, "_nav_total_lbl", None)
            if (
                entry is not None
                and tot_lbl is not None
                and entry.winfo_exists()
                and prev_total == page_count
            ):
                if self.focus_get() is not entry:
                    entry.delete(0, "end")
                    entry.insert(0, str(page_num + 1) if page_count > 0 else "0")
            else:
                self.rebuild_context_bar()

    # ------------------------------------------------------------------
    # Contextual Bar Builders
    # ------------------------------------------------------------------
    def rebuild_context_bar(self) -> None:
        prev_entry = getattr(self, "_search_entry", None)
        if prev_entry is not None and prev_entry.winfo_exists():
            try:
                f = self.focus_get()
                self._search_had_focus = f is prev_entry or f is getattr(prev_entry, "_entry", None)
                self._search_caret = prev_entry.index("insert")
            except Exception:
                self._search_had_focus = False
        else:
            self._search_had_focus = False
        self._search_entry = None
        self._search_count_lbl = None
        self._nav_search_group = None
        self._nav_page_entry = None
        self._nav_total_lbl = None
        for child in self.context_bar.winfo_children():
            child.destroy()

        c = self.context_bar
        if self._tts_visible:
            self._build_tts_options(c)
            return

        tool = self.tool_state.active_tool
        if tool == "highlighter":
            self._build_highlighter_options(c)
        elif tool == "pen":
            self._build_pen_options(c)
        elif tool == "eraser":
            self._build_eraser_options(c)
        elif tool == "text":
            self._build_text_options(c)
        elif tool == "shape":
            self._build_shape_options(c)
        else:
            self._build_navigation_options(c)

    # ------------------------------------------------------------------
    # Search UI Host Methods (SRCH1)
    # ------------------------------------------------------------------
    def show_search_ui(self) -> None:
        was_open = bool(self._search_state.get("open"))
        if not was_open:
            cur_tool = self.tool_state.active_tool
            if cur_tool not in ("arrow", "select", "sticky"):
                self._tool_before_search = cur_tool
                self.tool_state.active_tool = "arrow"
                self._refresh_tool_buttons()
            else:
                self._tool_before_search = None
        self._search_state["open"] = True
        if not was_open or self._search_entry is None or not self._search_entry.winfo_exists():
            self.rebuild_context_bar()
        self.focus_search_entry(select_all=True)

    def hide_search_ui(self) -> None:
        if self._search_debounce_id is not None:
            try:
                self.after_cancel(self._search_debounce_id)
            except Exception:
                pass
            self._search_debounce_id = None
        was_open = bool(self._search_state.get("open"))
        self._search_state = {"open": False, "query": "", "count": "0 of 0"}
        self._search_had_focus = False
        prev_tool = self._tool_before_search
        self._tool_before_search = None
        if prev_tool and self.tool_state.active_tool == "arrow":
            self.tool_state.active_tool = prev_tool
            self._refresh_tool_buttons()
        if was_open:
            self.rebuild_context_bar()

    def set_search_count_text(self, text: str) -> None:
        self._search_state["count"] = text
        lbl = self._search_count_lbl
        if lbl is not None and lbl.winfo_exists():
            lbl.configure(text=text)

    def focus_search_entry(self, select_all: bool = True) -> None:
        entry = self._search_entry
        if entry is not None and entry.winfo_exists():
            entry.focus_set()
            if select_all:
                try:
                    entry.select_range(0, "end")
                except Exception:
                    pass

    def _close_search_from_ui(self) -> str:
        self.hide_search_ui()
        host = self._search_host
        if host is not None:
            host.hide()
            if hasattr(host, "focus_canvas"):
                host.focus_canvas()
        return "break"

    def _build_navigation_options(self, c: tk.Widget) -> None:
        cur = getattr(self, "_cur_page", 0)
        tot = getattr(self, "_cur_total", 0)

        nav_bar = ctk.CTkFrame(c, fg_color="transparent")
        nav_bar.pack(fill="x", expand=True)
        nav_bar.grid_columnconfigure(0, weight=1, uniform="navside")
        nav_bar.grid_columnconfigure(1, weight=0)
        nav_bar.grid_columnconfigure(2, weight=1, uniform="navside")

        left_grp = ctk.CTkFrame(nav_bar, fg_color="transparent")
        left_grp.grid(row=0, column=0, sticky="w")

        thumbs_btn = ctk.CTkButton(
            left_grp,
            text="",
            image=get_icon("thumbs", 16, ICON_PRIMARY),
            width=34,
            height=24,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            state="normal" if tot > 0 else "disabled",
            command=self.cb["toggle_thumbs"],
        )
        thumbs_btn.pack(side="left", padx=(4, 0), pady=4)
        CTkTooltip(thumbs_btn, "Toggle Thumbnail Panel (Ctrl+B)")
        self._nav_thumbs_btn = thumbs_btn

        if self._search_state.get("open"):
            s_grp = ctk.CTkFrame(left_grp, fg_color="transparent")
            s_grp.pack(side="left", padx=(8, 0))
            self._nav_search_group = s_grp

            s_entry = ctk.CTkEntry(
                s_grp,
                placeholder_text="Search in PDF...",
                width=220,
                height=24,
                font=font_body(),
                fg_color=COLORS["surface"],
                border_color=COLORS["cyan_dim"],
            )
            q_val = self._search_state.get("query", "")
            if q_val:
                s_entry.insert(0, q_val)
            s_entry.pack(side="left", padx=(0, 4), pady=4)
            self._search_entry = s_entry

            _ignore_keys = {
                "Shift_L", "Shift_R", "Control_L", "Control_R",
                "Alt_L", "Alt_R", "Left", "Right", "Up", "Down",
                "Home", "End", "Return", "Escape",
            }

            def _schedule_query(evt=None) -> None:
                if evt is not None and getattr(evt, "keysym", "") in _ignore_keys:
                    return
                q = s_entry.get()
                self._search_state["query"] = q
                if self._search_debounce_id is not None:
                    try:
                        self.after_cancel(self._search_debounce_id)
                    except Exception:
                        pass
                def _run() -> None:
                    self._search_debounce_id = None
                    if self._search_host is not None:
                        self._search_host.set_query(q)
                self._search_debounce_id = self.after(200, _run)

            def _on_return(_e=None) -> str:
                if self._search_host is not None:
                    self._search_host.next()
                return "break"

            def _on_shift_return(_e=None) -> str:
                if self._search_host is not None:
                    self._search_host.prev()
                return "break"

            s_entry.bind("<KeyRelease>", _schedule_query)
            s_entry.bind("<Return>", _on_return)
            s_entry.bind("<Shift-Return>", _on_shift_return)
            s_entry.bind("<Escape>", lambda _e: self._close_search_from_ui())

            c_lbl = ctk.CTkLabel(
                s_grp,
                text=self._search_state.get("count", "0 of 0"),
                width=58,
                anchor="center",
                font=font_body(),
                text_color=COLORS["text_secondary"],
            )
            c_lbl.pack(side="left", padx=2, pady=4)
            self._search_count_lbl = c_lbl

            up_btn = ctk.CTkButton(
                s_grp, text="▲", width=28, height=24, fg_color=COLORS["surface"],
                hover_color=COLORS["btn_hover"],
                command=lambda: self._search_host.prev() if self._search_host is not None else None,
            )
            up_btn.pack(side="left", padx=1, pady=4)
            CTkTooltip(up_btn, "Previous match (Shift+Enter)")

            dn_btn = ctk.CTkButton(
                s_grp, text="▼", width=28, height=24, fg_color=COLORS["surface"],
                hover_color=COLORS["btn_hover"],
                command=lambda: self._search_host.next() if self._search_host is not None else None,
            )
            dn_btn.pack(side="left", padx=1, pady=4)
            CTkTooltip(dn_btn, "Next match (Enter)")

            close_btn = ctk.CTkButton(
                s_grp, text="✕", width=28, height=24, fg_color="transparent",
                hover_color=COLORS["btn_hover"],
                command=self._close_search_from_ui,
            )
            close_btn.pack(side="left", padx=(1, 0), pady=4)
            CTkTooltip(close_btn, "Close search (Esc)")

            if self._search_had_focus:
                try:
                    s_entry.focus_set()
                    s_entry.icursor(self._search_caret)
                except Exception:
                    pass

        cluster = ctk.CTkFrame(nav_bar, fg_color="transparent")
        cluster.grid(row=0, column=1)
        self._nav_cluster = cluster

        prev_btn = ctk.CTkButton(
            cluster,
            text="",
            image=get_icon("prev", 16, ICON_PRIMARY),
            width=34,
            height=24,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            state="normal" if tot > 0 else "disabled",
            command=self.cb["prev_page"],
        )
        prev_btn.pack(side="left", padx=(0, 4), pady=4)
        CTkTooltip(prev_btn, "Previous Page")
        self._nav_prev_btn = prev_btn

        page_entry = ctk.CTkEntry(
            cluster,
            width=46,
            height=24,
            font=font_body(),
            justify="center",
            fg_color=COLORS["surface"],
            border_color=COLORS["border"],
        )
        page_entry.insert(0, str(cur + 1) if tot > 0 else "0")
        page_entry.pack(side="left", padx=0, pady=4)

        def go(_e=None) -> None:
            try:
                p = int(page_entry.get().strip()) - 1
                self.cb["goto_page"](p)
            except Exception:
                pass

        page_entry.bind("<Return>", go)
        self._nav_page_entry = page_entry

        self._nav_total_lbl = ctk.CTkLabel(
            cluster,
            text=f"/ {tot}",
            width=0,
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self._nav_total_lbl.pack(side="left", padx=(4, 4), pady=4)

        next_btn = ctk.CTkButton(
            cluster,
            text="",
            image=get_icon("next", 16, ICON_PRIMARY),
            width=34,
            height=24,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            state="normal" if tot > 0 else "disabled",
            command=self.cb["next_page"],
        )
        next_btn.pack(side="left", padx=(4, 0), pady=4)
        CTkTooltip(next_btn, "Next Page")
        self._nav_next_btn = next_btn

        stats_btn = ctk.CTkButton(
            nav_bar,
            text="📊 Reading Stats",
            width=112,
            height=24,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(),
            state="normal" if tot > 0 else "disabled",
            command=self.cb["reading_stats"],
        )
        stats_btn.grid(row=0, column=2, sticky="e", padx=6, pady=4)
        self._nav_stats_btn = stats_btn

    def _build_highlighter_options(self, c: tk.Widget) -> None:
        ctk.CTkLabel(
            c,
            text="Highlight Color:",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        ).pack(side="left", padx=(8, 6))

        for name, hex_c in HIGHLIGHT_COLORS.items():
            selected = hex_c == self.tool_state.highlight_color
            btn = ctk.CTkButton(
                c,
                text="✓" if selected else "",
                width=26,
                height=24,
                fg_color=hex_c,
                hover_color=hex_c,
                text_color="#111111",
                border_width=2 if selected else 1,
                border_color=COLORS["tool_active_border"] if selected else COLORS["border"],
                command=lambda col=hex_c: self._set_highlight_color(col),
            )
            btn.pack(side="left", padx=3, pady=4)
            CTkTooltip(btn, name)

        ctk.CTkFrame(c, width=1, height=22, fg_color=COLORS["border"]).pack(
            side="left", padx=8, pady=4
        )

        ctk.CTkLabel(
            c,
            text="Opacity",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        ).pack(side="left", padx=(0, 6))

        preview_lbl = ctk.CTkLabel(c, text="", width=28, height=16)
        preview_lbl.pack(side="left", padx=(0, 6))

        def _update_preview(opacity: float) -> None:
            w, h = 28, 16
            base = Image.new("RGBA", (w, h), (255, 255, 255, 255))
            bdraw = ImageDraw.Draw(base)
            bdraw.rectangle([w // 2, 0, w, h], fill=(30, 30, 46, 255))
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            odraw.rectangle([0, 0, w, h], fill=hex_to_rgba_int(self.tool_state.highlight_color, opacity))
            comp = Image.alpha_composite(base, overlay)
            ctk_img = ctk.CTkImage(light_image=comp, dark_image=comp, size=(w, h))
            preview_lbl.configure(image=ctk_img)
            preview_lbl._preview_img = ctk_img  # keep reference

        cur_op = clamp_highlight_opacity(self.tool_state.highlight_opacity)
        self.tool_state.highlight_opacity = cur_op
        _update_preview(cur_op)

        op_lbl = ctk.CTkLabel(
            c,
            text=format_opacity_percent(cur_op),
            width=36,
            font=font_body(),
        )

        def on_op(v: float) -> None:
            new_op = clamp_highlight_opacity(v / 100.0)
            self.tool_state.highlight_opacity = new_op
            op_lbl.configure(text=format_opacity_percent(new_op))
            _update_preview(new_op)

        op_slider = ctk.CTkSlider(
            c,
            from_=int(HIGHLIGHT_OPACITY_MIN * 100),
            to=int(HIGHLIGHT_OPACITY_MAX * 100),
            number_of_steps=18,
            width=130,
            command=on_op,
            button_color=COLORS["highlight"],
            progress_color=COLORS["accent"],
        )
        op_slider.set(int(round(cur_op * 100)))
        op_slider.pack(side="left", padx=4)
        CTkTooltip(op_slider, "Highlighter opacity")
        op_lbl.pack(side="left", padx=2)

        self._hl_opacity_slider = op_slider
        self._hl_opacity_label = op_lbl

    def _set_highlight_color(self, hex_c: str) -> None:
        self.tool_state.highlight_color = hex_c
        self.rebuild_context_bar()

    def _build_pen_options(self, c: tk.Widget) -> None:
        ctk.CTkLabel(c, text="Pen Color:", font=font_body(), text_color=COLORS["text_secondary"]).pack(
            side="left", padx=(8, 6)
        )
        color_btn = ctk.CTkButton(
            c,
            text="",
            width=28,
            height=22,
            fg_color=self.tool_state.pen_color,
            hover_color=self.tool_state.pen_color,
            border_width=1,
            border_color="#ffffff",
            command=self._pick_pen_color,
        )
        color_btn.pack(side="left", padx=(0, 12))
        CTkTooltip(color_btn, "Choose Pen Color")

        ctk.CTkLabel(c, text="Width:", font=font_body(), text_color=COLORS["text_secondary"]).pack(
            side="left", padx=(4, 6)
        )
        val_lbl = ctk.CTkLabel(
            c, text=f"{self.tool_state.pen_width}px", width=36, font=font_body(bold=True)
        )

        def on_slide(v: float) -> None:
            self.tool_state.pen_width = int(round(v))
            val_lbl.configure(text=f"{self.tool_state.pen_width}px")

        slider = ctk.CTkSlider(
            c, from_=1, to=20, number_of_steps=19, width=140, command=on_slide,
            button_color=COLORS["highlight"], progress_color=COLORS["accent"],
        )
        slider.set(self.tool_state.pen_width)
        slider.pack(side="left", padx=4)
        val_lbl.pack(side="left", padx=4)

    def _pick_pen_color(self) -> None:
        _, hex_c = colorchooser.askcolor(color=self.tool_state.pen_color, title="Pen Color")
        if hex_c:
            self.tool_state.pen_color = hex_c
            self.rebuild_context_bar()

    def _build_eraser_options(self, c: tk.Widget) -> None:
        ctk.CTkLabel(
            c, text="Eraser Radius:", font=font_body(), text_color=COLORS["text_secondary"]
        ).pack(side="left", padx=(8, 6))
        val_lbl = ctk.CTkLabel(
            c, text=f"{self.tool_state.eraser_size}px", width=40, font=font_body(bold=True)
        )

        def on_slide(v: float) -> None:
            self.tool_state.eraser_size = int(round(v))
            val_lbl.configure(text=f"{self.tool_state.eraser_size}px")

        slider = ctk.CTkSlider(
            c, from_=4, to=40, number_of_steps=36, width=160, command=on_slide,
            button_color=COLORS["highlight"], progress_color=COLORS["accent"],
        )
        slider.set(self.tool_state.eraser_size)
        slider.pack(side="left", padx=4)
        val_lbl.pack(side="left", padx=4)

    def _build_text_options(self, c: tk.Widget) -> None:
        ctk.CTkLabel(c, text="Font:", font=font_body(), text_color=COLORS["text_secondary"]).pack(
            side="left", padx=(8, 4)
        )
        font_menu = ctk.CTkOptionMenu(
            c,
            values=FONT_FAMILIES,
            width=130,
            height=24,
            font=font_body(),
            fg_color=COLORS["surface"],
            button_color=COLORS["accent"],
            command=lambda f: setattr(self.tool_state, "text_font", f),
        )
        font_menu.set(self.tool_state.text_font)
        font_menu.pack(side="left", padx=4)

        sizes = [str(s) for s in (8, 9, 10, 11, 12, 13, 14, 16, 18, 20, 24, 28, 32, 36, 48, 60, 72)]
        size_menu = ctk.CTkOptionMenu(
            c,
            values=sizes,
            width=64,
            height=24,
            font=font_body(),
            fg_color=COLORS["surface"],
            button_color=COLORS["accent"],
            command=lambda s: setattr(self.tool_state, "text_size", int(s)),
        )
        size_menu.set(str(self.tool_state.text_size))
        size_menu.pack(side="left", padx=4)

        color_btn = ctk.CTkButton(
            c,
            text="",
            width=26,
            height=22,
            fg_color=self.tool_state.text_color,
            hover_color=self.tool_state.text_color,
            border_width=1,
            border_color="#ffffff",
            command=self._pick_text_color,
        )
        color_btn.pack(side="left", padx=6)
        CTkTooltip(color_btn, "Text Color")

        for attr, label in [("text_bold", "B"), ("text_italic", "I"), ("text_underline", "U")]:
            active = getattr(self.tool_state, attr)
            ctk.CTkButton(
                c,
                text=label,
                width=28,
                height=24,
                font=font_body(bold=True),
                fg_color=COLORS["highlight"] if active else COLORS["surface"],
                hover_color=COLORS["btn_hover"],
                command=lambda a=attr: self._toggle_text_style(a),
            ).pack(side="left", padx=2)

    def _pick_text_color(self) -> None:
        _, hex_c = colorchooser.askcolor(color=self.tool_state.text_color, title="Text Color")
        if hex_c:
            self.tool_state.text_color = hex_c
            self.rebuild_context_bar()

    def _toggle_text_style(self, attr: str) -> None:
        setattr(self.tool_state, attr, not getattr(self.tool_state, attr))
        self.rebuild_context_bar()

    def _build_shape_options(self, c: tk.Widget) -> None:
        for key, label in [("rect", "Rect"), ("ellipse", "Ellipse"), ("arrow", "Arrow"), ("line", "Line")]:
            active = key == self.tool_state.shape_type
            ctk.CTkButton(
                c,
                text=label,
                width=54,
                height=24,
                font=font_body(),
                fg_color=COLORS["highlight"] if active else COLORS["surface"],
                hover_color=COLORS["btn_hover"],
                command=lambda k=key: self._set_shape_type(k),
            ).pack(side="left", padx=2, pady=4)

        ctk.CTkLabel(c, text="Border:", font=font_body(), text_color=COLORS["text_secondary"]).pack(
            side="left", padx=(8, 3)
        )
        ctk.CTkButton(
            c,
            text="",
            width=24,
            height=22,
            fg_color=self.tool_state.shape_border_color,
            hover_color=self.tool_state.shape_border_color,
            border_width=1,
            border_color="#fff",
            command=self._pick_shape_border,
        ).pack(side="left", padx=2)

        ctk.CTkLabel(c, text="Fill:", font=font_body(), text_color=COLORS["text_secondary"]).pack(
            side="left", padx=(8, 3)
        )
        fill_col = self.tool_state.shape_fill_color or COLORS["bg"]
        ctk.CTkButton(
            c,
            text="∅" if not self.tool_state.shape_fill_color else "",
            width=24,
            height=22,
            fg_color=fill_col,
            hover_color=fill_col,
            border_width=1,
            border_color="#fff",
            command=self._pick_shape_fill,
        ).pack(side="left", padx=2)

        ctk.CTkButton(
            c,
            text="No Fill",
            width=48,
            height=22,
            font=("Segoe UI", 10),
            fg_color=COLORS["surface"],
            command=lambda: self._clear_shape_fill(),
        ).pack(side="left", padx=2)

        op_lbl = ctk.CTkLabel(
            c, text=f"{int(self.tool_state.shape_fill_opacity * 100)}%", width=36, font=font_body()
        )

        def on_op(v: float) -> None:
            self.tool_state.shape_fill_opacity = round(v / 100.0, 2)
            op_lbl.configure(text=f"{int(round(v))}%")

        op_slider = ctk.CTkSlider(
            c, from_=0, to=100, width=85, command=on_op,
            button_color=COLORS["highlight"], progress_color=COLORS["accent"],
        )
        op_slider.set(int(self.tool_state.shape_fill_opacity * 100))
        op_slider.pack(side="left", padx=4)
        op_lbl.pack(side="left", padx=2)

        sw_menu = ctk.CTkOptionMenu(
            c,
            values=["1px", "2px", "3px", "4px", "6px", "8px", "10px"],
            width=66,
            height=24,
            font=font_body(),
            fg_color=COLORS["surface"],
            command=lambda v: setattr(self.tool_state, "shape_stroke_width", int(v.replace("px", ""))),
        )
        sw_menu.set(f"{self.tool_state.shape_stroke_width}px")
        sw_menu.pack(side="left", padx=4)

    def _set_shape_type(self, k: str) -> None:
        self.tool_state.shape_type = k
        self.rebuild_context_bar()

    def _pick_shape_border(self) -> None:
        _, hex_c = colorchooser.askcolor(color=self.tool_state.shape_border_color, title="Border Color")
        if hex_c:
            self.tool_state.shape_border_color = hex_c
            self.rebuild_context_bar()

    def _pick_shape_fill(self) -> None:
        _, hex_c = colorchooser.askcolor(
            color=self.tool_state.shape_fill_color or "#0f3460", title="Fill Color"
        )
        if hex_c:
            self.tool_state.shape_fill_color = hex_c
            self.rebuild_context_bar()

    def _clear_shape_fill(self) -> None:
        self.tool_state.shape_fill_color = ""
        self.rebuild_context_bar()

    def _build_tts_options(self, c: tk.Widget) -> None:
        ctk.CTkLabel(c, text="Text-to-Speech:", font=font_body(bold=True)).pack(
            side="left", padx=(8, 6)
        )
        ctk.CTkButton(
            c, text="▶ Read Page", width=88, height=24,
            fg_color=COLORS["highlight"], hover_color=COLORS["highlight_hover"],
            font=font_body(bold=True), command=self.cb["tts_play"],
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            c, text="⏸ Pause/Resume", width=102, height=24,
            fg_color=COLORS["surface"], hover_color=COLORS["btn_hover"],
            font=font_body(), command=self.cb["tts_pause"],
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            c, text="⏹ Stop", width=62, height=24,
            fg_color=COLORS["surface"], hover_color=COLORS["btn_hover"],
            font=font_body(), command=self.cb["tts_stop"],
        ).pack(side="left", padx=3)

        spd_lbl = ctk.CTkLabel(c, text="1.0x", width=36, font=font_body(bold=True))

        def on_spd(v: float) -> None:
            spd = round(v, 1)
            spd_lbl.configure(text=f"{spd:.1f}x")
            self.cb["tts_speed"](spd)

        spd_slider = ctk.CTkSlider(
            c, from_=0.5, to=2.0, number_of_steps=15, width=100, command=on_spd,
            button_color=COLORS["highlight"], progress_color=COLORS["accent"],
        )
        spd_slider.set(1.0)
        spd_slider.pack(side="left", padx=6)
        spd_lbl.pack(side="left", padx=2)

        voices = self.cb["tts_get_voices"]()
        if voices:
            names = [name for _, name in voices]
            v_map = {name: vid for vid, name in voices}
            v_menu = ctk.CTkOptionMenu(
                c,
                values=names,
                width=180,
                height=24,
                font=font_body(),
                fg_color=COLORS["surface"],
                command=lambda n: self.cb["tts_voice"](v_map[n]),
            )
            v_menu.set(names[0])
            v_menu.pack(side="left", padx=6)

        ctk.CTkButton(
            c, text="✕", width=26, height=22, fg_color="transparent",
            hover_color=COLORS["btn_hover"], command=self._toggle_tts_bar,
        ).pack(side="right", padx=4)
