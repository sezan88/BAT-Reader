"""Right collapsible sidebar: Gemini AI Assistant (with Quick Actions) & Notes overview."""

from __future__ import annotations

import tkinter as tk
from typing import TYPE_CHECKING, Callable, List, Optional

import customtkinter as ctk

from core.annotations import StickyNoteAnnot, TextBoxAnnot
from core.pdf_engine import PDFDocumentWrapper
from ui.themes import COLORS, CTkTooltip, font_body, font_label

if TYPE_CHECKING:
    from utils.ai_sidebar import AISidebarService


class RightSidebar(ctk.CTkFrame):
    """Collapsible right sidebar hosting Gemini AI assistant and page notes."""

    TARGET_WIDTH = 328

    def __init__(
        self,
        master: tk.Widget,
        ai_service: Optional[AISidebarService],
        get_page_text_cb: Callable[[], str],
        on_jump_to_page: Callable[[int], None],
        on_open_settings: Callable[[], None],
        get_selected_text_cb: Optional[Callable[[], str]] = None,
    ) -> None:
        super().__init__(
            master,
            width=0,
            fg_color=COLORS["panel"],
            corner_radius=0,
        )
        self.pack_propagate(False)
        self.ai_service = ai_service
        self.get_page_text_cb = get_page_text_cb
        self.get_selected_text_cb = get_selected_text_cb
        self.on_jump_to_page = on_jump_to_page
        self.on_open_settings = on_open_settings

        self._is_open: bool = False
        self._animating: bool = False
        self._spinner_after_id: Optional[str] = None
        self._spinner_idx: int = 0
        self._active_tab: str = "ai"

        # Header + tab buttons
        header = ctk.CTkFrame(self, fg_color=COLORS["surface"], height=38, corner_radius=0)
        header.pack(fill="x")
        header.pack_propagate(False)

        self.ai_tab_btn = ctk.CTkButton(
            header,
            text="Gemini AI",
            width=110,
            height=26,
            font=font_body(bold=True),
            corner_radius=6,
            command=lambda: self.switch_tab("ai"),
        )
        self.ai_tab_btn.pack(side="left", padx=(8, 4), pady=6)

        self.notes_tab_btn = ctk.CTkButton(
            header,
            text="Notes",
            width=80,
            height=26,
            font=font_body(bold=True),
            corner_radius=6,
            command=lambda: self.switch_tab("notes"),
        )
        self.notes_tab_btn.pack(side="left", padx=4, pady=6)

        close_btn = ctk.CTkButton(
            header,
            text="✕",
            width=26,
            height=24,
            fg_color="transparent",
            hover_color=COLORS["btn_hover"],
            text_color=COLORS["text_secondary"],
            command=lambda: self.set_open(False),
        )
        close_btn.pack(side="right", padx=6)

        # Body container
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(fill="both", expand=True)

        self._build_ai_panel()
        self._build_notes_panel()
        self.switch_tab("ai")

    @property
    def is_open(self) -> bool:
        return self._is_open

    def set_open(self, should_open: bool, animate: bool = True) -> None:
        if self._is_open == should_open and not self._animating:
            return
        self._is_open = should_open
        if not animate:
            self.configure(width=self.TARGET_WIDTH if should_open else 0)
            return

        start_w = self.winfo_width() or (self.TARGET_WIDTH if not should_open else 0)
        end_w = self.TARGET_WIDTH if should_open else 0
        steps = 10
        self._animating = True

        def step(i: int) -> None:
            if not self.winfo_exists():
                return
            t = i / steps
            eased = 1 - (1 - t) ** 3
            w = int(round(start_w + (end_w - start_w) * eased))
            self.configure(width=max(0, w))
            if i < steps:
                self.after(14, lambda: step(i + 1))
            else:
                self._animating = False

        step(1)

    def switch_tab(self, tab: str) -> None:
        self._active_tab = tab
        if tab == "ai":
            self.notes_frame.pack_forget()
            self.ai_frame.pack(fill="both", expand=True)
            self.ai_tab_btn.configure(fg_color=COLORS["accent"], text_color=COLORS["text_primary"])
            self.notes_tab_btn.configure(fg_color="transparent", text_color=COLORS["text_secondary"])
            self._refresh_key_banner()
        else:
            self.ai_frame.pack_forget()
            self.notes_frame.pack(fill="both", expand=True)
            self.notes_tab_btn.configure(fg_color=COLORS["accent"], text_color=COLORS["text_primary"])
            self.ai_tab_btn.configure(fg_color="transparent", text_color=COLORS["text_secondary"])

    # ------------------------------------------------------------------
    # AI Chat Panel
    # ------------------------------------------------------------------
    def _build_ai_panel(self) -> None:
        self.ai_frame = ctk.CTkFrame(self.body, fg_color="transparent")

        # API Key banner slot (always above chat_scroll)
        self.key_banner_slot = ctk.CTkFrame(self.ai_frame, fg_color="transparent", height=0)
        self.key_banner_slot.pack(fill="x")

        # API Key banner (shown inline if key missing or invalid)
        self.key_banner = ctk.CTkFrame(
            self.key_banner_slot,
            fg_color=COLORS["surface"],
            corner_radius=8,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.key_banner_lbl = ctk.CTkLabel(
            self.key_banner,
            text="Enter your free Gemini API key in Settings to enable AI features.",
            font=("Segoe UI", 10),
            text_color=COLORS["warning"],
            wraplength=200,
            justify="left",
        )
        self.key_banner_lbl.pack(side="left", fill="x", expand=True, padx=(8, 4), pady=6)
        ctk.CTkButton(
            self.key_banner,
            text="Settings",
            width=66,
            height=26,
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_body(bold=True),
            command=self.on_open_settings,
        ).pack(side="right", padx=(0, 8), pady=6)

        # Chat history scroll area
        self.chat_scroll = ctk.CTkScrollableFrame(
            self.ai_frame,
            fg_color=COLORS["bg"],
            corner_radius=8,
            scrollbar_button_color=COLORS["surface"],
        )
        self.chat_scroll.pack(fill="both", expand=True, padx=8, pady=(8, 4))

        self.empty_hint = ctk.CTkLabel(
            self.chat_scroll,
            text="Ask anything about the current PDF page,\nor right-click selected text → Summarize with AI.",
            font=font_body(),
            text_color=COLORS["text_secondary"],
            justify="center",
            wraplength=260,
        )
        self.empty_hint.pack(pady=36)

        # Loading indicator row
        self.spinner_lbl = ctk.CTkLabel(
            self.ai_frame,
            text="",
            font=font_body(),
            text_color=COLORS["highlight"],
            height=18,
        )
        self.spinner_lbl.pack(fill="x", padx=10)

        # Quick Action Buttons
        qa_row = ctk.CTkFrame(self.ai_frame, fg_color="transparent")
        qa_row.pack(fill="x", padx=8, pady=(2, 2))
        ctk.CTkButton(
            qa_row,
            text="Summarize Page",
            height=24,
            font=("Segoe UI", 10, "bold"),
            fg_color=COLORS["surface"],
            hover_color=COLORS["accent"],
            command=self._quick_summarize_page,
        ).pack(side="left", fill="x", expand=True, padx=(0, 2))
        ctk.CTkButton(
            qa_row,
            text="Explain Selection",
            height=24,
            font=("Segoe UI", 10, "bold"),
            fg_color=COLORS["surface"],
            hover_color=COLORS["accent"],
            command=self._quick_explain_selection,
        ).pack(side="left", fill="x", expand=True, padx=2)
        ctk.CTkButton(
            qa_row,
            text="Translate (BN)",
            height=24,
            font=("Segoe UI", 10, "bold"),
            fg_color=COLORS["surface"],
            hover_color=COLORS["accent"],
            command=self._quick_translate_bn,
        ).pack(side="left", fill="x", expand=True, padx=(2, 0))

        # Options bar
        opt_row = ctk.CTkFrame(self.ai_frame, fg_color="transparent")
        opt_row.pack(fill="x", padx=8, pady=(2, 2))

        self.include_page_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            opt_row,
            text="Include page context",
            variable=self.include_page_var,
            font=font_body(),
            checkbox_width=16,
            checkbox_height=16,
            fg_color=COLORS["highlight"],
        ).pack(side="left")

        clear_btn = ctk.CTkButton(
            opt_row,
            text="Clear",
            width=48,
            height=22,
            fg_color="transparent",
            hover_color=COLORS["btn_hover"],
            text_color=COLORS["text_secondary"],
            font=font_body(),
            command=self._clear_chat,
        )
        clear_btn.pack(side="right")

        # Input row
        in_row = ctk.CTkFrame(self.ai_frame, fg_color="transparent")
        in_row.pack(fill="x", padx=8, pady=(2, 8))

        self.prompt_box = ctk.CTkTextbox(
            in_row,
            height=58,
            font=font_body(),
            fg_color=COLORS["surface"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            wrap="word",
        )
        self.prompt_box.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.prompt_box.bind("<Return>", self._on_prompt_enter)

        self.send_btn = ctk.CTkButton(
            in_row,
            text="Ask",
            width=54,
            height=58,
            fg_color=COLORS["highlight"],
            hover_color=COLORS["highlight_hover"],
            font=font_body(bold=True),
            command=self._send_prompt,
        )
        self.send_btn.pack(side="right")

    def set_ai_service(self, svc: Optional[AISidebarService]) -> None:
        self.ai_service = svc
        self._refresh_key_banner()

    def _ai_loading_notice(self) -> bool:
        if self.ai_service is None:
            self.set_open(True)
            self.switch_tab("ai")
            self._append_bubble(
                "Gemini AI",
                "AI is still loading, please try again in a moment.",
                is_user=False,
            )
            return True
        return False

    def _refresh_key_banner(self) -> None:
        if self.ai_service is None:
            self.key_banner_lbl.configure(text="AI is loading...")
            self.key_banner.pack(fill="x", padx=8, pady=(8, 0))
            return
        if self.ai_service.is_ready():
            self.key_banner.pack_forget()
        else:
            if self.ai_service.startup_key_invalid:
                self.key_banner_lbl.configure(
                    text="API key expired or invalid — update in Settings"
                )
            else:
                self.key_banner_lbl.configure(
                    text="Enter your free Gemini API key in Settings to enable AI features."
                )
            self.key_banner.pack(fill="x", padx=8, pady=(8, 0))

    def _quick_summarize_page(self) -> None:
        text = self.get_page_text_cb()
        self.request_summary(text, is_selection=False)

    def _quick_explain_selection(self) -> None:
        if self._ai_loading_notice():
            return
        sel = self.get_selected_text_cb() if self.get_selected_text_cb else ""
        text = sel.strip() or self.get_page_text_cb()
        self.set_open(True)
        self.switch_tab("ai")
        self._append_bubble("You", "Explain selection" if sel.strip() else "Explain current page", is_user=True)
        self._set_loading(True)
        self.ai_service.explain_async(
            text,
            on_success=lambda r: self.after(0, lambda: self._handle_ai_reply(r)),
            on_error=lambda e: self.after(0, lambda: self._handle_ai_error(e)),
        )

    def _quick_translate_bn(self) -> None:
        if self._ai_loading_notice():
            return
        text = self.get_page_text_cb()
        self.set_open(True)
        self.switch_tab("ai")
        self._append_bubble("You", "Translate page to Bengali", is_user=True)
        self._set_loading(True)
        self.ai_service.translate_async(
            text,
            on_success=lambda r: self.after(0, lambda: self._handle_ai_reply(r)),
            on_error=lambda e: self.after(0, lambda: self._handle_ai_error(e)),
        )

    def _on_prompt_enter(self, event: tk.Event) -> Optional[str]:
        if event.state & 0x0001:  # Shift+Return inserts newline
            return None
        self._send_prompt()
        return "break"

    def _send_prompt(self) -> None:
        prompt = self.prompt_box.get("1.0", "end").strip()
        if not prompt:
            return
        if self._ai_loading_notice():
            return
        self.prompt_box.delete("1.0", "end")
        self._append_bubble("You", prompt, is_user=True)

        ctx = self.get_page_text_cb() if self.include_page_var.get() else None
        self._set_loading(True)

        def on_ok(reply: str) -> None:
            self.after(0, lambda: self._handle_ai_reply(reply))

        def on_err(err: str) -> None:
            self.after(0, lambda: self._handle_ai_error(err))

        self.ai_service.ask_async(prompt, ctx, on_ok, on_err)

    def request_summary(self, text: str, is_selection: bool) -> None:
        """Triggered by right-click 'Summarize with AI'."""
        if self._ai_loading_notice():
            return
        self.set_open(True)
        self.switch_tab("ai")
        label = "Summarize selected text" if is_selection else "Summarize current page"
        self._append_bubble("You", label, is_user=True)
        self._set_loading(True)

        def on_ok(reply: str) -> None:
            self.after(0, lambda: self._handle_ai_reply(reply))

        def on_err(err: str) -> None:
            self.after(0, lambda: self._handle_ai_error(err))

        self.ai_service.summarize_async(text, is_selection, on_ok, on_err)

    def _handle_ai_reply(self, reply: str) -> None:
        self._set_loading(False)
        self._append_bubble("Gemini AI", reply, is_user=False)

    def _handle_ai_error(self, err: str) -> None:
        self._set_loading(False)
        self._refresh_key_banner()
        self._append_bubble("Error", err, is_user=False, is_error=True)

    def _set_loading(self, active: bool) -> None:
        if self._spinner_after_id is not None:
            try:
                self.after_cancel(self._spinner_after_id)
            except Exception:
                pass
            self._spinner_after_id = None

        if not active:
            self.spinner_lbl.configure(text="")
            self.send_btn.configure(state="normal")
            return

        self.send_btn.configure(state="disabled")
        frames = ["⠋ Thinking...", "⠙ Thinking...", "⠹ Thinking...", "⠸ Thinking...", "⠼ Thinking...", "⠴ Thinking..."]

        def animate() -> None:
            if not self.winfo_exists():
                return
            self.spinner_lbl.configure(text=frames[self._spinner_idx % len(frames)])
            self._spinner_idx += 1
            self._spinner_after_id = self.after(120, animate)

        animate()

    def _append_bubble(self, sender: str, text: str, is_user: bool, is_error: bool = False) -> None:
        if self.empty_hint.winfo_exists():
            self.empty_hint.pack_forget()

        bg = COLORS["accent"] if is_user else ("#3d1c26" if is_error else COLORS["surface"])
        bubble = ctk.CTkFrame(self.chat_scroll, fg_color=bg, corner_radius=8)
        bubble.pack(fill="x", padx=6, pady=4)

        top = ctk.CTkFrame(bubble, fg_color="transparent")
        top.pack(fill="x", padx=8, pady=(5, 2))

        ctk.CTkLabel(
            top,
            text=sender,
            font=("Segoe UI", 10, "bold"),
            text_color=COLORS["highlight"] if not is_user else "#90caf9",
        ).pack(side="left")

        if not is_user and not is_error:
            copy_btn = ctk.CTkButton(
                top,
                text="Copy",
                width=42,
                height=20,
                fg_color=COLORS["panel"],
                hover_color=COLORS["btn_hover"],
                font=("Segoe UI", 10),
                command=lambda t=text: self._copy_to_clipboard(t),
            )
            copy_btn.pack(side="right")
            CTkTooltip(copy_btn, "Copy response")

        lbl = ctk.CTkLabel(
            bubble,
            text=text,
            font=font_body(),
            text_color=COLORS["text_primary"],
            justify="left",
            anchor="w",
            wraplength=260,
        )
        lbl.pack(fill="x", padx=8, pady=(0, 6))
        self.after(30, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def _copy_to_clipboard(self, text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except Exception:
            pass

    def _clear_chat(self) -> None:
        for child in list(self.chat_scroll.winfo_children()):
            if child is not self.empty_hint:
                child.destroy()
        self.empty_hint.pack(pady=36)

    # ------------------------------------------------------------------
    # Notes Overview Panel
    # ------------------------------------------------------------------
    def _build_notes_panel(self) -> None:
        self.notes_frame = ctk.CTkFrame(self.body, fg_color="transparent")
        self.notes_scroll = ctk.CTkScrollableFrame(
            self.notes_frame,
            fg_color=COLORS["bg"],
            corner_radius=8,
        )
        self.notes_scroll.pack(fill="both", expand=True, padx=8, pady=8)

    def refresh_notes(self, doc: Optional[PDFDocumentWrapper]) -> None:
        for child in self.notes_scroll.winfo_children():
            child.destroy()

        if doc is None:
            ctk.CTkLabel(
                self.notes_scroll,
                text="Open a PDF to view sticky notes and text annotations.",
                font=font_body(),
                text_color=COLORS["text_secondary"],
                wraplength=250,
            ).pack(pady=24)
            return

        notes: List[StickyNoteAnnot | TextBoxAnnot] = [
            a
            for a in doc.annotations.all_annotations()
            if isinstance(a, (StickyNoteAnnot, TextBoxAnnot))
        ]
        if not notes:
            ctk.CTkLabel(
                self.notes_scroll,
                text="No sticky notes or text boxes yet.",
                font=font_body(),
                text_color=COLORS["text_secondary"],
            ).pack(pady=24)
            return

        for item in notes:
            kind_lbl = "Sticky Note" if isinstance(item, StickyNoteAnnot) else "Text Box"
            card = ctk.CTkFrame(
                self.notes_scroll,
                fg_color=COLORS["surface"],
                border_width=1,
                border_color=COLORS["border"],
                corner_radius=8,
            )
            card.pack(fill="x", padx=4, pady=4)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=8, pady=(6, 2))
            ctk.CTkLabel(
                top,
                text=f"Page {item.page + 1} · {kind_lbl}",
                font=("Segoe UI", 10, "bold"),
                text_color=COLORS["highlight"],
            ).pack(side="left")
            ctk.CTkButton(
                top,
                text="Go",
                width=36,
                height=20,
                fg_color=COLORS["accent"],
                hover_color=COLORS["accent_hover"],
                font=("Segoe UI", 10),
                command=lambda p=item.page: self.on_jump_to_page(p),
            ).pack(side="right")

            preview = (item.text or "(empty)").strip()
            if len(preview) > 140:
                preview = preview[:137] + "..."
            ctk.CTkLabel(
                card,
                text=preview,
                font=font_body(),
                text_color=COLORS["text_primary"],
                justify="left",
                anchor="w",
                wraplength=250,
            ).pack(fill="x", padx=8, pady=(0, 6))
