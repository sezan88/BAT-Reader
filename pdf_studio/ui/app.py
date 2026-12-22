"""Main PDF Studio application window, multi-tab workspace, home screen, and dialogs."""

from __future__ import annotations

import io
import logging
import os
import re
import threading
import tkinter as tk
from dataclasses import dataclass
from tkinter import filedialog, messagebox
from typing import Any, Callable, Dict, List, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from core.file_manager import (
    export_page_as_image,
    extract_single_page,
    get_pdf_preview_info,
    merge_pdfs,
    split_pdf,
)
from core.pdf_engine import PDFDocumentWrapper, PDFStudioError
from core.security import (
    METADATA_FIELDS,
    SecretVault,
    read_pdf_metadata,
    scan_pdf_steganography,
    strip_pdf_metadata,
    verify_pdf_signatures,
)
from db.storage import StorageManager
from ui.assets import resolve_asset
from ui.icons import get_icon
from ui.pomodoro import PomodoroController, PomodoroPopup
from ui.recent_grid import RecentGrid
from ui.sidebar import RightSidebar
from ui.split_view import SplitViewContainer
from ui.themes import COLORS, apply_global_theme, font_body, font_heading, font_label
from ui.thumbnail_panel import ThumbnailPanel
from ui.toolbar import ToolState, Toolbar
from ui.win_frame import CaptionButtons, CustomFrame, scale_px
from ui.win_titlebar import apply_dark_titlebar
from utils.ai_sidebar import AISidebarService
from utils.cloud_sync import CloudSyncManager
from utils.screenshot import capture_screenshot_with_countdown
from utils.tracker import ReadingTracker, format_duration
from utils.translate import translate_to_bengali_async
from utils.tts import TTSManager

logger = logging.getLogger("pdf_studio.app")


@dataclass
class TabSession:
    """State for an open PDF document tab."""

    tab_id: str
    doc: PDFDocumentWrapper
    current_page: int = 0
    zoom: float = 1.0
    reading_mode: str = "dark"


def _parse_dnd_paths(raw_data: str) -> List[str]:
    """Parse TkinterDnD file drop string (handles {paths with spaces})."""
    tokens = re.findall(r"\{([^}]+)\}|(\S+)", raw_data or "")
    return [a or b for a, b in tokens if (a or b)]


class PDFStudioApp(ctk.CTk, TkinterDnD.DnDWrapper):
    """Production PDF Reader & Editor desktop application."""

    def __init__(self, startup_hooks=None) -> None:
        super().__init__()
        _p = startup_hooks.on_progress if startup_hooks is not None else (lambda *_a: None)
        if startup_hooks is not None:
            self.withdraw()
            startup_hooks.on_root_ready(self)
        slow_s = os.environ.get("BATREADER_DEBUG_SLOW_INIT")
        if slow_s:
            try:
                import time
                time.sleep(float(slow_s))
            except Exception:
                pass
        self.TkdndVersion = TkinterDnD._require(self)
        apply_global_theme()

        self.title("BAT RΞΔDΞR 🦇")
        self.geometry("1380x860")
        self.minsize(980, 620)
        self.configure(fg_color=COLORS["bg"])
        self._apply_app_icon()

        # Core services
        self.storage = StorageManager()
        _p(0.78, "Opening storage")
        self.vault = SecretVault()
        _p(0.82, "Preparing secure vault")
        self.tracker = ReadingTracker(self.storage)
        self.ai_service = AISidebarService(self.vault)
        self.cloud_sync = CloudSyncManager(self.storage, self.vault)
        self.tts = TTSManager()
        self.pomodoro = PomodoroController(self.storage)
        _p(0.87, "Starting services")

        settings = self.storage.get_settings()
        self.reading_mode: str = str(settings.get("reading_mode", "dark"))
        self.tool_state = ToolState(
            default_font=str(settings.get("font_family", "Inter")),
            default_font_size=int(settings.get("font_size", 13)),
        )

        # Tabs & Special Mode State
        self._tabs: Dict[str, TabSession] = {}
        self._tab_order: List[str] = []
        self._active_tab_id: Optional[str] = None
        self._tab_counter: int = 0
        self._secondary_docs: List[PDFDocumentWrapper] = []

        self._focus_mode: bool = False
        self._pomodoro_popup: Optional[PomodoroPopup] = None
        self._sync_status_text: str = (
            "Connected" if self.cloud_sync.is_connected() else "Not Connected"
        )
        self._autosave_counter_sec: int = 0
        self._settings_cache: dict = self.storage.get_settings()
        self._recent_thumbs: List[ImageTk.PhotoImage] = []
        self._closing: bool = False
        self._custom_frame: Optional[CustomFrame] = None
        self._caption_buttons: Optional[CaptionButtons] = None
        self._title_logo_img: Optional[ctk.CTkImage] = None
        self._title_logo_lbl: Optional[ctk.CTkLabel] = None
        self._frame_refreshed_on_show: bool = False

        self._build_layout()
        self._setup_custom_titlebar()
        _p(0.92, "Building interface")
        self._bind_shortcuts()
        self._setup_dnd()
        _p(0.95, "Wiring shortcuts")

        self.pomodoro.add_listener(self._refresh_status_bar)
        self._show_home_screen()
        self._refresh_toolbar_state()
        self._refresh_status_bar()
        if os.environ.get("BATREADER_DEBUG_LAYOUT") == "1":
            self.after(100, lambda: self.debug_dump_layout("after_open_pdf"))
        _p(0.98, "Almost ready")
        self.after(1000, self._tick_1s)
        self.after(250, self._pomodoro_loop)
        self.cloud_sync.flush_offline_queue_async(
            on_status=lambda s: self.after(0, lambda: self._set_sync_status(s))
        )
        self.ai_service.initialize_from_vault_async(
            on_done=lambda _ok: self.after(0, self.right_sidebar._refresh_key_banner)
        )
        self.protocol("WM_DELETE_WINDOW", self._on_app_close)
        if os.environ.get("BATREADER_DEBUG_LAYOUT") == "1":
            self.after(200, lambda: self.debug_dump_layout("startup"))
            self._layout_cfg_job = None
            def _on_body_cfg(_e=None):
                if self._layout_cfg_job is not None:
                    self.after_cancel(self._layout_cfg_job)
                self._layout_cfg_job = self.after(150, lambda: self.debug_dump_layout("resize"))
            self.body_frame.bind("<Configure>", _on_body_cfg, add="+")

    def _apply_app_icon(self) -> None:
        icons_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "icons"
        )
        ico_path = os.path.join(icons_dir, "logo.ico")
        png_path = os.path.join(icons_dir, "logo.png")
        try:
            if os.path.isfile(ico_path):
                self.iconbitmap(ico_path)
            if os.path.isfile(png_path):
                with Image.open(png_path) as im:
                    self._app_icon_photo = ImageTk.PhotoImage(
                        im.resize((64, 64), Image.Resampling.LANCZOS)
                    )
                self.iconphoto(True, self._app_icon_photo)
        except Exception as exc:
            logger.warning("Could not set app icon: %s", exc)

    # ------------------------------------------------------------------
    # Browser-style Custom Title Bar (TB2; falls back to native)
    # ------------------------------------------------------------------
    def _setup_custom_titlebar(self) -> None:
        if os.environ.get("BATREADER_NATIVE_TITLEBAR", "").strip() == "1":
            return
        try:
            drag_targets: List[tk.Widget] = [self.tab_bar, self.tabs_canvas, self.tabs_inner]
            tab_bar_cv = getattr(self.tab_bar, "_canvas", None)
            if tab_bar_cv is not None:
                drag_targets.append(tab_bar_cv)
            inner_cv = getattr(self.tabs_inner, "_canvas", None)
            if inner_cv is not None:
                drag_targets.append(inner_cv)

            frame = CustomFrame(
                self,
                drag_widgets=drag_targets,
                resize_grips=True,
                border_color=COLORS["border"],
                grip_bg=COLORS["bg"],
            )
            if not frame.attach():
                return
            self._custom_frame = frame

            # Left: logo only (no title text anywhere in the title row)
            logo_path = resolve_asset("assets", "icons", "logo.png")
            if logo_path is not None and os.path.isfile(str(logo_path)):
                try:
                    with Image.open(logo_path) as im:
                        pil_logo = im.convert("RGBA").resize(
                            (20, 20), Image.Resampling.LANCZOS
                        )
                    self._title_logo_img = ctk.CTkImage(
                        light_image=pil_logo, dark_image=pil_logo, size=(20, 20)
                    )
                    self._title_logo_lbl = ctk.CTkLabel(
                        self.tab_bar,
                        text="",
                        image=self._title_logo_img,
                        width=24,
                        height=24,
                        fg_color="transparent",
                    )
                    self._title_logo_lbl.pack(
                        side="left", before=self.tabs_canvas, padx=(10, 4), pady=4
                    )
                    frame.bind_drag(self._title_logo_lbl)
                    inner_lbl = getattr(self._title_logo_lbl, "_label", None)
                    if inner_lbl is not None:
                        frame.bind_drag(inner_lbl)
                except Exception as exc:
                    logger.warning("Could not load title bar logo: %s", exc)

            # Rightmost: flat minimize / maximize-restore / close buttons
            # Packing before home_tab_btn guarantees order: [Home] [min][max][close]
            hwnd = frame.get_hwnd()
            btn_h = scale_px(36, hwnd)
            btn_w = scale_px(46, hwnd)
            caps = CaptionButtons(
                self.tab_bar,
                frame,
                bg=COLORS["bg"],
                fg=COLORS["text_primary"],
                hover_bg=COLORS["btn_hover"],
                height=btn_h,
                btn_width=btn_w,
            )
            caps.pack(side="right", fill="y", before=self.home_tab_btn)
            self._caption_buttons = caps
            frame.on_state_change = caps.set_maximized
            caps.set_maximized(frame.is_maximized())

            # Re-issue SWP_FRAMECHANGED once after the first deiconify/show
            def _on_first_map(_e: Any = None) -> None:
                if self._frame_refreshed_on_show:
                    return
                self._frame_refreshed_on_show = True
                if self._custom_frame is not None and self._custom_frame.is_attached:
                    self._custom_frame.refresh_frame()

            self.bind("<Map>", _on_first_map, add="+")
        except Exception:
            logger.exception("Custom title bar setup failed; keeping native title bar")
            if self._custom_frame is not None:
                try:
                    self._custom_frame.detach()
                except Exception:
                    pass
                self._custom_frame = None
            if self._caption_buttons is not None:
                try:
                    self._caption_buttons.destroy()
                except Exception:
                    pass
                self._caption_buttons = None
            if self._title_logo_lbl is not None:
                try:
                    self._title_logo_lbl.destroy()
                except Exception:
                    pass
                self._title_logo_lbl = None

    # ------------------------------------------------------------------
    # Main Layout Construction
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        # 1. Tab bar
        self.tab_bar = ctk.CTkFrame(
            self, fg_color=COLORS["bg"], height=36, corner_radius=0
        )
        self.tab_bar.pack(fill="x")
        self.tab_bar.pack_propagate(False)

        self.tabs_canvas = tk.Canvas(
            self.tab_bar,
            height=32,
            bg=COLORS["bg"],
            highlightthickness=0,
        )
        self.tabs_canvas.pack(side="left", fill="both", expand=True, padx=4, pady=2)

        self.tabs_inner = ctk.CTkFrame(self.tabs_canvas, fg_color="transparent")
        self.tabs_canvas_window = self.tabs_canvas.create_window(
            0, 0, anchor="nw", window=self.tabs_inner
        )

        def _on_tabs_configure(_event=None) -> None:
            self.tabs_canvas.configure(scrollregion=self.tabs_canvas.bbox("all"))

        self.tabs_inner.bind("<Configure>", _on_tabs_configure)

        def _on_tabs_scroll(event: tk.Event) -> None:
            self.tabs_canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")

        self.tabs_canvas.bind("<MouseWheel>", _on_tabs_scroll)

        self.home_tab_btn = ctk.CTkButton(
            self.tab_bar,
            text="Home",
            image=get_icon("home", 16),
            compound="left",
            width=76,
            height=26,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_body(bold=True),
            command=self._show_home_screen,
        )
        self.home_tab_btn.pack(side="right", padx=6, pady=4)

        # 2. Top Toolbar
        callbacks: Dict[str, Callable[..., Any]] = {
            "open": self.open_pdf_dialog,
            "save": self.save_current_pdf,
            "save_as": self.save_as_pdf,
            "merge": self.open_merge_dialog,
            "split": self.open_split_dialog,
            "export_img": lambda: self.open_export_image_dialog(),
            "undo": self.undo_action,
            "redo": self.redo_action,
            "search": self.open_search,
            "toggle_thumbs": self.toggle_thumbnails,
            "zoom_out": self.zoom_out,
            "zoom_reset": self.zoom_reset,
            "zoom_set": self.zoom_set_percent,
            "zoom_in": self.zoom_in,
            "cycle_mode": self.cycle_reading_mode,
            "toggle_split": self.toggle_split_view,
            "focus_mode": self.toggle_focus_mode,
            "tool_changed": self._on_tool_changed,
            "insert_image": self.insert_image_dialog,
            "screenshot": self.take_screenshot_to_pdf,
            "tts_play": self.tts_play_page,
            "tts_pause": self.tts_pause_resume,
            "tts_stop": self.tts_stop,
            "tts_speed": self.tts.set_speed,
            "tts_voice": self.tts.set_voice,
            "tts_get_voices": self.tts.get_voices,
            "translate_bn": self.translate_current_page,
            "toggle_ai": self.toggle_right_sidebar,
            "cloud_sync": self.sync_current_pdf,
            "verify_sigs": self.open_signature_dialog,
            "stego_scan": self.open_stego_dialog,
            "strip_meta": self.open_metadata_dialog,
            "settings": self.open_settings_dialog,
            "prev_page": lambda: self.split_view.active_panel.prev_page(),
            "next_page": lambda: self.split_view.active_panel.next_page(),
            "goto_page": lambda p: self.split_view.active_panel.goto_page(p),
            "reading_stats": self.open_reading_stats_dialog,
        }
        self.toolbar = Toolbar(self, self.tool_state, callbacks)
        self.toolbar.pack(fill="x")
        self.toolbar.update_mode_label(self.reading_mode)

        # 3. Main Body (Left Thumbnails | Center Split/Reader or Home | Right AI/Notes)
        self.body_frame = ctk.CTkFrame(self, fg_color=COLORS["bg"], corner_radius=0)
        self.body_frame.pack(fill="both", expand=True)
        self.body_frame.grid_rowconfigure(0, weight=1)
        self.body_frame.grid_columnconfigure(0, weight=0, minsize=0)
        self.body_frame.grid_columnconfigure(1, weight=1)
        self.body_frame.grid_columnconfigure(2, weight=0, minsize=0)

        self.thumb_panel = ThumbnailPanel(
            self.body_frame,
            on_select_page=self._on_thumb_select_page,
            on_delete_pages=self._on_delete_pages,
            on_reorder_pages=self._on_reorder_pages,
            on_extract_page=self._on_extract_page,
            on_duplicate_page=self._on_duplicate_page,
            on_export_page_image=self.open_export_image_dialog,
            on_slot_resized=lambda: self.split_view.relayout_now(),
        )
        self.thumb_panel.grid(row=0, column=0, sticky="nsew")
        self.body_frame.grid_columnconfigure(0, minsize=self.thumb_panel.scaled_width())

        self.center_stack = ctk.CTkFrame(
            self.body_frame, fg_color=COLORS["bg"], corner_radius=0
        )
        self.center_stack.grid(row=0, column=1, sticky="nsew")
        self.center_stack.grid_propagate(False)

        self.split_view = SplitViewContainer(
            self.center_stack,
            tool_state=self.tool_state,
            on_active_state_changed=self._on_viewer_state_changed,
            on_annotations_changed=self._on_annotations_changed,
            on_ai_summarize=self._on_ai_summarize,
            on_export_page_image=self.open_export_image_dialog,
            on_open_secondary=self.open_secondary_pdf_dialog,
            on_close_split=self._exit_split_view,
            on_before_close_split=self._confirm_close_secondary,
        )

        self.home_frame = ctk.CTkFrame(
            self.center_stack, fg_color=COLORS["bg"], corner_radius=0
        )

        self.right_sidebar = RightSidebar(
            self.body_frame,
            ai_service=self.ai_service,
            get_page_text_cb=self._get_active_page_text,
            on_jump_to_page=lambda p: self.split_view.active_panel.goto_page(p),
            on_open_settings=self.open_settings_dialog,
            get_selected_text_cb=lambda: self.split_view.active_panel._selected_text,
            confirm_external=self._confirm_external_service,
        )
        self.right_sidebar.grid(row=0, column=2, sticky="nsew")

        # 4. Bottom Status Bar
        self.status_bar = ctk.CTkFrame(
            self, fg_color=COLORS["panel"], height=30, corner_radius=0
        )
        self.status_bar.pack(fill="x", side="bottom")
        self.status_bar.pack_propagate(False)

        self.status_msg_lbl = ctk.CTkLabel(
            self.status_bar,
            text="Ready",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.status_msg_lbl.pack(side="left", padx=12)

        self.pomodoro_chip_btn = ctk.CTkButton(
            self.status_bar,
            text="🍅 50:00",
            width=112,
            height=22,
            fg_color=COLORS["surface"],
            hover_color=COLORS["accent"],
            font=font_body(bold=True),
            command=self.toggle_pomodoro_popup,
        )
        self.pomodoro_chip_btn.pack(side="right", padx=(6, 10), pady=4)

        self.sync_lbl = ctk.CTkLabel(
            self.status_bar,
            text="",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.sync_lbl.pack(side="right", padx=10)

        self.read_time_lbl = ctk.CTkLabel(
            self.status_bar,
            text="⏱ 00m 00s",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.read_time_lbl.pack(side="right", padx=10)

        self.zoom_lbl = ctk.CTkLabel(
            self.status_bar,
            text="Zoom: 100%",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        )
        self.zoom_lbl.pack(side="right", padx=10)

        self.page_lbl = ctk.CTkLabel(
            self.status_bar,
            text="No PDF open",
            font=font_body(bold=True),
            text_color=COLORS["text_primary"],
        )
        self.page_lbl.pack(side="right", padx=10)

    def _bind_shortcuts(self) -> None:
        self.bind("<Control-o>", lambda _e: self.open_pdf_dialog())
        self.bind("<Control-O>", lambda _e: self.open_pdf_dialog())
        self.bind("<Control-s>", self._on_ctrl_s)
        self.bind("<Control-S>", self._on_ctrl_s)
        self.bind("<Control-f>", lambda _e: self.open_search())
        self.bind("<Control-F>", lambda _e: self.open_search())
        self.bind("<Control-w>", lambda _e: self.close_active_tab())
        self.bind("<Control-W>", lambda _e: self.close_active_tab())
        self.bind("<Control-b>", lambda _e: self.toggle_thumbnails())
        self.bind("<Control-B>", lambda _e: self.toggle_thumbnails())
        self.bind("<Control-plus>", lambda _e: self.zoom_in())
        self.bind("<Control-equal>", lambda _e: self.zoom_in())
        self.bind("<Control-KP_Add>", lambda _e: self.zoom_in())
        self.bind("<Control-minus>", lambda _e: self.zoom_out())
        self.bind("<Control-KP_Subtract>", lambda _e: self.zoom_out())
        self.bind("<Control-z>", lambda _e: self.undo_action())
        self.bind("<Control-Z>", lambda _e: self.undo_action())
        self.bind("<Control-y>", lambda _e: self.redo_action())
        self.bind("<Control-Y>", lambda _e: self.redo_action())
        self.bind("<Control-c>", self._on_ctrl_c)
        self.bind("<Control-C>", self._on_ctrl_c)
        self.bind("<F11>", lambda _e: self.toggle_focus_mode())
        self.bind("<Escape>", self._on_escape)

    def _setup_dnd(self) -> None:
        try:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_file_drop)
        except Exception as exc:
            logger.warning("Drag-and-drop setup failed: %s", exc)

    def _on_file_drop(self, event: tk.Event) -> None:
        paths = _parse_dnd_paths(getattr(event, "data", ""))
        opened = 0
        for p in paths:
            if p.lower().endswith(".pdf") and os.path.isfile(p):
                self.open_pdf_file(p)
                opened += 1
        if opened == 0 and paths:
            messagebox.showwarning("Unsupported File", "Drop a valid .pdf file to open it in PDF Studio.")

    # ------------------------------------------------------------------
    # Home Screen & Recent Files
    # ------------------------------------------------------------------
    def _show_home_screen(self) -> None:
        self._active_tab_id = None
        self.tracker.set_active_document(None)
        self.split_view.set_primary_document(None)
        self.split_view.pack_forget()
        self.home_frame.pack(fill="both", expand=True)
        self.thumb_panel.load_document(None)
        self.thumb_panel.set_open(False, animate=False)
        self.right_sidebar.refresh_notes(None)
        self.toolbar.update_mode_label(self.reading_mode)
        self._rebuild_tab_bar()
        self._rebuild_home_screen()
        self._refresh_toolbar_state()
        self._refresh_status_bar()
        if os.environ.get("BATREADER_DEBUG_LAYOUT") == "1":
            self.after(100, lambda: self.debug_dump_layout("after_open_pdf"))

    def _rebuild_home_screen(self) -> None:
        for child in self.home_frame.winfo_children():
            child.destroy()
        self._recent_thumbs.clear()

        hero = ctk.CTkFrame(self.home_frame, fg_color="transparent")
        hero.pack(fill="x", padx=36, pady=(28, 14))

        brand_row = ctk.CTkFrame(hero, fg_color="transparent")
        brand_row.pack(anchor="w")
        png_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets",
            "icons",
            "logo.png",
        )
        if os.path.isfile(png_path):
            try:
                with Image.open(png_path) as im:
                    logo_ctk = ctk.CTkImage(light_image=im, dark_image=im, size=(52, 52))
                ctk.CTkLabel(brand_row, image=logo_ctk, text="").pack(side="left", padx=(0, 12))
            except Exception:
                pass

        ctk.CTkLabel(
            brand_row,
            text="BAT RΞΔDΞR ",
            font=("Segoe UI", 26, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(side="left")
        ctk.CTkLabel(
            brand_row,
            text="🦇",
            font=("Segoe UI", 26, "bold"),
            text_color="#000000",
        ).pack(side="left")
        ctk.CTkLabel(
            hero,
            text="Drop any PDF file anywhere on this window, or pick a recent document below.",
            font=font_label(),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", pady=(2, 12))

        actions = ctk.CTkFrame(hero, fg_color="transparent")
        actions.pack(anchor="w")
        ctk.CTkButton(
            actions,
            text="📂 Open PDF (Ctrl+O)",
            height=36,
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_label(bold=True),
            command=self.open_pdf_dialog,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            actions,
            text="📑 Merge PDFs",
            height=36,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            font=font_label(bold=True),
            command=self.open_merge_dialog,
        ).pack(side="left", padx=6)
        ctk.CTkButton(
            actions,
            text="⚙ Settings",
            height=36,
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            font=font_label(),
            command=self.open_settings_dialog,
        ).pack(side="left", padx=6)

        ctk.CTkLabel(
            self.home_frame,
            text="Recent Files",
            font=font_heading(bold=True),
            text_color=COLORS["text_primary"],
        ).pack(anchor="w", padx=36, pady=(12, 8))

        recents = self.storage.get_recent_files(48)
        grid = RecentGrid(self.home_frame, on_open_file=self.open_pdf_file)
        grid.pack(fill="both", expand=True)
        grid.set_entries(recents)

    def _recent_context_menu(self, event: tk.Event, fpath: str, fhash: str) -> None:
        menu = tk.Menu(
            self,
            tearoff=0,
            bg=COLORS["panel"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent"],
            font=font_body(),
        )
        menu.add_command(label="Open PDF", command=lambda: self.open_pdf_file(fpath))
        menu.add_command(label="View Reading Stats", command=lambda: self.open_reading_stats_dialog(fhash))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ------------------------------------------------------------------
    # Multi-Tab Management & File Opening
    # ------------------------------------------------------------------
    def open_pdf_dialog(self) -> None:
        path = filedialog.askopenfilename(
            title="Open PDF",
            filetypes=[("PDF Files", "*.pdf"), ("All Files", "*.*")],
        )
        if path:
            self.open_pdf_file(path)

    def open_secondary_pdf_dialog(self) -> None:
        path = filedialog.askopenfilename(
            title="Open PDF in Split Pane",
            filetypes=[("PDF Files", "*.pdf"), ("All Files", "*.*")],
        )
        if not path:
            return
        try:
            doc = PDFDocumentWrapper(path)
            self._secondary_docs.append(doc)
            self.split_view.set_secondary_document(doc, reading_mode=self.reading_mode)
            self.set_status_message(f"Opened '{doc.file_name}' in right split pane.")
        except PDFStudioError as exc:
            messagebox.showerror("Cannot Open PDF", str(exc))

    def open_pdf_file(self, path: str) -> None:
        abs_path = os.path.abspath(path)
        # Switch if already open in a tab
        for tid, tab in self._tabs.items():
            if tab.doc.file_path == abs_path:
                self._activate_tab(tid)
                return

        try:
            doc = PDFDocumentWrapper(abs_path)
        except PDFStudioError as exc:
            messagebox.showerror("Error Opening PDF", str(exc))
            return
        except Exception as exc:
            logger.exception("Unexpected error opening %s", abs_path)
            messagebox.showerror("Error Opening PDF", f"Unexpected error: {exc}")
            return

        settings = self.storage.get_settings()
        default_zoom = float(settings.get("default_zoom", 2.5))
        saved_zoom = self.storage.get_saved_zoom(doc.file_hash, default_zoom=default_zoom)
        stats = self.storage.get_reading_stats(doc.file_hash)
        start_page = int(stats["last_page"]) if stats else 0
        if not (0 <= start_page < doc.page_count):
            start_page = 0

        self._tab_counter += 1
        tid = f"tab_{self._tab_counter}"
        tab = TabSession(
            tab_id=tid,
            doc=doc,
            current_page=start_page,
            zoom=saved_zoom,
            reading_mode=self.reading_mode,
        )
        self._tabs[tid] = tab
        self._tab_order.append(tid)
        self._activate_tab(tid)
        if hasattr(self, "bat_fx"):
            try:
                self.bat_fx.play(self)
            except Exception:
                logger.debug("bat fx skipped", exc_info=True)

        # Save thumbnail for Recent Files in background
        def save_recent_worker() -> None:
            try:
                thumb = doc.render_thumbnail(0, max_width=130)
                buf = io.BytesIO()
                thumb.save(buf, format="PNG")
                self.storage.add_recent_file(
                    doc.file_path, doc.file_hash, doc.file_name, doc.page_count, buf.getvalue()
                )
            except Exception as exc:
                logger.warning("Recent file thumbnail update failed: %s", exc)

        threading.Thread(target=save_recent_worker, daemon=True).start()
        self.set_status_message(f"Opened {doc.file_name} ({doc.page_count} pages)")

    def _activate_tab(self, tab_id: str) -> None:
        # Persist outgoing tab position
        if self._active_tab_id and self._active_tab_id in self._tabs:
            old_tab = self._tabs[self._active_tab_id]
            old_tab.current_page = self.split_view.left_panel.current_page
            old_tab.zoom = self.split_view.left_panel.zoom

        self._active_tab_id = tab_id
        tab = self._tabs[tab_id]

        self.home_frame.pack_forget()
        self.split_view.pack(fill="both", expand=True)
        if not self.thumb_panel.is_open:
            self.thumb_panel.set_open(True, animate=False)

        self.reading_mode = tab.reading_mode
        self.toolbar.update_mode_label(tab.reading_mode)
        self.split_view.set_primary_document(
            tab.doc,
            page_num=tab.current_page,
            zoom=tab.zoom,
            reading_mode=tab.reading_mode,
        )
        self.thumb_panel.load_document(tab.doc, current_page=tab.current_page)
        self.right_sidebar.refresh_notes(tab.doc)
        self.tracker.set_active_document(
            tab.doc.file_hash,
            tab.doc.file_path,
            tab.doc.file_name,
            page_num=tab.current_page,
            zoom=tab.zoom,
        )
        self._rebuild_tab_bar()
        self._refresh_toolbar_state()
        self._refresh_status_bar()
        if os.environ.get("BATREADER_DEBUG_LAYOUT") == "1":
            self.after(100, lambda: self.debug_dump_layout("after_open_pdf"))

    def close_active_tab(self) -> None:
        if self._active_tab_id:
            self.close_tab(self._active_tab_id)

    def close_tab(self, tab_id: str) -> None:
        tab = self._tabs.get(tab_id)
        if not tab:
            return
        if tab.doc.is_dirty:
            resp = messagebox.askyesnocancel(
                "Unsaved Changes",
                f"Save annotations to '{tab.doc.file_name}' before closing?",
            )
            if resp is None:
                return
            if resp is True:
                if not self._save_doc(tab.doc):
                    return

        self.tts.stop()
        self.tracker.flush()
        tab.doc.close()
        del self._tabs[tab_id]
        self._tab_order.remove(tab_id)

        if self._tab_order:
            self._activate_tab(self._tab_order[-1])
        else:
            self.split_view.set_primary_document(None)
            self._show_home_screen()

    def _rebuild_tab_bar(self) -> None:
        for child in self.tabs_inner.winfo_children():
            child.destroy()

        for tid in self._tab_order:
            tab = self._tabs[tid]
            active = tid == self._active_tab_id
            dirty_mark = " *" if tab.doc.is_dirty else ""
            title = tab.doc.file_name
            if len(title) > 22:
                title = title[:19] + "..."

            pill = ctk.CTkFrame(
                self.tabs_inner,
                fg_color=COLORS["accent"] if active else COLORS["panel"],
                border_width=1,
                border_color=COLORS["highlight"] if active else COLORS["border"],
                corner_radius=6,
                height=28,
            )
            pill.pack(side="left", padx=3)

            lbl_btn = ctk.CTkButton(
                pill,
                text=f"{title}{dirty_mark}",
                width=120,
                height=24,
                fg_color="transparent",
                hover_color=COLORS["btn_hover"],
                text_color=COLORS["text_primary"] if active else COLORS["text_secondary"],
                font=font_body(bold=active),
                command=lambda t=tid: self._activate_tab(t),
            )
            lbl_btn.pack(side="left", padx=(4, 0))
            lbl_btn.bind(
                "<Button-3>",
                lambda e, t=tid: self._tab_context_menu(e, t),
            )

            ctk.CTkButton(
                pill,
                text="×",
                width=22,
                height=22,
                fg_color="transparent",
                hover_color=COLORS["danger"],
                text_color=COLORS["text_secondary"],
                font=font_body(bold=True),
                command=lambda t=tid: self.close_tab(t),
            ).pack(side="left", padx=(0, 3))

    def _tab_context_menu(self, event: tk.Event, tid: str) -> None:
        tab = self._tabs.get(tid)
        if not tab:
            return
        menu = tk.Menu(
            self,
            tearoff=0,
            bg=COLORS["panel"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent"],
            font=font_body(),
        )
        menu.add_command(
            label="Reading Stats...",
            command=lambda: self.open_reading_stats_dialog(tab.doc.file_hash),
        )
        menu.add_command(label="Close Tab", command=lambda: self.close_tab(tid))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    @property
    def active_doc(self) -> Optional[PDFDocumentWrapper]:
        if self._active_tab_id is None:
            return None
        panel_doc = self.split_view.active_panel.doc
        if panel_doc is not None:
            return panel_doc
        if self._active_tab_id in self._tabs:
            return self._tabs[self._active_tab_id].doc
        return None

    # ------------------------------------------------------------------
    # Save / Auto-save / Undo / Redo
    # ------------------------------------------------------------------
    def _on_ctrl_s(self, event: tk.Event) -> str:
        # Bit 0x0001 = Shift. Caps Lock (0x0002) is deliberately ignored.
        if event.state & 0x0001:
            self.save_as_pdf()
        else:
            self.save_current_pdf()
        return "break"

    def save_current_pdf(self) -> None:
        doc = self.active_doc
        if doc is None:
            return
        if self._save_doc(doc):
            self._rebuild_tab_bar()
            if (
                self.storage.get_setting("auto_sync_enabled", False)
                and self.storage.get_setting("allow_external_services", False)
                and self.cloud_sync.is_connected()
            ):
                self.sync_current_pdf(silent=True)

    def save_as_pdf(self) -> None:
        doc = self.active_doc
        if doc is None:
            return
        out = filedialog.asksaveasfilename(
            title="Save PDF As",
            defaultextension=".pdf",
            initialfile=doc.file_name,
            filetypes=[("PDF Files", "*.pdf")],
        )
        if not out:
            return
        if self._save_doc(doc, output_path=out):
            self._rebuild_tab_bar()

    def _save_doc_silent(self, doc: PDFDocumentWrapper) -> None:
        """Auto-save without status bar message spam."""
        try:
            doc.save(keep_recovery=False)
            doc.invalidate_cache()
            logger.info("Auto-saved: %s", doc.file_name)
        except Exception as exc:
            logger.warning("Auto-save failed for %s: %s", doc.file_name, exc)

    def _save_doc(self, doc: PDFDocumentWrapper, output_path: Optional[str] = None) -> bool:
        try:
            saved_path = doc.save(output_path=output_path)
            doc.invalidate_cache()
            for panel in (self.split_view.left_panel, self.split_view.right_panel):
                if panel.doc is doc:
                    panel.request_render()
            self.set_status_message(f"Saved '{os.path.basename(saved_path)}'.")
            return True
        except PermissionError as exc:
            messagebox.showerror(
                "Permission Error",
                f"Cannot write to file: {exc}\nClose any other viewer locking this PDF or use Save As.",
            )
            return False
        except Exception as exc:
            logger.exception("Save failed")
            messagebox.showerror("Save Error", f"Failed to save PDF: {exc}")
            return False

    def _focus_in_zoom_entry(self) -> bool:
        try:
            ze = getattr(self.toolbar, "zoom_entry", None)
            if ze is None:
                return False
            f = self.focus_get()
            return f is ze or f is getattr(ze, "_entry", None)
        except Exception:
            return False

    def undo_action(self) -> None:
        if self._focus_in_zoom_entry():
            return
        doc = self.active_doc
        if doc is None:
            return
        if doc.undo():
            self.split_view.active_panel.request_render()
            self.thumb_panel.load_document(doc, self.split_view.active_panel.current_page)
            self.right_sidebar.refresh_notes(doc)
            self._rebuild_tab_bar()
            self._refresh_toolbar_state()

    def redo_action(self) -> None:
        if self._focus_in_zoom_entry():
            return
        doc = self.active_doc
        if doc is None:
            return
        if doc.redo():
            self.split_view.active_panel.request_render()
            self.thumb_panel.load_document(doc, self.split_view.active_panel.current_page)
            self.right_sidebar.refresh_notes(doc)
            self._rebuild_tab_bar()
            self._refresh_toolbar_state()

    # ------------------------------------------------------------------
    # Viewer Callbacks, Zoom, Modes, Thumbnails, Split View
    # ------------------------------------------------------------------
    def _on_tool_changed(self, _tool: str) -> None:
        self.split_view.apply_cursor_all()

    def _on_viewer_state_changed(self) -> None:
        job = getattr(self, "_viewer_state_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._viewer_state_job = self.after(120, self._apply_viewer_state_changed)

    def _apply_viewer_state_changed(self) -> None:
        self._viewer_state_job = None
        panel = self.split_view.active_panel
        if self._active_tab_id and self._active_tab_id in self._tabs and panel is self.split_view.left_panel:
            tab = self._tabs[self._active_tab_id]
            tab.current_page = panel.current_page
            tab.zoom = panel.zoom
        if panel.doc:
            self.thumb_panel.set_current_page(panel.current_page)
            self.tracker.update_position(panel.current_page, panel.zoom)
        self._refresh_toolbar_state()
        self._refresh_status_bar()
        if os.environ.get("BATREADER_DEBUG_LAYOUT") == "1":
            self.after(100, lambda: self.debug_dump_layout("after_open_pdf"))

    def _on_annotations_changed(self) -> None:
        self._rebuild_tab_bar()
        self._refresh_toolbar_state()
        self.right_sidebar.refresh_notes(self.active_doc)

    def _on_thumb_select_page(self, page_num: int) -> None:
        self.split_view.active_panel.goto_page(page_num)

    def _on_delete_pages(self, page_indices: List[int]) -> None:
        doc = self.active_doc
        if doc is None or not page_indices:
            return
        if len(page_indices) >= doc.page_count:
            messagebox.showwarning("Cannot Delete", "You cannot delete every page in the PDF.")
            return
        pages_str = ", ".join(str(p + 1) for p in page_indices)
        if not messagebox.askyesno(
            "Confirm Delete Pages",
            f"Delete page(s): {pages_str}?\n(You can immediately Undo with Ctrl+Z.)",
        ):
            return
        try:
            doc.delete_pages(page_indices)
            new_page = min(self.split_view.active_panel.current_page, doc.page_count - 1)
            self.split_view.active_panel.set_document(
                doc, page_num=new_page, zoom=self.split_view.active_panel.zoom, reading_mode=self.reading_mode
            )
            self.thumb_panel.load_document(doc, current_page=new_page)
            self.right_sidebar.refresh_notes(doc)
            self._rebuild_tab_bar()
            self._refresh_toolbar_state()
            self.set_status_message(f"Deleted {len(page_indices)} page(s). Press Ctrl+Z to undo.")
        except PDFStudioError as exc:
            messagebox.showerror("Delete Failed", str(exc))

    def _on_reorder_pages(self, new_order: List[int]) -> None:
        doc = self.active_doc
        if doc is None:
            return
        try:
            doc.reorder_pages(new_order)
            self.split_view.active_panel.request_render()
            self.thumb_panel.load_document(doc, self.split_view.active_panel.current_page)
            self.right_sidebar.refresh_notes(doc)
            self._rebuild_tab_bar()
            self._refresh_toolbar_state()
            self.set_status_message("Pages reordered. Save to persist changes.")
        except PDFStudioError as exc:
            messagebox.showerror("Reorder Failed", str(exc))

    def _on_duplicate_page(self, page_index: int) -> None:
        doc = self.active_doc
        if doc is None:
            return
        doc.duplicate_page(page_index)
        self.thumb_panel.load_document(doc, page_index + 1)
        self.split_view.active_panel.goto_page(page_index + 1)
        self._rebuild_tab_bar()
        self._refresh_toolbar_state()

    def _on_extract_page(self, page_index: int) -> None:
        doc = self.active_doc
        if doc is None:
            return
        out = filedialog.asksaveasfilename(
            title=f"Extract Page {page_index + 1}",
            defaultextension=".pdf",
            initialfile=f"{os.path.splitext(doc.file_name)[0]}_page_{page_index + 1}.pdf",
            filetypes=[("PDF Files", "*.pdf")],
        )
        if not out:
            return
        try:
            extract_single_page(doc.file_path, page_index, out)
            self.set_status_message(f"Extracted page {page_index + 1} to {os.path.basename(out)}.")
        except Exception as exc:
            messagebox.showerror("Extract Failed", str(exc))

    _ZOOM_LEVELS = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0]

    def zoom_in(self) -> None:
        p = self.split_view.active_panel
        if p.doc:
            next_zoom = next(
                (z for z in self._ZOOM_LEVELS if z > p.zoom + 0.01),
                self._ZOOM_LEVELS[-1],
            )
            p.set_zoom(next_zoom, smooth=True)

    def zoom_out(self) -> None:
        p = self.split_view.active_panel
        if p.doc:
            prev_zoom = next(
                (z for z in reversed(self._ZOOM_LEVELS) if z < p.zoom - 0.01),
                self._ZOOM_LEVELS[0],
            )
            p.set_zoom(prev_zoom, smooth=True)

    def zoom_reset(self) -> None:
        p = self.split_view.active_panel
        if p.doc:
            p.set_zoom(1.0, smooth=True)

    def zoom_set_percent(self, pct: float) -> None:
        p = self.split_view.active_panel
        if p.doc:
            p.set_zoom(max(0.5, min(4.0, pct / 100.0)), smooth=False)
            self.toolbar.update_zoom_label(p.zoom)
            p.canvas.focus_set()

    def cycle_reading_mode(self) -> None:
        order = ["dark", "sepia", "light"]
        next_mode = order[(order.index(self.reading_mode) + 1) % len(order)]
        self.reading_mode = next_mode
        if self._active_tab_id and self._active_tab_id in self._tabs:
            self._tabs[self._active_tab_id].reading_mode = next_mode
        self.toolbar.update_mode_label(next_mode)
        self.split_view.set_reading_mode_all(next_mode)
        self.set_status_message(f"Reading mode: {next_mode.capitalize()}")

    def toggle_thumbnails(self) -> None:
        if self._focus_mode:
            return
        self.thumb_panel.set_open(not self.thumb_panel.is_open, animate=True)
        if os.environ.get("BATREADER_DEBUG_LAYOUT") == "1":
            self.debug_dump_layout("toggle_thumbnails_immediate")
            self.after(400, lambda: self.debug_dump_layout("toggle_thumbnails_400ms"))

    def debug_dump_layout(self, tag: str = "") -> None:
        if os.environ.get("BATREADER_DEBUG_LAYOUT") != "1":
            return
        try:
            win_w, win_h = self.winfo_width(), self.winfo_height()
            slaves = [type(w).__name__ for w in self.body_frame.pack_slaves()]
            logger.info("[LAYOUT:%s] win=%dx%d pack_slaves=%s", tag, win_w, win_h, slaves)
            for w in self.body_frame.winfo_children():
                mgr = w.winfo_manager()
                info = {}
                if mgr == "pack":
                    info = w.pack_info()
                elif mgr == "grid":
                    info = w.grid_info()
                prop = w.pack_propagate() if mgr == "pack" else (w.grid_propagate() if mgr == "grid" else None)
                extra = ""
                if w is self.thumb_panel:
                    extra = f" is_open={w._is_open} relayout_job={w._relayout_job}"
                logger.info(
                    "[LAYOUT:%s]   %s mgr=%s info=%s geom=%dx%d+%d+%d reqw=%d prop=%s%s",
                    tag,
                    type(w).__name__,
                    mgr,
                    info,
                    w.winfo_width(),
                    w.winfo_height(),
                    w.winfo_x(),
                    w.winfo_y(),
                    w.winfo_reqwidth(),
                    prop,
                    extra,
                )
        except Exception as exc:
            logger.warning("[LAYOUT:%s] dump failed: %s", tag, exc)

    def toggle_right_sidebar(self) -> None:
        self.right_sidebar.set_open(not self.right_sidebar.is_open, animate=True)

    def _exit_split_view(self) -> None:
        self.toolbar.set_split_active(False)
        primary = self.active_doc
        for doc in list(self._secondary_docs):
            if doc is primary:
                continue
            try:
                doc.close()
            except Exception:
                pass
        self._secondary_docs.clear()
        self.set_status_message("Split View disabled.")

    def _confirm_close_secondary(self) -> bool:
        """Return False to cancel closing the split pane (unsaved annotations on the secondary PDF)."""
        sec = self.split_view.right_panel.doc
        if sec is None or sec is self.active_doc or not sec.is_dirty:
            return True
        resp = messagebox.askyesnocancel(
            "Unsaved Changes",
            f"Save annotations to '{sec.file_name}' before closing the split pane?",
        )
        if resp is None:
            return False
        if resp is True:
            return bool(self._save_doc(sec))
        return True

    def toggle_split_view(self) -> None:
        if self.active_doc is None:
            return
        if self.split_view.is_split:
            self.split_view.close_split_view()
            return
        self.split_view.set_split_mode(True)
        self.toolbar.set_split_active(True)
        self.set_status_message("Split View enabled (page flip animation active).")

    def open_search(self) -> None:
        if self.active_doc:
            if self._focus_mode:
                self.toggle_focus_mode()
                self.set_status_message("Exited focus mode to search")
            self._wire_search_host()
            self.split_view.active_panel.show_search()

    def _wire_search_host(self) -> None:
        app = self

        class _SearchAdapter:
            def set_query(self, q: str) -> None:
                app.split_view.active_panel.set_search_query(q)

            def next(self) -> None:
                app.split_view.active_panel.search_next()

            def prev(self) -> None:
                app.split_view.active_panel.search_prev()

            def hide(self) -> None:
                app.split_view.active_panel.hide_search()

            def focus_canvas(self) -> None:
                try:
                    app.split_view.active_panel.canvas.focus_set()
                except Exception:
                    pass

        self.toolbar._search_host = _SearchAdapter()
        for attr in ("left_panel", "right_panel"):
            p = getattr(self.split_view, attr, None)
            if p is not None:
                p.search_host = self.toolbar

    def _on_ctrl_c(self, _event=None) -> None:
        if self._focus_in_zoom_entry():
            return
        if self.split_view.active_panel.copy_selected_text():
            self.set_status_message("Selected text copied to clipboard.")

    def _on_escape(self, _event=None) -> None:
        if self._focus_mode:
            self.toggle_focus_mode()
            return
        if self.active_doc:
            panel = self.split_view.active_panel
            if panel.search_visible():
                panel.hide_search()
                return
            panel._close_inline_editor(commit=True)

    # ------------------------------------------------------------------
    # Focus Mode (F11)
    # ------------------------------------------------------------------
    def toggle_focus_mode(self) -> None:
        if self.active_doc is None and not self._focus_mode:
            return
        self._focus_mode = not self._focus_mode

        def fade_to(alpha: float, done: Callable[[], None]) -> None:
            try:
                cur = float(self.attributes("-alpha"))
            except Exception:
                done()
                return
            steps = 6
            diff = alpha - cur

            def step(i: int) -> None:
                try:
                    self.attributes("-alpha", cur + diff * (i / steps))
                except Exception:
                    done()
                    return
                if i < steps:
                    self.after(14, lambda: step(i + 1))
                else:
                    done()

            step(1)

        def apply_layout() -> None:
            if self._focus_mode:
                try:
                    self._pre_focus_state = self.state()
                    self._pre_focus_geometry = self.geometry()
                except Exception:
                    self._pre_focus_state = "normal"
                    self._pre_focus_geometry = "1380x860+80+40"
                self.tab_bar.pack_forget()
                self.toolbar.pack_forget()
                self.status_bar.pack_forget()
                self.thumb_panel.grid_remove()
                self.body_frame.grid_columnconfigure(0, minsize=0)
                self.right_sidebar.grid_remove()
                self.body_frame.grid_columnconfigure(2, minsize=0)
                self.update_idletasks()
                if self._custom_frame is not None and self._custom_frame.is_attached:
                    self._custom_frame.set_enabled(False)
                self.attributes("-fullscreen", True)
                self.lift()
                self.focus_force()
                self.set_status_message("Focus Mode (Press Escape to exit)")
            else:
                self.attributes("-fullscreen", False)
                self.update_idletasks()
                self.tab_bar.pack(fill="x", before=self.body_frame)
                self.toolbar.pack(fill="x", before=self.body_frame)
                self.status_bar.pack(fill="x", side="bottom")
                if self.thumb_panel.is_open:
                    self.thumb_panel.grid(row=0, column=0, sticky="nsew")
                    self.body_frame.grid_columnconfigure(0, minsize=self.thumb_panel.scaled_width())
                self.right_sidebar.grid(row=0, column=2, sticky="nsew")
                try:
                    geom = getattr(self, "_pre_focus_geometry", None)
                    if geom:
                        self.geometry(geom)
                    if getattr(self, "_pre_focus_state", "normal") == "zoomed":
                        self.state("zoomed")
                    elif self.winfo_y() < 0:
                        self.geometry(f"+{max(0, self.winfo_x())}+20")
                except Exception:
                    pass
                if self._custom_frame is not None and self._custom_frame.is_attached:
                    self._custom_frame.set_enabled(True)
                    self.after(
                        80,
                        lambda: self._custom_frame.refresh_frame()
                        if self.winfo_exists() and self._custom_frame is not None
                        else None,
                    )
                else:
                    apply_dark_titlebar(self)
                    self.after(
                        80,
                        lambda: apply_dark_titlebar(self) if self.winfo_exists() else None,
                    )
            fade_to(1.0, lambda: None)

        fade_to(0.25, apply_layout)

    # ------------------------------------------------------------------
    # Image Insert, Screenshot, TTS, Translate, AI, Cloud Sync
    # ------------------------------------------------------------------
    def insert_image_dialog(self) -> None:
        if self.active_doc is None:
            return
        path = filedialog.askopenfilename(
            title="Insert Image into PDF",
            filetypes=[("Image Files", "*.png;*.jpg;*.jpeg;*.webp"), ("All Files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
            self.split_view.active_panel.insert_image_bytes(raw)
            self.toolbar.set_active_tool("arrow")
            self.split_view.apply_cursor_all()
            self.set_status_message("Image inserted. Drag to move, drag corners to resize, Delete to remove.")
        except Exception as exc:
            messagebox.showerror("Insert Image Failed", f"Could not load image: {exc}")

    def take_screenshot_to_pdf(self) -> None:
        if self.active_doc is None:
            return
        capture_screenshot_with_countdown(
            self,
            on_captured=self._insert_screenshot_bytes,
            on_error=lambda err: messagebox.showerror("Screenshot Error", err),
            seconds=3,
        )

    def _insert_screenshot_bytes(self, img_bytes: bytes) -> None:
        self.split_view.active_panel.insert_image_bytes(img_bytes)
        self.toolbar.set_active_tool("arrow")
        self.split_view.apply_cursor_all()
        self.set_status_message("Screenshot inserted onto current page.")

    def _get_active_page_text(self) -> str:
        panel = self.split_view.active_panel
        if panel.doc is None:
            return ""
        return panel.doc.get_page_text(panel.current_page)

    def tts_play_page(self) -> None:
        text = self._get_active_page_text()
        panel = self.split_view.active_panel
        self.tts.speak_text(
            text,
            on_sentence=lambda s, i, tot: self.after(
                0, lambda: self._on_tts_sentence(panel, s, i, tot)
            ),
            on_finished=lambda: self.after(0, lambda: self._on_tts_finished(panel)),
            on_error=lambda err: self.after(0, lambda: messagebox.showwarning("TTS", err)),
        )

    def _on_tts_sentence(self, panel, sentence: str, idx: int, total: int) -> None:
        panel.highlight_tts_sentence(sentence)
        self.set_status_message(f"Reading aloud: sentence {idx + 1}/{total}")

    def _on_tts_finished(self, panel) -> None:
        panel.highlight_tts_sentence("")
        self.set_status_message("Finished reading page.")

    def tts_pause_resume(self) -> None:
        paused = self.tts.pause_or_resume()
        self.set_status_message("TTS Paused" if paused else "TTS Resumed")

    def tts_stop(self) -> None:
        self.tts.stop()
        if self.active_doc:
            self.split_view.active_panel.highlight_tts_sentence("")
        self.set_status_message("TTS Stopped")

    def _confirm_external_service(self, what: str, service: str) -> bool:
        settings = self.storage.get_settings()
        if settings.get("allow_external_services", False):
            return True
        ok = messagebox.askyesno(
            "External Service Confirmation",
            f"Send {what} to {service}?\n\n"
            "You can allow external services permanently in Settings.",
        )
        return bool(ok)

    def translate_current_page(self) -> None:
        panel = self.split_view.active_panel
        if panel.doc is None:
            return
        if not self._confirm_external_service("the current page text", "Google Translation / Gemini"):
            return
        text = panel.doc.get_page_text(panel.current_page)
        panel.show_translation_loading()
        self.set_status_message("Translating page to Bengali...")

        translate_to_bengali_async(
            text,
            on_success=lambda res: self.after(0, lambda: self._show_translation_done(panel, res)),
            on_error=lambda err: self.after(0, lambda: self._show_translation_err(panel, err)),
        )

    def _show_translation_done(self, panel, res: str) -> None:
        panel.show_translation_result(res)
        self.set_status_message("Bengali translation ready.")

    def _show_translation_err(self, panel, err: str) -> None:
        panel.show_translation_result(f"Error: {err}")
        self.set_status_message("Translation failed.")

    def _on_ai_summarize(self, text: str, is_selection: bool) -> None:
        self.right_sidebar.request_summary(text, is_selection)

    def sync_current_pdf(self, silent: bool = False) -> None:
        doc = self.active_doc
        if doc is None:
            if not silent:
                messagebox.showinfo("Cloud Sync", "Open a PDF document before syncing.")
            return
        if not self.storage.get_settings().get("allow_external_services", False):
            if silent:
                return
            if not self._confirm_external_service("This PDF file", "your Google Drive"):
                return
        if doc.is_dirty:
            self._save_doc(doc)

        target_tab_id = self._active_tab_id
        target_hash = doc.file_hash

        def on_status(st: str) -> None:
            if not self._closing and self.winfo_exists():
                self.after(0, lambda: self._set_sync_status(st))

        def on_complete(msg: str, downloaded: bool) -> None:
            def ui_update() -> None:
                if self._closing or not self.winfo_exists():
                    return
                self.set_status_message(msg)
                if downloaded and target_tab_id and target_tab_id in self._tabs:
                    tab = self._tabs[target_tab_id]
                    if tab.doc.file_hash == target_hash:
                        try:
                            fresh = PDFDocumentWrapper(tab.doc.file_path)
                            tab.doc.close()
                            tab.doc = fresh
                            if self._active_tab_id == target_tab_id:
                                self._activate_tab(target_tab_id)
                        except Exception as exc:
                            logger.warning("Reload after Drive download failed: %s", exc)
                if not silent:
                    messagebox.showinfo("Google Drive Sync", msg)

            if not self._closing and self.winfo_exists():
                self.after(0, ui_update)

        def on_error(err: str) -> None:
            self.after(
                0,
                lambda: messagebox.showwarning("Google Drive Sync", err) if not silent else self.set_status_message(err),
            )

        self.cloud_sync.sync_file_async(doc.file_path, on_status, on_complete, on_error)

    # ------------------------------------------------------------------
    # Pomodoro & 1-Second Heartbeat (Tracker + Auto-Save)
    # ------------------------------------------------------------------
    def toggle_pomodoro_popup(self) -> None:
        if self._pomodoro_popup is not None and self._pomodoro_popup.winfo_exists():
            self._pomodoro_popup.place_forget()
            self._pomodoro_popup.destroy()
            self._pomodoro_popup = None
            return

        self._pomodoro_popup = PomodoroPopup(
            self,
            self.pomodoro,
            on_close=self.toggle_pomodoro_popup,
        )
        self._pomodoro_popup.place(relx=1.0, rely=1.0, x=-12, y=-36, anchor="se")
        self._pomodoro_popup.lift()

    def _pomodoro_loop(self) -> None:
        try:
            finished = self.pomodoro.tick()
            if finished:
                p = self.pomodoro
                if finished == "work":
                    msg = "🍅 Focus session complete - break started."
                elif p.plan_done:
                    msg = f"🍅 All {p.target_cycles} cycle(s) complete. Well done!"
                else:
                    msg = f"🍅 Break over - cycle {p.current_cycle}/{p.target_cycles} focus started."
                self.set_status_message(msg)
        except Exception as exc:
            logger.warning("Pomodoro tick error: %s", exc)
        finally:
            if not self._closing:
                self.after(250, self._pomodoro_loop)

    def _tick_1s(self) -> None:
        try:
            self.tracker.tick()

            # Auto-save check
            settings = self._settings_cache
            if settings.get("auto_save_enabled", True):
                interval_sec = max(60, int(settings.get("auto_save_interval_min", 5)) * 60)
                self._autosave_counter_sec += 1
                if self._autosave_counter_sec >= interval_sec:
                    self._autosave_counter_sec = 0
                    for tab in self._tabs.values():
                        if tab.doc.is_dirty:
                            self._save_doc_silent(tab.doc)
                    self._rebuild_tab_bar()

            self._refresh_status_bar()
        except Exception as exc:
            logger.warning("Heartbeat tick error: %s", exc)
        finally:
            self.after(1000, self._tick_1s)

    def _set_sync_status(self, status: str) -> None:
        self._sync_status_text = status
        self._refresh_status_bar()

    def set_status_message(self, msg: str) -> None:
        self.status_msg_lbl.configure(text=msg)

    def _refresh_toolbar_state(self) -> None:
        panel = self.split_view.active_panel
        doc = panel.doc
        if doc is not None:
            self.toolbar.update_zoom_label(panel.zoom)
            self.toolbar.set_document_state(
                has_doc=True,
                can_undo=doc.can_undo(),
                can_redo=doc.can_redo(),
                page_num=panel.current_page,
                page_count=doc.page_count,
            )
        else:
            self.toolbar.update_zoom_label(1.0)
            self.toolbar.set_document_state(has_doc=False)

    def _refresh_status_bar(self) -> None:
        panel = self.split_view.active_panel
        doc = panel.doc
        if doc is not None:
            self.page_lbl.configure(text=f"Page {panel.current_page + 1} of {doc.page_count}")
            self.zoom_lbl.configure(text=f"Zoom: {int(round(panel.zoom * 100))}%")
            if getattr(self, "_cached_stats_hash", None) != doc.file_hash:
                stats = self.storage.get_reading_stats(doc.file_hash)
                self._cached_stats_hash = doc.file_hash
                self._cached_base_seconds = stats["total_seconds"] if stats else 0
            total_sec = getattr(self, "_cached_base_seconds", 0) + self.tracker.session_seconds
            self.read_time_lbl.configure(text=f"⏱ {format_duration(total_sec)}")
        else:
            self.page_lbl.configure(text="No PDF open")
            self.zoom_lbl.configure(text="Zoom: 100%")
            self.read_time_lbl.configure(text="⏱ 00m 00s")

        self.sync_lbl.configure(text=f"☁ {self._sync_status_text}")
        pc = self.pomodoro
        icon = "▶" if pc.running else "🍅"
        cyc = f" · {pc.current_cycle}/{pc.target_cycles}" if pc.target_cycles > 1 else ""
        self.pomodoro_chip_btn.configure(text=f"{icon} {pc.formatted_time}{cyc}")

    # ------------------------------------------------------------------
    # Modal Dialog Launchers
    # ------------------------------------------------------------------
    def open_merge_dialog(self) -> None:
        MergePDFDialog(self, on_open_result=self.open_pdf_file)

    def open_split_dialog(self) -> None:
        doc = self.active_doc
        if doc:
            SplitPDFDialog(self, doc)

    def open_export_image_dialog(self, page_index: Optional[int] = None) -> None:
        doc = self.active_doc
        if doc is None:
            return
        idx = self.split_view.active_panel.current_page if page_index is None else page_index
        ExportImageDialog(self, doc, idx)

    def open_reading_stats_dialog(self, file_hash: Optional[str] = None) -> None:
        fh = file_hash or (self.active_doc.file_hash if self.active_doc else None)
        if not fh:
            return
        stats = self.tracker.get_stats(fh)
        if not stats:
            messagebox.showinfo("Reading Stats", "No reading stats recorded yet for this PDF.")
            return
        ReadingStatsDialog(self, stats)

    def open_signature_dialog(self) -> None:
        doc = self.active_doc
        if doc is None:
            messagebox.showinfo("Digital Signatures", "Open a PDF document first.")
            return
        SignatureVerifyDialog(self, doc.file_path)

    def open_stego_dialog(self) -> None:
        doc = self.active_doc
        if doc is None:
            messagebox.showinfo("Steganography Scan", "Open a PDF document first.")
            return
        StegoScanDialog(self, doc.file_path)

    def open_metadata_dialog(self) -> None:
        doc = self.active_doc
        if doc is None:
            messagebox.showinfo("Metadata Stripper", "Open a PDF document first.")
            return
        MetadataStripDialog(self, doc.file_path)

    def open_settings_dialog(self) -> None:
        SettingsDialog(
            self,
            storage=self.storage,
            ai_service=self.ai_service,
            cloud_sync=self.cloud_sync,
            on_applied=self._on_settings_applied,
        )

    def get_settings(self) -> dict:
        return dict(self._settings_cache)

    def _on_settings_applied(self) -> None:
        self._settings_cache = self.storage.get_settings()
        settings = self._settings_cache
        self.reading_mode = str(settings.get("reading_mode", "dark"))
        self.toolbar.update_mode_label(self.reading_mode)
        self.split_view.set_reading_mode_all(self.reading_mode)
        self.pomodoro.reload_intervals()
        self._sync_status_text = (
            "Connected" if self.cloud_sync.is_connected() else "Not Connected"
        )
        self._refresh_status_bar()

    def _on_app_close(self) -> None:
        dirty_tabs = [t for t in self._tabs.values() if t.doc.is_dirty]
        dirty_sec = [d for d in self._secondary_docs if d.is_dirty]
        if dirty_tabs or dirty_sec:
            total_dirty = len(dirty_tabs) + len(dirty_sec)
            ans = messagebox.askyesnocancel(
                "Save Before Exit",
                f"You have {total_dirty} unsaved PDF(s). Save changes before exiting?",
            )
            if ans is None:
                return
            if ans is True:
                for tab in dirty_tabs:
                    if not self._save_doc(tab.doc):
                        return
                for sdoc in dirty_sec:
                    if not self._save_doc(sdoc):
                        return
            else:
                if not messagebox.askyesno(
                    "Confirm Discard",
                    "Discard all unsaved annotations and exit?",
                ):
                    return

        self._closing = True
        self.tts.stop()
        self.tracker.flush()
        for tab in self._tabs.values():
            tab.doc.close()
        for doc in self._secondary_docs:
            doc.close()
        self._secondary_docs.clear()
        self.storage.close()
        if self._custom_frame is not None:
            try:
                self._custom_frame.detach()
            except Exception:
                pass
        self.destroy()


# ======================================================================
# Modals & Feature Dialogs
# ======================================================================
class _BaseModal(ctk.CTkToplevel):
    def __init__(self, parent: tk.Widget, title: str, width: int = 560, height: int = 480) -> None:
        super().__init__(parent)
        self.title(title)
        self.geometry(f"{width}x{height}")
        self.configure(fg_color=COLORS["bg"])
        self.transient(parent)
        self.grab_set()
        self.focus_set()


class MergePDFDialog(_BaseModal):
    """Feature 15: Merge PDFs with drag-to-reorder, first-page thumbnails, and progress bar."""

    def __init__(self, parent: tk.Widget, on_open_result: Callable[[str], None]) -> None:
        super().__init__(parent, "Merge PDFs", 640, 520)
        self.on_open_result = on_open_result
        self._items: List[Dict[str, Any]] = []
        self._photos: List[ImageTk.PhotoImage] = []
        self._drag_idx: Optional[int] = None

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 8))
        ctk.CTkLabel(top, text="Merge PDF Files", font=font_heading()).pack(side="left")
        ctk.CTkButton(
            top, text="+ Add PDFs", width=100, fg_color=COLORS["accent"], command=self._add_files
        ).pack(side="right")

        ctk.CTkLabel(
            self,
            text="Drag rows vertically (or use ▲/▼) to reorder files before merging.",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=16)

        self.list_frame = ctk.CTkScrollableFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        self.list_frame.pack(fill="both", expand=True, padx=16, pady=10)

        self.prog_lbl = ctk.CTkLabel(self, text="", font=font_body(), text_color=COLORS["text_secondary"])
        self.prog_lbl.pack(anchor="w", padx=16)
        self.prog_bar = ctk.CTkProgressBar(self, progress_color=COLORS["highlight"])
        self.prog_bar.set(0)
        self.prog_bar.pack(fill="x", padx=16, pady=(2, 10))

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=16, pady=(0, 14))
        self.merge_btn = ctk.CTkButton(
            foot,
            text="Merge & Save PDF",
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_label(bold=True),
            command=self._run_merge,
        )
        self.merge_btn.pack(side="right")

    def _add_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Select PDFs to Merge",
            filetypes=[("PDF Files", "*.pdf")],
        )
        for p in paths:
            try:
                count, thumb = get_pdf_preview_info(p, thumb_width=46)
                self._items.append({"path": p, "pages": count, "thumb": thumb})
            except Exception as exc:
                messagebox.showwarning("Skipped File", f"{os.path.basename(p)}: {exc}")
        self._render_list()

    def _render_list(self) -> None:
        for child in self.list_frame.winfo_children():
            child.destroy()
        self._photos.clear()

        for idx, item in enumerate(self._items):
            row = ctk.CTkFrame(
                self.list_frame, fg_color=COLORS["surface"], corner_radius=8, height=68
            )
            row.pack(fill="x", padx=6, pady=4)
            row.pack_propagate(False)

            photo = ImageTk.PhotoImage(item["thumb"])
            self._photos.append(photo)
            t_lbl = tk.Label(row, image=photo, bg=COLORS["bg"])
            t_lbl.pack(side="left", padx=8, pady=6)

            info = ctk.CTkLabel(
                row,
                text=f"{idx + 1}. {os.path.basename(item['path'])} ({item['pages']} pages)",
                font=font_body(bold=True),
                anchor="w",
            )
            info.pack(side="left", fill="x", expand=True, padx=6)

            for w in (row, t_lbl, info):
                w.bind("<Button-1>", lambda _e, i=idx: self._start_drag(i))
                w.bind("<ButtonRelease-1>", lambda e, i=idx: self._end_drag(e))

            ctk.CTkButton(
                row, text="✕", width=28, height=24, fg_color="transparent",
                hover_color=COLORS["danger"], command=lambda i=idx: self._remove(i),
            ).pack(side="right", padx=4)
            ctk.CTkButton(
                row, text="▼", width=28, height=24, fg_color=COLORS["panel"],
                command=lambda i=idx: self._move(i, 1),
            ).pack(side="right", padx=2)
            ctk.CTkButton(
                row, text="▲", width=28, height=24, fg_color=COLORS["panel"],
                command=lambda i=idx: self._move(i, -1),
            ).pack(side="right", padx=2)

    def _start_drag(self, idx: int) -> None:
        self._drag_idx = idx

    def _end_drag(self, event: tk.Event) -> None:
        if self._drag_idx is None:
            return
        src = self._drag_idx
        self._drag_idx = None
        children = self.list_frame.winfo_children()
        y_root = event.y_root
        dst = src
        for i, w in enumerate(children):
            if y_root < w.winfo_rooty() + w.winfo_height() / 2:
                dst = i
                break
            dst = i
        if dst != src and 0 <= src < len(self._items) and 0 <= dst < len(self._items):
            item = self._items.pop(src)
            self._items.insert(dst, item)
            self._render_list()

    def _move(self, idx: int, delta: int) -> None:
        new_idx = idx + delta
        if 0 <= new_idx < len(self._items):
            self._items[idx], self._items[new_idx] = self._items[new_idx], self._items[idx]
            self._render_list()

    def _remove(self, idx: int) -> None:
        self._items.pop(idx)
        self._render_list()

    def _run_merge(self) -> None:
        if len(self._items) < 2:
            messagebox.showwarning("Merge PDFs", "Add at least 2 PDF files to merge.")
            return
        out = filedialog.asksaveasfilename(
            title="Save Merged PDF",
            defaultextension=".pdf",
            initialfile="merged.pdf",
            filetypes=[("PDF Files", "*.pdf")],
        )
        if not out:
            return
        self.merge_btn.configure(state="disabled")
        paths = [it["path"] for it in self._items]

        def worker() -> None:
            try:
                res = merge_pdfs(
                    paths,
                    out,
                    progress_cb=lambda p, m: self.after(0, lambda: self._update_prog(p, m)),
                )
                self.after(0, lambda: self._done(res))
            except Exception as exc:
                msg = str(exc)
                self.after(0, lambda m=msg: self._fail(m))

        threading.Thread(target=worker, daemon=True).start()

    def _update_prog(self, pct: float, msg: str) -> None:
        self.prog_bar.set(pct)
        self.prog_lbl.configure(text=msg)

    def _done(self, out_path: str) -> None:
        self.merge_btn.configure(state="normal")
        if messagebox.askyesno("Merge Complete", f"Saved to:\n{out_path}\n\nOpen merged PDF now?"):
            self.destroy()
            self.on_open_result(out_path)
        else:
            self.destroy()

    def _fail(self, err: str) -> None:
        self.merge_btn.configure(state="normal")
        messagebox.showerror("Merge Failed", err)


class SplitPDFDialog(_BaseModal):
    """Feature 16: Split PDF into one or multiple page ranges with preview."""

    def __init__(self, parent: tk.Widget, doc: PDFDocumentWrapper) -> None:
        super().__init__(parent, f"Split PDF — {doc.file_name}", 560, 440)
        self.doc = doc
        self._preview_photo: Optional[ImageTk.PhotoImage] = None

        ctk.CTkLabel(
            self,
            text=f"Document has {doc.page_count} page(s). Enter ranges (e.g. 1-3, 4-7, 8-10):",
            font=font_label(),
        ).pack(anchor="w", padx=16, pady=(16, 6))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=6)
        self.range_entry = ctk.CTkEntry(
            row,
            placeholder_text=f"1-{doc.page_count}",
            font=font_label(),
        )
        self.range_entry.insert(0, f"1-{doc.page_count}")
        self.range_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(
            row, text="Preview Range", width=110, fg_color=COLORS["accent"], command=self._preview
        ).pack(side="right")

        self.preview_box = ctk.CTkFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        self.preview_box.pack(fill="both", expand=True, padx=16, pady=10)
        self.preview_img_lbl = tk.Label(self.preview_box, bg=COLORS["panel"])
        self.preview_img_lbl.pack(side="left", padx=14, pady=10)
        self.preview_txt = ctk.CTkLabel(
            self.preview_box, text="", font=font_body(), justify="left"
        )
        self.preview_txt.pack(side="left", padx=8)

        self.prog_bar = ctk.CTkProgressBar(self, progress_color=COLORS["highlight"])
        self.prog_bar.set(0)
        self.prog_bar.pack(fill="x", padx=16, pady=(2, 8))

        ctk.CTkButton(
            self,
            text="Split & Choose Output Folder",
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_label(bold=True),
            command=self._run_split,
        ).pack(pady=(0, 14))

        self._preview()

    def _parse_ranges(self) -> List[Tuple[int, int]]:
        raw = self.range_entry.get().strip()
        ranges: List[Tuple[int, int]] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-", 1)
                ranges.append((int(a.strip()), int(b.strip())))
            else:
                p = int(part)
                ranges.append((p, p))
        return ranges

    def _preview(self) -> None:
        try:
            ranges = self._parse_ranges()
            if not ranges:
                raise ValueError("Enter at least one range.")
            lines = []
            for s, e in ranges:
                if s < 1 or e > self.doc.page_count or s > e:
                    raise ValueError(f"Range {s}-{e} invalid (1..{self.doc.page_count}).")
                lines.append(f"• Pages {s} to {e} ({e - s + 1} page(s))")
            first_start = ranges[0][0] - 1
            thumb = self.doc.render_thumbnail(first_start, max_width=110)
            self._preview_photo = ImageTk.PhotoImage(thumb)
            self.preview_img_lbl.configure(image=self._preview_photo)
            self.preview_txt.configure(
                text=f"Output files ({len(ranges)}):\n" + "\n".join(lines),
                text_color=COLORS["text_primary"],
            )
        except Exception as exc:
            self.preview_txt.configure(text=f"Invalid range: {exc}", text_color=COLORS["danger"])

    def _run_split(self) -> None:
        try:
            ranges = self._parse_ranges()
        except Exception as exc:
            messagebox.showerror("Invalid Range", str(exc))
            return
        out_dir = filedialog.askdirectory(title="Select Output Folder for Split PDFs")
        if not out_dir:
            return

        def worker() -> None:
            try:
                files = split_pdf(
                    self.doc.file_path,
                    ranges,
                    out_dir,
                    progress_cb=lambda p, _m: self.after(0, lambda: self.prog_bar.set(p)),
                )
                self.after(
                    0,
                    lambda: (
                        messagebox.showinfo("Split Complete", f"Created {len(files)} file(s) in:\n{out_dir}"),
                        self.destroy(),
                    ),
                )
            except Exception as exc:
                msg = str(exc)
                self.after(0, lambda m=msg: messagebox.showerror("Split Failed", m))

        threading.Thread(target=worker, daemon=True).start()


class ExportImageDialog(_BaseModal):
    """Feature 23: Export PDF page as PNG or JPG at 72/150/300 DPI."""

    def __init__(self, parent: tk.Widget, doc: PDFDocumentWrapper, page_num: int) -> None:
        super().__init__(parent, f"Export Page {page_num + 1} as Image", 420, 290)
        self.doc = doc
        self.page_num = page_num

        ctk.CTkLabel(
            self, text=f"Export Page {page_num + 1}", font=font_heading()
        ).pack(pady=(16, 10))

        form = ctk.CTkFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        form.pack(fill="x", padx=20, pady=6)

        r1 = ctk.CTkFrame(form, fg_color="transparent")
        r1.pack(fill="x", padx=14, pady=10)
        ctk.CTkLabel(r1, text="Format:", font=font_label()).pack(side="left")
        self.fmt_var = ctk.StringVar(value="PNG")
        ctk.CTkOptionMenu(r1, values=["PNG", "JPG"], variable=self.fmt_var, width=120).pack(
            side="right"
        )

        r2 = ctk.CTkFrame(form, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=(0, 10))
        ctk.CTkLabel(r2, text="Resolution (DPI):", font=font_label()).pack(side="left")
        self.dpi_var = ctk.StringVar(value="150")
        ctk.CTkOptionMenu(r2, values=["72", "150", "300"], variable=self.dpi_var, width=120).pack(
            side="right"
        )

        self.prog = ctk.CTkProgressBar(self, progress_color=COLORS["highlight"])
        self.prog.set(0)
        self.prog.pack(fill="x", padx=20, pady=10)

        ctk.CTkButton(
            self,
            text="Choose Location & Export",
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_label(bold=True),
            command=self._export,
        ).pack(pady=8)

    def _export(self) -> None:
        fmt = self.fmt_var.get()
        ext = ".jpg" if fmt == "JPG" else ".png"
        dpi = int(self.dpi_var.get())
        out = filedialog.asksaveasfilename(
            title="Save Exported Page",
            defaultextension=ext,
            initialfile=f"{os.path.splitext(self.doc.file_name)[0]}_p{self.page_num + 1}{ext}",
            filetypes=[(f"{fmt} Image", f"*{ext}")],
        )
        if not out:
            return

        def worker() -> None:
            try:
                path = export_page_as_image(
                    self.doc,
                    self.page_num,
                    out,
                    dpi=dpi,
                    fmt=fmt,
                    progress_cb=lambda p, _m: self.after(0, lambda: self.prog.set(p)),
                )
                self.after(
                    0,
                    lambda: (messagebox.showinfo("Export Complete", f"Saved image to:\n{path}"), self.destroy()),
                )
            except Exception as exc:
                msg = str(exc)
                self.after(0, lambda m=msg: messagebox.showerror("Export Failed", m))

        threading.Thread(target=worker, daemon=True).start()


class ReadingStatsDialog(_BaseModal):
    """Feature 26: Display reading tracker stats for a PDF."""

    def __init__(self, parent: tk.Widget, stats: Dict[str, Any]) -> None:
        super().__init__(parent, "Reading Tracker Stats", 460, 340)
        ctk.CTkLabel(self, text=stats["file_name"], font=font_heading()).pack(
            pady=(18, 10), padx=16
        )

        box = ctk.CTkFrame(self, fg_color=COLORS["panel"], corner_radius=10)
        box.pack(fill="both", expand=True, padx=20, pady=(0, 14))

        pages_list = [str(p + 1) for p in stats.get("pages_visited", [])]
        pages_preview = ", ".join(pages_list[:20]) + (" ..." if len(pages_list) > 20 else "")
        rows = [
            ("Total Time Spent", format_duration(stats.get("total_seconds", 0))),
            ("Date First Opened", str(stats.get("first_opened", "")).replace("T", " ")),
            ("Date Last Opened", str(stats.get("last_opened", "")).replace("T", " ")),
            ("Pages Visited", f"{len(pages_list)} page(s): {pages_preview or 'None'}"),
        ]
        for label, val in rows:
            r = ctk.CTkFrame(box, fg_color="transparent")
            r.pack(fill="x", padx=16, pady=8)
            ctk.CTkLabel(
                r, text=label + ":", font=font_body(bold=True), text_color=COLORS["text_secondary"], width=140, anchor="w"
            ).pack(side="left")
            ctk.CTkLabel(
                r, text=val, font=font_body(), text_color=COLORS["text_primary"], wraplength=240, justify="left"
            ).pack(side="left", fill="x")

        ctk.CTkButton(self, text="Close", width=100, command=self.destroy).pack(pady=(0, 14))


class SignatureVerifyDialog(_BaseModal):
    """Feature 31: Digital Signature Verification modal."""

    def __init__(self, parent: tk.Widget, file_path: str) -> None:
        super().__init__(parent, "Digital Signature Verification", 600, 440)
        ctk.CTkLabel(self, text="Digital Signature Verification", font=font_heading()).pack(
            anchor="w", padx=18, pady=(14, 2)
        )
        ctk.CTkLabel(
            self,
            text="Checks document integrity only. Signer identity is not verified.",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=18, pady=(0, 6))
        self.scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        self.scroll.pack(fill="both", expand=True, padx=18, pady=8)
        self.loading = ctk.CTkLabel(self.scroll, text="Verifying signatures...", font=font_label())
        self.loading.pack(pady=30)
        ctk.CTkButton(self, text="Close", width=100, command=self.destroy).pack(pady=(4, 12))

        threading.Thread(target=self._run, args=(file_path,), daemon=True).start()

    def _run(self, file_path: str) -> None:
        try:
            sigs = verify_pdf_signatures(file_path)
            self.after(0, lambda: self._render(sigs))
        except Exception as exc:
            msg = str(exc)
            self.after(0, lambda m=msg: self.loading.configure(text=f"Verification failed: {m}"))

    def _render(self, sigs) -> None:
        self.loading.destroy()
        if not sigs:
            ctk.CTkLabel(
                self.scroll,
                text="No digital signatures found in this PDF.",
                font=font_label(),
                text_color=COLORS["text_secondary"],
            ).pack(pady=40)
            return

        for s in sigs:
            if s.status_label == "INTEGRITY_OK":
                badge_col = COLORS["success"]
            elif s.status_label == "WEAK_ALGORITHM":
                badge_col = "#f59e0b"
            elif s.status_label == "MODIFIED_AFTER_SIGNING":
                badge_col = "#f59e0b"
            else:
                badge_col = COLORS["danger"]
            card = ctk.CTkFrame(
                self.scroll, fg_color=COLORS["surface"], border_width=1, border_color=badge_col, corner_radius=8
            )
            card.pack(fill="x", padx=8, pady=6)
            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=10, pady=(8, 4))
            ctk.CTkLabel(
                top, text=f"{s.field_name} — {s.signer_name}", font=font_label(bold=True)
            ).pack(side="left")
            ctk.CTkLabel(
                top,
                text=f" {s.status_label} ",
                fg_color=badge_col,
                text_color="#ffffff",
                corner_radius=4,
                font=font_body(bold=True),
            ).pack(side="right")

            body = (
                f"Issuer: {s.issuer_name}\n"
                f"Signed Date: {s.sign_date}\n"
                f"Certificate Validity: {s.cert_valid_from} to {s.cert_valid_to} "
                f"({'Valid' if s.cert_currently_valid else 'Expired/Invalid'})\n"
                f"Modified After Signing: {'Yes (bytes appended after signature)' if s.modified_after_signing else 'No'}\n"
                f"Details: {s.details}"
            )
            ctk.CTkLabel(
                card, text=body, font=font_body(), justify="left", anchor="w", wraplength=510
            ).pack(fill="x", padx=10, pady=(0, 8))


class StegoScanDialog(_BaseModal):
    """Feature 32: Background Steganography Scanner modal."""

    def __init__(self, parent: tk.Widget, file_path: str) -> None:
        super().__init__(parent, "Steganography Security Scan", 620, 480)
        ctk.CTkLabel(self, text="Steganography Detector", font=font_heading()).pack(
            anchor="w", padx=18, pady=(14, 2)
        )
        ctk.CTkLabel(
            self,
            text="LSB check only detects payloads written by the 'stegano' library format; statistical check is heuristic. A Clean result is NOT proof of absence.",
            font=font_body(),
            text_color=COLORS["text_secondary"],
            wraplength=580,
            justify="left",
        ).pack(anchor="w", padx=18, pady=(0, 4))
        self.status_lbl = ctk.CTkLabel(
            self, text="Scanning PDF streams and embedded images...", font=font_label()
        )
        self.status_lbl.pack(anchor="w", padx=18)

        self.prog = ctk.CTkProgressBar(self, progress_color=COLORS["highlight"])
        self.prog.set(0)
        self.prog.pack(fill="x", padx=18, pady=8)

        self.scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        self.scroll.pack(fill="both", expand=True, padx=18, pady=6)

        ctk.CTkButton(self, text="Close", width=100, command=self.destroy).pack(pady=(6, 12))

        def worker() -> None:
            try:
                report = scan_pdf_steganography(
                    file_path,
                    progress_cb=lambda p, m: self.after(0, lambda: self._progress(p, m)),
                )
                self.after(0, lambda: self._render_report(report))
            except Exception as exc:
                msg = str(exc)
                self.after(0, lambda m=msg: self.status_lbl.configure(text=f"Scan error: {m}"))

        threading.Thread(target=worker, daemon=True).start()

    def _progress(self, pct: float, msg: str) -> None:
        if self.winfo_exists():
            self.prog.set(pct)
            self.status_lbl.configure(text=msg)

    def _render_report(self, report) -> None:
        if not self.winfo_exists():
            return
        col_map = {
            "Clean": COLORS["success"],
            "Suspicious": COLORS["warning"],
            "Detected": COLORS["danger"],
        }
        col = col_map.get(report.overall_status, COLORS["text_primary"])
        self.status_lbl.configure(
            text=f"Result: {report.overall_status.upper()} ({report.images_scanned} image(s) scanned)",
            text_color=col,
            font=font_label(bold=True),
        )
        for f in report.findings:
            fcol = col_map.get(f.severity, COLORS["border"])
            card = ctk.CTkFrame(
                self.scroll, fg_color=COLORS["surface"], border_width=1, border_color=fcol, corner_radius=8
            )
            card.pack(fill="x", padx=8, pady=5)
            ctk.CTkLabel(
                card,
                text=f"[{f.severity}] {f.category} — {f.location}",
                font=font_body(bold=True),
                text_color=fcol,
            ).pack(anchor="w", padx=10, pady=(6, 2))
            ctk.CTkLabel(
                card,
                text=f.description,
                font=font_body(),
                wraplength=520,
                justify="left",
            ).pack(anchor="w", padx=10, pady=(0, 6))


class MetadataStripDialog(_BaseModal):
    """Feature 33: Inspect and selectively or completely strip PDF metadata."""

    def __init__(self, parent: tk.Widget, file_path: str) -> None:
        super().__init__(parent, "Metadata Stripper", 560, 500)
        self.file_path = file_path
        try:
            meta = read_pdf_metadata(file_path)
        except Exception as exc:
            messagebox.showerror("Metadata Error", f"Could not read metadata: {exc}", parent=parent)
            self.destroy()
            return

        ctk.CTkLabel(self, text="PDF Metadata Inspector", font=font_heading()).pack(
            anchor="w", padx=18, pady=(14, 4)
        )
        ctk.CTkLabel(
            self,
            text="Select individual metadata fields to strip, or remove all at once:",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=18, pady=(0, 2))
        ctk.CTkLabel(
            self,
            text="Strip All also removes embedded files, including PDF Studio annotation data, JavaScript and thumbnails.",
            font=font_body(),
            text_color="#f59e0b",
            wraplength=520,
            justify="left",
        ).pack(anchor="w", padx=18, pady=(0, 6))

        scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        scroll.pack(fill="both", expand=True, padx=18, pady=6)

        self._vars: Dict[str, ctk.BooleanVar] = {}
        fields = list(METADATA_FIELDS) + [
            ("xmp", "Embedded XMP XML"),
            ("custom", "Custom Info keys"),
            ("embedded_files", "Embedded files (incl. PDF Studio annotations)"),
        ]
        for key, label in fields:
            val = meta.get(key, "")
            var = ctk.BooleanVar(value=bool(val))
            self._vars[key] = var
            row = ctk.CTkFrame(scroll, fg_color=COLORS["surface"], corner_radius=6)
            row.pack(fill="x", padx=6, pady=4)
            ctk.CTkCheckBox(
                row,
                text=f"{label}: {val or '(empty)'}",
                variable=var,
                font=font_body(),
                fg_color=COLORS["highlight"],
            ).pack(anchor="w", padx=10, pady=6)

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=18, pady=12)
        ctk.CTkButton(
            foot,
            text="Strip All Metadata & Save Copy",
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_body(bold=True),
            command=lambda: self._strip(strip_all=True),
        ).pack(side="right", padx=4)
        ctk.CTkButton(
            foot,
            text="Strip Selected & Save Copy",
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            font=font_body(bold=True),
            command=lambda: self._strip(strip_all=False),
        ).pack(side="right", padx=4)

    def _strip(self, strip_all: bool) -> None:
        stem, ext = os.path.splitext(os.path.basename(self.file_path))
        out = filedialog.asksaveasfilename(
            title="Save Stripped PDF As",
            defaultextension=".pdf",
            initialfile=f"{stem}_clean{ext}",
            filetypes=[("PDF Files", "*.pdf")],
        )
        if not out:
            return
        fields = None if strip_all else [k for k, v in self._vars.items() if v.get()]
        try:
            saved = strip_pdf_metadata(self.file_path, out, fields_to_strip=fields)
            messagebox.showinfo("Metadata Stripped", f"Clean copy saved to:\n{saved}")
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Error", f"Failed to strip metadata: {exc}")


class SettingsDialog(_BaseModal):
    """Application settings: reading mode, zoom, Pomodoro, auto-save, fonts, API key, Google Drive."""

    def __init__(
        self,
        parent: tk.Widget,
        storage: StorageManager,
        ai_service: AISidebarService,
        cloud_sync: CloudSyncManager,
        on_applied: Callable[[], None],
    ) -> None:
        super().__init__(parent, "PDF Studio Settings", 560, 620)
        self.storage = storage
        self.ai_service = ai_service
        self.cloud_sync = cloud_sync
        self.on_applied = on_applied

        s = storage.get_settings()

        scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["panel"], corner_radius=8)
        scroll.pack(fill="both", expand=True, padx=16, pady=(14, 10))

        # Reading preferences
        ctk.CTkLabel(scroll, text="Appearance & Reading", font=font_heading()).pack(
            anchor="w", padx=12, pady=(8, 6)
        )
        self.mode_var = ctk.StringVar(value=str(s.get("reading_mode", "dark")))
        self._row_option(scroll, "Default Reading Mode", self.mode_var, ["dark", "sepia", "light"])

        self.zoom_entry = self._row_entry(
            scroll, "Default Zoom (%)", str(int(round(float(s.get("default_zoom", 1.0)) * 100)))
        )

        # Fonts
        self.font_var = ctk.StringVar(value=str(s.get("font_family", "Inter")))
        self._row_option(
            scroll,
            "Default Text Font",
            self.font_var,
            ["Inter", "Arial", "Times New Roman", "Courier New", "Verdana"],
        )
        self.fsize_entry = self._row_entry(scroll, "Default Font Size", str(s.get("font_size", 13)))

        # Pomodoro
        ctk.CTkLabel(scroll, text="Pomodoro Timer (minutes)", font=font_heading()).pack(
            anchor="w", padx=12, pady=(14, 6)
        )
        self.pomo_work = self._row_entry(scroll, "Work Interval", str(s.get("pomodoro_work_min", 50)))
        self.pomo_short = self._row_entry(scroll, "Short Break", str(s.get("pomodoro_short_min", 10)))
        self.pomo_long = self._row_entry(scroll, "Long Break", str(s.get("pomodoro_long_min", 15)))

        # Auto-save
        ctk.CTkLabel(scroll, text="Auto-Save", font=font_heading()).pack(
            anchor="w", padx=12, pady=(14, 6)
        )
        self.autosave_var = ctk.BooleanVar(value=bool(s.get("auto_save_enabled", True)))
        ctk.CTkCheckBox(
            scroll,
            text="Enable Auto-Save",
            variable=self.autosave_var,
            font=font_body(),
            fg_color=COLORS["highlight"],
        ).pack(anchor="w", padx=12, pady=4)
        self.autosave_min = self._row_entry(
            scroll, "Auto-Save Interval (min)", str(s.get("auto_save_interval_min", 5))
        )

        # Encrypted Gemini API Key
        ctk.CTkLabel(scroll, text="AI Settings (Gemini)", font=font_heading()).pack(
            anchor="w", padx=12, pady=(14, 4)
        )
        ctk.CTkLabel(
            scroll,
            text="Gemini API Key (Free — get from aistudio.google.com)",
            font=font_body(),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=12, pady=(0, 4))

        gem_row = ctk.CTkFrame(scroll, fg_color="transparent")
        gem_row.pack(fill="x", padx=12, pady=4)
        self._has_saved_key = bool(self.ai_service.get_api_key())
        self.api_entry = ctk.CTkEntry(
            gem_row,
            font=font_body(),
            show="*",
            placeholder_text="••••••••  (key saved - type a new one to replace)" if self._has_saved_key else "Enter Gemini API key",
        )
        self.api_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.gem_connect_btn = ctk.CTkButton(
            gem_row,
            text="Save & Connect",
            width=118,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            font=font_body(bold=True),
            command=self._connect_gemini,
        )
        self.gem_connect_btn.pack(side="right")

        init_status = "🟢 Connected" if self.ai_service.is_ready() else "🔴 Not connected"
        self.gem_status_lbl = ctk.CTkLabel(
            scroll, text=init_status, font=font_body(bold=True)
        )
        self.gem_status_lbl.pack(anchor="w", padx=12, pady=(0, 6))

        # Google Drive
        ctk.CTkLabel(scroll, text="Google Drive Sync", font=font_heading()).pack(
            anchor="w", padx=12, pady=(14, 6)
        )
        self.autosync_var = ctk.BooleanVar(value=bool(s.get("auto_sync_enabled", False)))
        ctk.CTkCheckBox(
            scroll,
            text="Auto-Sync to Google Drive on Save",
            variable=self.autosync_var,
            font=font_body(),
            fg_color=COLORS["highlight"],
        ).pack(anchor="w", padx=12, pady=4)

        self.allow_ext_var = ctk.BooleanVar(value=bool(s.get("allow_external_services", False)))
        ctk.CTkCheckBox(
            scroll,
            text="Allow sending text/files to external services (AI assistant, translation, Google Drive)",
            variable=self.allow_ext_var,
            font=font_body(),
            fg_color=COLORS["highlight"],
        ).pack(anchor="w", padx=12, pady=4)

        g_row = ctk.CTkFrame(scroll, fg_color="transparent")
        g_row.pack(fill="x", padx=12, pady=6)
        ctk.CTkButton(
            g_row,
            text="Load OAuth client_secrets.json",
            fg_color=COLORS["surface"],
            hover_color=COLORS["btn_hover"],
            command=self._load_gdrive_json,
        ).pack(side="left", padx=(0, 8))

        self.gdrive_btn = ctk.CTkButton(
            g_row,
            text="Disconnect Drive" if self.cloud_sync.is_connected() else "Connect Google Drive",
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            command=self._toggle_gdrive,
        )
        self.gdrive_btn.pack(side="left")

        # Footer Save
        ctk.CTkButton(
            self,
            text="Save Settings",
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_label(bold=True),
            height=34,
            command=self._save,
        ).pack(pady=(0, 14))

    def _row_entry(self, parent: tk.Widget, label: str, initial: str, show: str = "") -> ctk.CTkEntry:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=4)
        ctk.CTkLabel(row, text=label, font=font_body(), width=190, anchor="w").pack(side="left")
        ent = ctk.CTkEntry(row, font=font_body(), show=show)
        ent.insert(0, initial)
        ent.pack(side="right", fill="x", expand=True)
        return ent

    def _row_option(
        self, parent: tk.Widget, label: str, var: ctk.StringVar, values: List[str]
    ) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=4)
        ctk.CTkLabel(row, text=label, font=font_body(), width=190, anchor="w").pack(side="left")
        ctk.CTkOptionMenu(row, values=values, variable=var, width=180).pack(side="right")

    def _load_gdrive_json(self) -> None:
        import json as _json

        path = filedialog.askopenfilename(
            title="Select Google OAuth client_secrets.json",
            filetypes=[("JSON Files", "*.json")],
        )
        if not path:
            return
        try:
            if os.path.getsize(path) > 64 * 1024:
                messagebox.showerror("Invalid OAuth JSON", "File too large.")
                return
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            parsed = _json.loads(raw)
            if not isinstance(parsed, dict) or ("installed" not in parsed and "web" not in parsed):
                messagebox.showerror("Invalid OAuth JSON", "Invalid OAuth JSON file.")
                return
            self.cloud_sync.set_client_config_json(raw)
            messagebox.showinfo("OAuth Config Loaded", "Google OAuth credentials encrypted and saved.")
        except Exception as exc:
            logger.error("Failed loading OAuth JSON: %s", exc)
            messagebox.showerror("Invalid OAuth JSON", "Invalid OAuth JSON file.")

    def _toggle_gdrive(self) -> None:
        if self.cloud_sync.is_connected():
            self.cloud_sync.disconnect()
            self.gdrive_btn.configure(text="Connect Google Drive")
            messagebox.showinfo("Disconnected", "Google Drive disconnected.")
        else:
            self.cloud_sync.connect_oauth_async(
                on_success=lambda msg: self.after(
                    0,
                    lambda: (
                        self.gdrive_btn.configure(text="Disconnect Drive"),
                        messagebox.showinfo("Google Drive", msg),
                    ),
                ),
                on_error=lambda err: self.after(0, lambda: messagebox.showerror("OAuth Error", err)),
            )

    def _connect_gemini(self) -> None:
        key = self.api_entry.get().strip()
        if not key:
            if getattr(self, "_has_saved_key", False):
                return
            self.gem_status_lbl.configure(text="🔴 Not connected")
            messagebox.showwarning("Gemini API", "Please enter a Gemini API key.")
            return
        self.gem_status_lbl.configure(text="🟡 Connecting...")
        self.gem_connect_btn.configure(state="disabled")

        def on_res(ok: bool) -> None:
            def ui_done() -> None:
                if not self.winfo_exists():
                    return
                self.gem_connect_btn.configure(state="normal")
                if ok:
                    self._has_saved_key = True
                    self.api_entry.delete(0, "end")
                    self.api_entry.configure(
                        placeholder_text="••••••••  (key saved - type a new one to replace)"
                    )
                    self.gem_status_lbl.configure(text="🟢 Connected")
                else:
                    self.gem_status_lbl.configure(text="🔴 Invalid key")
                    messagebox.showerror(
                        "Gemini Connection Failed",
                        "Could not connect with that Gemini API key. Please check the key and your internet connection.",
                    )

            self.after(0, ui_done)

        self.ai_service.connect_and_save_async(key, on_res)

    def _save(self) -> None:
        try:
            raw_zoom = int(self.zoom_entry.get().strip())
            zoom_pct = max(50, min(400, raw_zoom))
            if raw_zoom != zoom_pct:
                self.zoom_entry.delete(0, "end")
                self.zoom_entry.insert(0, str(zoom_pct))
                messagebox.showwarning(
                    "Zoom Clamped",
                    f"Zoom value {raw_zoom}% is out of range. Set to {zoom_pct}% (valid: 50–400%).",
                )
            fsize = max(8, min(72, int(self.fsize_entry.get().strip())))
            pw = max(1, int(self.pomo_work.get().strip()))
            ps = max(1, int(self.pomo_short.get().strip()))
            pl = max(1, int(self.pomo_long.get().strip()))
            asave_m = max(1, int(self.autosave_min.get().strip()))
        except ValueError:
            messagebox.showerror("Invalid Input", "Numeric fields must contain valid integers.")
            return

        self.storage.update_settings(
            {
                "reading_mode": self.mode_var.get(),
                "default_zoom": round(zoom_pct / 100.0, 2),
                "font_family": self.font_var.get(),
                "font_size": fsize,
                "pomodoro_work_min": pw,
                "pomodoro_short_min": ps,
                "pomodoro_long_min": pl,
                "auto_save_enabled": self.autosave_var.get(),
                "auto_save_interval_min": asave_m,
                "auto_sync_enabled": self.autosync_var.get(),
                "allow_external_services": self.allow_ext_var.get(),
            }
        )
        self.on_applied()
        self.destroy()
