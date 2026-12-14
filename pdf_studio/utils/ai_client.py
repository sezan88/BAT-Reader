"""Gemini AI client for PDF Studio (Folio)."""

from __future__ import annotations

import logging
import google.generativeai as genai

logger = logging.getLogger("pdf_studio")

_model = None
_PREFERRED_MODELS = (
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-flash-latest",
    "gemini-1.5-flash",
)


def initialize_gemini(api_key: str) -> bool:
    """
    Initialize Gemini with the user's API key.
    Automatically selects an available generateContent model.
    Returns True if successful, False if key is invalid or unreachable.
    """
    global _model
    key = (api_key or "").strip()
    if not key:
        _model = None
        return False
    try:
        genai.configure(api_key=key)
        candidates = list(_PREFERRED_MODELS)
        # Also discover available models from the API in case preferred names change
        try:
            discovered = [
                m.name.replace("models/", "")
                for m in genai.list_models()
                if "generateContent" in getattr(m, "supported_generation_methods", [])
            ]
            for name in discovered:
                if "flash" in name and name not in candidates:
                    candidates.append(name)
            for name in discovered:
                if name not in candidates:
                    candidates.append(name)
        except Exception as list_exc:
            logger.warning("Could not list Gemini models: %s", list_exc)

        last_err: Exception | None = None
        for model_name in candidates:
            try:
                candidate = genai.GenerativeModel(model_name)
                candidate.generate_content("test")
                _model = candidate
                logger.info("Gemini API initialized successfully with model: %s", model_name)
                return True
            except Exception as exc:
                last_err = exc
                msg = str(exc).lower()
                # If API key itself is invalid, stop immediately instead of retrying models
                if "api_key_invalid" in msg or "api key not valid" in msg:
                    break
                continue

        logger.error("Gemini initialization failed: %s", last_err)
        _model = None
        return False
    except Exception as e:
        logger.error(f"Gemini initialization failed: {e}")
        _model = None
        return False


def is_ready() -> bool:
    """Check if Gemini is initialized and ready."""
    return _model is not None


def ask(prompt: str, context: str = "") -> str:
    """
    Send a prompt to Gemini and return the response text.

    Args:
        prompt: The user's question or instruction
        context: Optional PDF page text to include as context

    Returns:
        Response text from Gemini
    """
    global _model
    if not is_ready():
        return "Gemini is not initialized. Please enter your API key in Settings."

    try:
        full_prompt = prompt
        if context:
            full_prompt = (
                "You are a helpful study assistant. "
                "Here is the content from the current PDF page:\n\n"
                f"{context}\n\n"
                f"User question: {prompt}"
            )

        response = _model.generate_content(full_prompt)
        return response.text
    except Exception as e:
        logger.error(f"Gemini request failed: {e}")
        return f"Error: {str(e)}"


def summarize(text: str) -> str:
    """
    Summarize the given text using Gemini.

    Args:
        text: Text to summarize (selected text or full page)

    Returns:
        Summary text from Gemini
    """
    if not is_ready():
        return "Gemini is not initialized. Please enter your API key in Settings."

    if not text or not text.strip():
        return "No text provided to summarize."

    try:
        prompt = (
            "Summarize the following text clearly and concisely. "
            f"Use simple language. Focus on key points only:\n\n{text}"
        )
        response = _model.generate_content(prompt)
        return response.text
    except Exception as e:
        logger.error(f"Gemini summarize failed: {e}")
        return f"Error: {str(e)}"


def explain(text: str) -> str:
    """
    Explain the given text in simple terms using Gemini.
    """
    if not is_ready():
        return "Gemini is not initialized. Please enter your API key in Settings."

    if not text or not text.strip():
        return "No text selected to explain."

    try:
        prompt = (
            "Explain the following text in simple, easy to understand terms. "
            f"Assume the reader is a university student:\n\n{text}"
        )
        response = _model.generate_content(prompt)
        return response.text
    except Exception as e:
        logger.error(f"Gemini explain failed: {e}")
        return f"Error: {str(e)}"


def translate_to_bengali(text: str) -> str:
    """
    Translate text to Bengali using Gemini.
    Better quality than googletrans for academic content.
    """
    if not is_ready():
        return "Gemini is not initialized. Please enter your API key in Settings."

    if not text or not text.strip():
        return "No text provided to translate."

    try:
        prompt = (
            "Translate the following text to Bengali. "
            f"Return only the Bengali translation, nothing else:\n\n{text}"
        )
        response = _model.generate_content(prompt)
        return response.text
    except Exception as e:
        logger.error(f"Gemini translation failed: {e}")
        return f"Error: {str(e)}"
