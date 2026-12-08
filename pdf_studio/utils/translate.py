"""Background Bengali translation using lazy-loaded deep-translator (GoogleTranslator)."""

from __future__ import annotations

import logging
import threading
from typing import Callable, List

logger = logging.getLogger("pdf_studio.translate")

MAX_CHUNK_CHARS = 3500


def _chunk_text(text: str, max_len: int = MAX_CHUNK_CHARS) -> List[str]:
    paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
    chunks: List[str] = []
    current: List[str] = []
    cur_len = 0

    for para in paragraphs:
        if cur_len + len(para) + 1 > max_len and current:
            chunks.append("\n".join(current))
            current = [para]
            cur_len = len(para)
        elif len(para) > max_len:
            if current:
                chunks.append("\n".join(current))
                current = []
                cur_len = 0
            for i in range(0, len(para), max_len):
                chunks.append(para[i : i + max_len])
        else:
            current.append(para)
            cur_len += len(para) + 1

    if current:
        chunks.append("\n".join(current))
    return chunks


def translate_to_bengali_async(
    text: str,
    on_success: Callable[[str], None],
    on_error: Callable[[str], None],
    timeout_seconds: float = 15.0,
) -> None:
    """Translate text to Bengali ('bn') in a background thread."""
    _ = timeout_seconds
    cleaned = (text or "").strip()
    if not cleaned:
        on_error("No text available on this page to translate.")
        return

    def worker() -> None:
        try:
            from deep_translator import GoogleTranslator

            translator = GoogleTranslator(source="auto", target="bn")
            chunks = _chunk_text(cleaned)
            translated_parts: List[str] = []
            for chunk in chunks:
                res = translator.translate(chunk)
                if res:
                    translated_parts.append(str(res))
            output = "\n\n".join(translated_parts).strip()
            if not output:
                raise RuntimeError("Empty translation returned from Google Translate.")
            on_success(output)
        except Exception as exc:
            logger.exception("Translation failed")
            on_error(
                "Translation failed. Check your internet connection and try again.\n"
                f"Details: {exc}"
            )

    threading.Thread(target=worker, daemon=True, name="PDFStudio-Translate").start()
