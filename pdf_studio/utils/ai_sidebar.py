"""Gemini AI sidebar service using encrypted API key storage and background threads."""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

from core.security import SecretVault
from utils import ai_client

logger = logging.getLogger("pdf_studio.ai")

GEMINI_API_KEY_SECRET = "gemini_api_key"


class AISidebarService:
    """Manages encrypted Gemini API key and background AI requests."""

    def __init__(self, vault: SecretVault) -> None:
        self.vault = vault
        self.startup_key_invalid: bool = False

    def has_api_key(self) -> bool:
        return bool(self.get_api_key().strip())

    def get_api_key(self) -> str:
        return self.vault.get_secret(GEMINI_API_KEY_SECRET, "")

    def set_api_key(self, api_key: str) -> None:
        self.vault.set_secret(GEMINI_API_KEY_SECRET, api_key.strip())

    def is_ready(self) -> bool:
        return ai_client.is_ready()

    def initialize_from_vault_async(
        self,
        on_done: Optional[Callable[[bool], None]] = None,
    ) -> None:
        """Auto-initialize Gemini on startup if an encrypted key is stored."""
        key = self.get_api_key().strip()
        if not key:
            self.startup_key_invalid = False
            if on_done:
                on_done(False)
            return

        def worker() -> None:
            ok = ai_client.initialize_gemini(key)
            self.startup_key_invalid = not ok
            if on_done:
                on_done(ok)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-GeminiInit").start()

    def connect_and_save_async(
        self,
        api_key: str,
        on_result: Callable[[bool], None],
    ) -> None:
        """Test Gemini API key and save to encrypted vault only if valid."""
        cleaned = (api_key or "").strip()

        def worker() -> None:
            ok = ai_client.initialize_gemini(cleaned)
            if ok:
                self.set_api_key(cleaned)
                self.startup_key_invalid = False
            on_result(ok)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-GeminiConnect").start()

    def ask_async(
        self,
        prompt: str,
        page_context: Optional[str],
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        """Send chat prompt (+ optional page text) to Gemini in a background thread."""
        if not ai_client.is_ready():
            on_error("Enter your free Gemini API key in Settings to enable AI features.")
            return

        user_prompt = (prompt or "").strip()
        if not user_prompt:
            on_error("Please enter a question or prompt.")
            return

        def worker() -> None:
            ctx = (page_context or "").strip()[:12000]
            res = ai_client.ask(user_prompt, context=ctx)
            if res.startswith("Error:"):
                on_error(res)
            else:
                on_success(res)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-Gemini").start()

    def summarize_async(
        self,
        text: str,
        is_selection: bool,
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        _ = is_selection
        if not ai_client.is_ready():
            on_error("Enter your free Gemini API key in Settings to enable AI features.")
            return
        cleaned = (text or "").strip()
        if not cleaned:
            on_error("No text available on this page to summarize.")
            return

        def worker() -> None:
            res = ai_client.summarize(cleaned[:12000])
            if res.startswith("Error:"):
                on_error(res)
            else:
                on_success(res)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-GeminiSum").start()

    def explain_async(
        self,
        text: str,
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        if not ai_client.is_ready():
            on_error("Enter your free Gemini API key in Settings to enable AI features.")
            return
        cleaned = (text or "").strip()
        if not cleaned:
            on_error("No text selected or available on this page to explain.")
            return

        def worker() -> None:
            res = ai_client.explain(cleaned[:12000])
            if res.startswith("Error:"):
                on_error(res)
            else:
                on_success(res)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-GeminiExplain").start()

    def translate_async(
        self,
        text: str,
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        if not ai_client.is_ready():
            on_error("Enter your free Gemini API key in Settings to enable AI features.")
            return
        cleaned = (text or "").strip()
        if not cleaned:
            on_error("No text available on this page to translate.")
            return

        def worker() -> None:
            res = ai_client.translate_to_bengali(cleaned[:12000])
            if res.startswith("Error:"):
                on_error(res)
            else:
                on_success(res)

        threading.Thread(target=worker, daemon=True, name="PDFStudio-GeminiTrans").start()
