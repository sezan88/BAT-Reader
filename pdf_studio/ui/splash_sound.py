"""Non-blocking startup sound player for BATREADER splash screen."""

from __future__ import annotations

import logging
import os
import sys
import threading

logger = logging.getLogger("pdf_studio.splash_sound")

_FALLBACK_SOUND = r"D:\WORKSTATION\PDF READER\Code\pdf_studio\assets\sounds\loading.mp3"


def _resolve_sound_path() -> str | None:
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [os.path.join(base, "assets", "sounds", "loading.mp3")]
    if hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(getattr(sys, "_MEIPASS"), "assets", "sounds", "loading.mp3"))
    candidates.append(_FALLBACK_SOUND)
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


class SplashSound:
    """Plays loading.mp3 in a daemon thread and fades out cleanly without quitting pygame.mixer."""

    _lock = threading.Lock()
    _cancel_event = threading.Event()
    _playing = False

    @classmethod
    def start(cls) -> None:
        with cls._lock:
            cls._cancel_event.clear()
            cls._playing = False

        def worker() -> None:
            try:
                path = _resolve_sound_path()
                if not path:
                    return
                os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
                import pygame

                with cls._lock:
                    if cls._cancel_event.is_set():
                        return
                    if not pygame.mixer.get_init():
                        pygame.mixer.init()
                    if cls._cancel_event.is_set():
                        return
                    pygame.mixer.music.load(path)
                    pygame.mixer.music.set_volume(0.8)
                    pygame.mixer.music.play(loops=0)
                    cls._playing = True
            except Exception as exc:
                logger.info("Splash sound unavailable: %s", exc)

        threading.Thread(target=worker, daemon=True, name="BATREADER-SplashSound").start()

    @classmethod
    def stop(cls, fade_ms: int = 500) -> None:
        with cls._lock:
            cls._cancel_event.set()
            was_playing = cls._playing
            cls._playing = False
        if not was_playing:
            return
        try:
            import pygame

            if not pygame.mixer.get_init():
                return
            if fade_ms > 0:
                pygame.mixer.music.fadeout(fade_ms)

                def _unload_later() -> None:
                    try:
                        if hasattr(pygame.mixer.music, "unload"):
                            pygame.mixer.music.unload()
                        else:
                            pygame.mixer.music.stop()
                    except Exception:
                        pass

                t = threading.Timer(fade_ms / 1000.0 + 0.05, _unload_later)
                t.daemon = True
                t.start()
            else:
                pygame.mixer.music.stop()
                if hasattr(pygame.mixer.music, "unload"):
                    pygame.mixer.music.unload()
        except Exception:
            pass
