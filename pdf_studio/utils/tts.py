"""Offline Text-to-Speech controller with reliable sentence-by-sentence playback."""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from typing import Callable, List, Optional, Tuple

logger = logging.getLogger("pdf_studio.tts")


def split_into_sentences(text: str) -> List[str]:
    """Split page text into speakable sentences while preserving readable chunks."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?।])\s+", cleaned)
    sentences: List[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if len(p) > 220:
            words = p.split(" ")
            buf: List[str] = []
            for w in words:
                buf.append(w)
                if len(" ".join(buf)) >= 140:
                    sentences.append(" ".join(buf))
                    buf = []
            if buf:
                sentences.append(" ".join(buf))
        else:
            sentences.append(p)
    return sentences


class TTSManager:
    """Thread-safe offline TTS playback with pause, resume, stop, speed, and voice control."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._is_playing: bool = False
        self._is_paused: bool = False
        self._speed: float = 1.0  # 0.5x to 2.0x
        self._voice_id: Optional[str] = None
        self._voices_cache: Optional[List[Tuple[str, str]]] = None

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    def get_voices(self) -> List[Tuple[str, str]]:
        """Return list of (voice_id, display_name) lazily."""
        if self._voices_cache is not None:
            return self._voices_cache
        try:
            import pyttsx3

            engine = pyttsx3.init()
            voices = engine.getProperty("voices") or []
            self._voices_cache = [(str(v.id), str(v.name)) for v in voices]
            try:
                engine.stop()
            except Exception:
                pass
            return self._voices_cache
        except Exception as exc:
            logger.warning("Could not enumerate TTS voices: %s", exc)
            return []

    def set_speed(self, speed: float) -> None:
        self._speed = max(0.5, min(2.0, float(speed)))

    def set_voice(self, voice_id: str) -> None:
        self._voice_id = voice_id

    def speak_text(
        self,
        text: str,
        on_sentence: Optional[Callable[[str, int, int], None]] = None,
        on_finished: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        """Start speaking text sentence-by-sentence in a background thread."""
        sentences = split_into_sentences(text)
        if not sentences:
            if on_error:
                on_error("No readable text found on the current page.")
            return

        self.stop()
        self._stop_event.clear()
        self._pause_event.clear()
        self._is_playing = True
        self._is_paused = False

        def worker() -> None:
            if sys.platform == "win32":
                self._speak_windows_sapi(sentences, on_sentence, on_finished, on_error)
            else:
                self._speak_pyttsx3(sentences, on_sentence, on_finished, on_error)

        self._thread = threading.Thread(target=worker, daemon=True, name="PDFStudio-TTS")
        self._thread.start()

    def _speak_windows_sapi(
        self,
        sentences: List[str],
        on_sentence: Optional[Callable[[str, int, int], None]],
        on_finished: Optional[Callable[[], None]],
        on_error: Optional[Callable[[str], None]],
    ) -> None:
        """Use Windows SAPI.SpVoice directly with async Speak + WaitUntilDone for 100% reliable sync."""
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        sp_voice = None
        try:
            sp_voice = win32com.client.Dispatch("SAPI.SpVoice")
            total = len(sentences)

            for idx, sentence in enumerate(sentences):
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.06)
                if self._stop_event.is_set():
                    break

                if on_sentence:
                    on_sentence(sentence, idx, total)

                # Map 0.5x..2.0x to SAPI Rate (-6..+6)
                sapi_rate = max(-10, min(10, int(round((self._speed - 1.0) * 6.0))))
                sp_voice.Rate = sapi_rate
                if self._voice_id:
                    try:
                        for v in sp_voice.GetVoices():
                            if str(v.Id) == self._voice_id:
                                sp_voice.Voice = v
                                break
                    except Exception:
                        pass

                # Flag 1 = SVSFlagsAsync
                sp_voice.Speak(sentence, 1)
                paused_native = False
                while not sp_voice.WaitUntilDone(50):
                    if self._stop_event.is_set():
                        # Flag 2 = SVSFPurgeBeforeSpeak
                        sp_voice.Speak("", 2)
                        break
                    if self._pause_event.is_set() and not paused_native:
                        sp_voice.Pause()
                        paused_native = True
                    elif not self._pause_event.is_set() and paused_native:
                        sp_voice.Resume()
                        paused_native = False

            if on_finished:
                on_finished()
        except Exception as exc:
            logger.exception("Windows SAPI TTS playback failed")
            if on_error:
                on_error(f"Text-to-Speech error: {exc}")
        finally:
            self._is_playing = False
            self._is_paused = False
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def _speak_pyttsx3(
        self,
        sentences: List[str],
        on_sentence: Optional[Callable[[str, int, int], None]],
        on_finished: Optional[Callable[[], None]],
        on_error: Optional[Callable[[str], None]],
    ) -> None:
        try:
            import pyttsx3

            total = len(sentences)
            for idx, sentence in enumerate(sentences):
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    time.sleep(0.08)
                if self._stop_event.is_set():
                    break

                if on_sentence:
                    on_sentence(sentence, idx, total)

                engine = pyttsx3.init()
                try:
                    engine.setProperty("rate", int(185 * self._speed))
                    if self._voice_id:
                        engine.setProperty("voice", self._voice_id)
                    engine.say(sentence)
                    engine.runAndWait()
                finally:
                    try:
                        engine.stop()
                    except Exception:
                        pass

            if on_finished:
                on_finished()
        except Exception as exc:
            logger.exception("TTS playback failed")
            if on_error:
                on_error(f"Text-to-Speech error: {exc}")
        finally:
            self._is_playing = False
            self._is_paused = False

    def pause_or_resume(self) -> bool:
        """Toggle pause state; returns True if now paused."""
        if not self._is_playing:
            return False
        if self._pause_event.is_set():
            self._pause_event.clear()
            self._is_paused = False
        else:
            self._pause_event.set()
            self._is_paused = True
        return self._is_paused

    def stop(self) -> None:
        """Stop active playback cleanly."""
        self._stop_event.set()
        self._pause_event.clear()
        self._is_playing = False
        self._is_paused = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None
