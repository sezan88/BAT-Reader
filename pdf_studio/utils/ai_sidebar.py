"""ChatGPT AI sidebar client using encrypted API key storage and background threads."""

from __future__ import annotations

import logging
import threading
from typing import Callable, Dict, List, Optional

from core.security import SecretVault

logger = logging.getLogger("pdf_studio.ai")

OPENAI_API_KEY_SECRET = "openai_api_key"
DEFAULT_MODEL = "gpt-4o-mini"


class AISidebarService:
    """Manages encrypted OpenAI API key, conversation history, and async requests."""

    def __init__(self, vault: SecretVault) -> None:
        self.vault = vault
        self._history: List[Dict[str, str]] = []
        self._lock = threading.RLock()

    def has_api_key(self) -> bool:
        return bool(self.get_api_key().strip())

    def get_api_key(self) -> str:
        return self.vault.get_secret(OPENAI_API_KEY_SECRET, "")

    def set_api_key(self, api_key: str) -> None:
        self.vault.set_secret(OPENAI_API_KEY_SECRET, api_key.strip())

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()

    def ask_async(
        self,
        prompt: str,
        page_context: Optional[str],
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
        model: str = DEFAULT_MODEL,
    ) -> None:
        """Send chat prompt (+ optional page text) to OpenAI in a background thread."""
        api_key = self.get_api_key().strip()
        if not api_key:
            on_error(
                "OpenAI API key is not configured.\n"
                "Add your API key in the AI panel or Settings (stored encrypted)."
            )
            return

        user_prompt = (prompt or "").strip()
        if not user_prompt:
            on_error("Please enter a question or prompt.")
            return

        def worker() -> None:
            try:
                from openai import OpenAI

                client = OpenAI(api_key=api_key, timeout=30.0)
                messages: List[Dict[str, str]] = [
                    {
                        "role": "system",
                        "content": (
                            "You are PDF Studio's concise, helpful reading assistant. "
                            "Answer clearly using Markdown when helpful."
                        ),
                    }
                ]
                if page_context and page_context.strip():
                    trimmed = page_context.strip()[:7000]
                    messages.append(
                        {
                            "role": "system",
                            "content": f"Current PDF page content for reference:\n\n{trimmed}",
                        }
                    )

                with self._lock:
                    messages.extend(self._history[-10:])
                    messages.append({"role": "user", "content": user_prompt})

                resp = client.chat.completions.create(
                    model=model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0.4,
                    max_tokens=1000,
                )
                reply = (resp.choices[0].message.content or "").strip()
                if not reply:
                    raise RuntimeError("Empty response received from OpenAI.")

                with self._lock:
                    self._history.append({"role": "user", "content": user_prompt})
                    self._history.append({"role": "assistant", "content": reply})

                on_success(reply)
            except Exception as exc:
                logger.exception("OpenAI request failed")
                msg = str(exc)
                if "401" in msg or "Incorrect API key" in msg:
                    on_error("Invalid OpenAI API key. Please check your key in Settings.")
                elif "timeout" in msg.lower() or "connection" in msg.lower():
                    on_error("Network timeout contacting OpenAI. Check your internet connection.")
                else:
                    on_error(f"AI Assistant error: {msg}")

        threading.Thread(target=worker, daemon=True, name="PDFStudio-AI").start()

    def summarize_async(
        self,
        text: str,
        is_selection: bool,
        on_success: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            on_error("No text available on this page to summarize.")
            return
        prefix = (
            "Provide a clear, structured bullet-point summary of the following selected excerpt:"
            if is_selection
            else "Provide a clear, structured bullet-point summary of this PDF page:"
        )
        self.ask_async(
            prompt=f"{prefix}\n\n{cleaned[:8000]}",
            page_context=None,
            on_success=on_success,
            on_error=on_error,
        )
