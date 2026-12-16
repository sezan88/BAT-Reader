"""Separate-process, clock-driven splash screen for BATREADER."""

from __future__ import annotations

import logging
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageTk

from ui.splash import (
    APP_DISPLAY_NAME,
    SCROLL_SPEED,
    SHEEN_ALPHA,
    SHEEN_PERIOD_S,
    SHEEN_WIDTH_FRAC,
    build_gradient_strip,
    resolve_asset,
)

logger = logging.getLogger("pdf_studio.splash_child")

LOADING_SECONDS = 5.5
FALLBACK_SECONDS = 5.0
MAX_SPLASH_SECONDS = 15.0
SPLASH_SPEED = 1.6
AUDIO_START_TIMEOUT = 1.5
HOLD_TIMEOUT = 45.0
SOUND_VOLUME = 0.8


class SplashClock:
    """Pure clock-driven state machine: WAITING_AUDIO -> RUNNING -> HOLD -> FINISHING."""

    def __init__(
        self,
        now_fn: Callable[[], float] = time.perf_counter,
        fallback_seconds: float = FALLBACK_SECONDS,
        max_seconds: float = MAX_SPLASH_SECONDS,
        audio_timeout: float = AUDIO_START_TIMEOUT,
        hold_timeout: float = HOLD_TIMEOUT,
    ) -> None:
        self._now = now_fn
        self.fallback_seconds = float(fallback_seconds)
        self.max_seconds = float(max_seconds)
        self.audio_timeout = float(audio_timeout)
        self.hold_timeout = float(hold_timeout)

        self.t0: float = self._now()
        self.state: str = "WAITING_AUDIO"
        self.t_play_start: Optional[float] = None
        self.duration: float = self.fallback_seconds
        self.ready: bool = False
        self.ready_at: Optional[float] = None
        self.reached_100_at: Optional[float] = None
        self.hold_start: Optional[float] = None
        self.finishing_start: Optional[float] = None
        self.music_fade_scheduled: bool = False
        self.music_fade_at: Optional[float] = None
        self.progress: float = 0.0

    def on_audio_started(self, t_start: float, length_s: float) -> None:
        if self.state != "WAITING_AUDIO":
            return
        d = float(length_s) if length_s and length_s > 0.1 else self.fallback_seconds
        if d > self.max_seconds:
            logger.warning("Splash audio length %.2fs exceeds MAX_SPLASH_SECONDS (%.2fs); capping.", d, self.max_seconds)
            d = self.max_seconds
        self.t_play_start = float(t_start)
        self.duration = d / SPLASH_SPEED
        self.state = "RUNNING"

    def on_audio_unavailable(self) -> None:
        if self.state != "WAITING_AUDIO":
            return
        self.t_play_start = self._now()
        self.duration = self.fallback_seconds / SPLASH_SPEED
        self.state = "RUNNING"

    def set_ready(self) -> None:
        if not self.ready:
            self.ready = True
            self.ready_at = self._now()

    def step(self) -> float:
        now = self._now()
        if self.state == "WAITING_AUDIO":
            if (now - self.t0) >= self.audio_timeout:
                self.on_audio_unavailable()
            else:
                self.progress = 0.0
                return 0.0

        if self.state == "RUNNING":
            assert self.t_play_start is not None
            raw = (now - self.t_play_start) / max(1e-6, self.duration)
            if raw >= 1.0 - 1e-9:
                raw = 1.0
            self.progress = max(self.progress, min(1.0, max(0.0, raw)))
            if self.progress >= 1.0:
                self.progress = 1.0
                if self.reached_100_at is None:
                    self.reached_100_at = now
                if self.ready:
                    self.state = "FINISHING"
                    self.finishing_start = now
                else:
                    self.state = "HOLD"
                    self.hold_start = now
            return self.progress

        if self.state == "HOLD":
            self.progress = 1.0
            if self.ready or (self.hold_start is not None and (now - self.hold_start) >= self.hold_timeout):
                self.state = "FINISHING"
                self.finishing_start = now
            return 1.0

        self.progress = 1.0
        return 1.0


def parse_parent_line(line: str) -> tuple[str, str]:
    """Parse a stdin command from the parent process."""
    s = line.strip()
    if s == "READY":
        return ("READY", "")
    if s == "ABORT":
        return ("ABORT", "")
    if s.startswith("STATUS "):
        return ("STATUS", s[7:].strip())
    return ("IGNORE", "")


def _run_child() -> int:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    fallback_env = os.environ.get("BATREADER_SPLASH_FALLBACK")
    fallback_s = float(fallback_env) if fallback_env else FALLBACK_SECONDS
    debug_splash = os.environ.get("BATREADER_DEBUG_SPLASH") == "1"

    clock = SplashClock(fallback_seconds=fallback_s)
    msg_q: queue.Queue[tuple[str, object]] = queue.Queue()

    def _sound_worker() -> None:
        try:
            if fallback_env:
                msg_q.put(("AUDIO_UNAVAIL", None))
                return
            path = resolve_asset("assets", "sounds", "loading.mp3")
            if not path:
                msg_q.put(("AUDIO_UNAVAIL", None))
                return
            os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
            import pygame

            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.load(path)
            pygame.mixer.music.set_volume(SOUND_VOLUME)
            t_play = time.perf_counter()
            pygame.mixer.music.play(loops=0)
            msg_q.put(("AUDIO_OK", (t_play, LOADING_SECONDS)))
        except Exception as exc:
            logger.info("Splash child audio unavailable: %s", exc)
            msg_q.put(("AUDIO_UNAVAIL", None))

    def _stdin_worker() -> None:
        try:
            for raw in sys.stdin:
                cmd, arg = parse_parent_line(raw)
                if cmd != "IGNORE":
                    msg_q.put((cmd, arg))
            msg_q.put(("ABORT", "EOF"))
        except Exception:
            msg_q.put(("ABORT", "ERR"))

    threading.Thread(target=_stdin_worker, daemon=True, name="BATREADER-ChildStdin").start()

    win = tk.Tk()
    win.overrideredirect(True)
    try:
        win.attributes("-topmost", True)
    except tk.TclError:
        pass

    try:
        scale = max(1.0, win.winfo_fpixels("1i") / 96.0)
    except Exception:
        scale = 1.0
    w, h = int(round(720 * scale)), int(round(500 * scale))
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}")

    canvas = tk.Canvas(win, width=w, height=h, bg="#0d0e1c", highlightthickness=1, highlightbackground="#263354")
    canvas.pack(fill="both", expand=True)

    # Static background
    grad_1d = Image.new("RGB", (1, h))
    for y in range(h):
        f = y / max(1, h - 1)
        grad_1d.putpixel((0, y), (int(13 + 13 * f), int(14 + 12 * f), int(28 + 18 * f)))
    bg = grad_1d.resize((w, h), Image.Resampling.NEAREST)
    photos: list = []
    bg_photo = ImageTk.PhotoImage(bg, master=win)
    photos.append(bg_photo)
    canvas.create_image(0, 0, anchor="nw", image=bg_photo)

    # Logo + glow
    logo_cy = int(h * 0.36)
    logo_path = resolve_asset("assets", "icons", "logo.png")
    glow_frames: list[ImageTk.PhotoImage] = []
    glow_item = None
    if logo_path:
        try:
            logo = Image.open(logo_path).convert("RGBA")
            box = int(round(300 * scale))
            logo.thumbnail((box, box), Image.Resampling.LANCZOS)
            lw, lh = logo.size
            pad = int(round(40 * scale))
            gw, gh = lw + pad * 2, lh + pad * 2
            tint = Image.new("RGBA", (lw, lh), (0x00, 0xE5, 0xFF, 255))
            tint.putalpha(logo.split()[3])
            glow_base = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
            glow_base.paste(tint, (pad, pad))
            glow_base = glow_base.filter(ImageFilter.GaussianBlur(radius=max(4, int(26 * scale))))
            gx, gy = w // 2 - gw // 2, logo_cy - gh // 2
            bg_crop = bg.crop((gx, gy, gx + gw, gy + gh)).convert("RGBA")
            for i in range(10):
                a = 0.22 + (0.48 - 0.22) * (i / 9.0)
                gl = glow_base.copy()
                gl.putalpha(glow_base.split()[3].point(lambda p, f=a: int(p * f)))
                tk_g = ImageTk.PhotoImage(Image.alpha_composite(bg_crop, gl).convert("RGB"), master=win)
                glow_frames.append(tk_g)
                photos.append(tk_g)
            glow_item = canvas.create_image(w // 2, logo_cy, anchor="center", image=glow_frames[0])
            logo_photo = ImageTk.PhotoImage(logo, master=win)
            photos.append(logo_photo)
            canvas.create_image(w // 2, logo_cy, anchor="center", image=logo_photo)
        except Exception:
            canvas.create_text(w // 2, logo_cy, text=APP_DISPLAY_NAME, fill="#eaeaea", font=("Segoe UI", 46, "bold"))
    else:
        canvas.create_text(w // 2, logo_cy, text=APP_DISPLAY_NAME, fill="#eaeaea", font=("Segoe UI", 46, "bold"))

    canvas.create_text(w // 2, int(h * 0.67), text="  ".join(APP_DISPLAY_NAME), fill="#eaeaea", font=("Segoe UI", 22, "bold"))

    bw, bh = int(round(420 * scale)), max(4, int(round(8 * scale)))
    bx, by = (w - bw) // 2, int(h * 0.78)
    ss = 4
    trk_ss = Image.new("RGBA", (bw * ss, bh * ss), (0, 0, 0, 0))
    ImageDraw.Draw(trk_ss).rounded_rectangle([0, 0, bw * ss - 1, bh * ss - 1], radius=(bh * ss) // 2, fill=(0x26, 0x33, 0x54, 255))
    trk_photo = ImageTk.PhotoImage(trk_ss.resize((bw, bh), Image.Resampling.LANCZOS), master=win)
    photos.append(trk_photo)
    canvas.create_image(bx, by, anchor="nw", image=trk_photo)

    strip = build_gradient_strip(bw, bh)
    bar_item = canvas.create_image(bx, by, anchor="nw")
    bar_photo_ref: list = [None]

    last_pct = ["0%"]
    pct_item = canvas.create_text(bx + bw, by - int(round(14 * scale)), anchor="se", text="0%", fill="#9BE7FF", font=("Segoe UI", 10, "bold"))
    last_status = ["Starting..."]
    status_item = canvas.create_text(w // 2, by + bh + int(round(18 * scale)), anchor="n", text="Starting...", fill="#a0a0b0", font=("Segoe UI", 10))

    threading.Thread(target=_sound_worker, daemon=True, name="BATREADER-ChildAudio").start()
    win.update()
    t_start = time.perf_counter()
    first_frame_ms = (t_start - clock.t0) * 1000.0
    audio_len_s = 0.0
    fade_triggered = False
    fading_out = False
    frame_costs: list[float] = []

    def _tick() -> None:
        nonlocal audio_len_s, fade_triggered, fading_out
        t_f0 = time.perf_counter()
        while not msg_q.empty():
            cmd, arg = msg_q.get_nowait()
            if cmd == "AUDIO_OK":
                t_play, audio_len_s = arg  # type: ignore[misc]
                clock.on_audio_started(t_play, audio_len_s)
            elif cmd == "AUDIO_UNAVAIL":
                clock.on_audio_unavailable()
            elif cmd == "READY":
                clock.set_ready()
            elif cmd == "STATUS":
                txt = str(arg)
                if txt and txt != last_status[0]:
                    last_status[0] = txt
                    canvas.itemconfigure(status_item, text=txt)
            elif cmd == "ABORT":
                win.destroy()
                win.quit()
                return

        p = clock.step()
        if clock.music_fade_scheduled and not fade_triggered and clock.music_fade_at is not None and t_f0 >= clock.music_fade_at:
            fade_triggered = True
            try:
                import pygame
                if pygame.mixer.get_init():
                    pygame.mixer.music.fadeout(500)
            except Exception:
                pass

        if glow_frames and glow_item is not None:
            idx = int(round((math.sin((t_f0 - clock.t0) * 2.0 * math.pi * 0.8) * 0.5 + 0.5) * (len(glow_frames) - 1)))
            canvas.itemconfigure(glow_item, image=glow_frames[idx])

        fill_w = max(bh, int(round(p * bw))) if p > 0.0 else 0
        if debug_splash:
            print(f"SPLASH_FRAME t={(t_f0 - clock.t0)*1000:.1f}ms p={p:.4f} w={fill_w}", file=sys.stderr)
        if fill_w > 0:
            x_off = int(round(((t_f0 - clock.t0) * SCROLL_SPEED % 1.0) * bw))
            f_crop = strip.crop((x_off, 0, x_off + fill_w, bh)).convert("RGBA")
            mask = Image.new("L", (fill_w, bh), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, fill_w - 1, bh - 1], radius=bh // 2, fill=255)
            f_crop.putalpha(mask)
            comp = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
            comp.paste(f_crop, (0, 0), f_crop)
            new_p = ImageTk.PhotoImage(comp, master=win)
            canvas.itemconfigure(bar_item, image=new_p)
            bar_photo_ref[0] = new_p

        pct_str = f"{int(round(p * 100))}%"
        if pct_str != last_pct[0]:
            last_pct[0] = pct_str
            canvas.itemconfigure(pct_item, text=pct_str)
        if clock.state == "HOLD" and last_status[0] != "Almost ready...":
            last_status[0] = "Almost ready..."
            canvas.itemconfigure(status_item, text="Almost ready...")

        cost = (time.perf_counter() - t_f0) * 1000.0
        if len(frame_costs) < 60:
            frame_costs.append(cost)
            if len(frame_costs) == 60 and (sum(frame_costs) / 60.0) > 15.0:
                logger.warning("Splash child avg frame cost %.2f ms (>15 ms)", sum(frame_costs) / 60.0)

        if clock.state == "FINISHING" and not fading_out:
            fading_out = True
            try:
                import pygame
                if pygame.mixer.get_init():
                    pygame.mixer.music.fadeout(400)
            except Exception:
                pass
            win.after(50, lambda: _fade_out(time.perf_counter()))
            return

        win.after(16, _tick)

    def _fade_out(t_start: float) -> None:
        t = min(1.0, (time.perf_counter() - t_start) / 0.30)
        try:
            win.attributes("-alpha", 1.0 - t)
        except tk.TclError:
            t = 1.0
        if t < 1.0:
            win.after(16, lambda: _fade_out(t_start))
        else:
            exit_ms = (time.perf_counter() - clock.t0) * 1000.0
            r100 = ((clock.reached_100_at - clock.t0) * 1000.0) if clock.reached_100_at else 0.0
            rat = ((clock.ready_at - clock.t0) * 1000.0) if clock.ready_at else 0.0
            print(
                f"Splash child: audio_length={audio_len_s:.2f}s duration={clock.duration:.2f}s "
                f"first_frame={first_frame_ms:.1f}ms reached_100={r100:.1f}ms ready_at={rat:.1f}ms exit_at={exit_ms:.1f}ms",
                file=sys.stderr,
            )
            win.destroy()
            win.quit()

    win.after(16, _tick)
    win.mainloop()
    return 0


def main() -> int:
    try:
        return _run_child()
    except Exception as exc:
        print(f"Splash child error: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
