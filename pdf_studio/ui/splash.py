"""Fast-loading, time-based startup splash screen for BATREADER."""

from __future__ import annotations

import logging
import math
import os
import sys
import time
import tkinter as tk
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageTk

logger = logging.getLogger("pdf_studio.splash")

APP_DISPLAY_NAME = "BATREADER"
MIN_SPLASH_SECONDS = 2.6
GRADIENT_STOPS = ["#00E5FF", "#2979FF", "#7C4DFF", "#00F0C8", "#00E5FF"]
SCROLL_SPEED = 0.25
SHEEN_WIDTH_FRAC = 0.18
SHEEN_PERIOD_S = 1.6
SHEEN_ALPHA = 0.30
GLOW_TINT = "#00E5FF"

_FALLBACK_ASSETS = {
    ("assets", "icons", "logo.png"): r"D:\WORKSTATION\PDF READER\Code\pdf_studio\assets\icons\logo.png",
    ("assets", "sounds", "loading.mp3"): r"D:\WORKSTATION\PDF READER\Code\pdf_studio\assets\sounds\loading.mp3",
    ("assets", "sounds", "bat_sound.mp3"): r"D:\WORKSTATION\PDF READER\Code\pdf_studio\assets\sounds\bat_sound.mp3",
}


def resolve_asset(*parts: str) -> Optional[str]:
    """Resolve an asset path relative to project root, _MEIPASS, or known fallback."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [os.path.join(base, *parts)]
    if hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(getattr(sys, "_MEIPASS"), *parts))
    fb = _FALLBACK_ASSETS.get(tuple(parts))
    if fb:
        candidates.append(fb)
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def rgb_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
    lr = _srgb_to_linear(r / 255.0)
    lg = _srgb_to_linear(g / 255.0)
    lb = _srgb_to_linear(b / 255.0)
    l = 0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb
    m = 0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb
    s = 0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb
    l_ = math.copysign(abs(l) ** (1.0 / 3.0), l)
    m_ = math.copysign(abs(m) ** (1.0 / 3.0), m)
    s_ = math.copysign(abs(s) ** (1.0 / 3.0), s)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def oklab_to_rgb(L: float, a: float, b: float) -> tuple[int, int, int]:
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l = l_ * l_ * l_
    m = m_ * m_ * m_
    s = s_ * s_ * s_
    lr = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    lg = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    lb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return (
        int(round(_linear_to_srgb(lr) * 255.0)),
        int(round(_linear_to_srgb(lg) * 255.0)),
        int(round(_linear_to_srgb(lb) * 255.0)),
    )


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    s = h.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def build_gradient_strip(
    width: int, height: int, saturation: float = 0.85, value: float = 1.0
) -> Image.Image:
    """Build a seamless 2*width RGB Vegapunk palette strip interpolated in OKLab."""
    w = max(2, int(width))
    h = max(1, int(height))
    stops_lab = [rgb_to_oklab(*_hex_to_rgb(c)) for c in GRADIENT_STOPS]
    n_seg = len(stops_lab) - 1
    row_bytes = bytearray(w * 3)
    for x in range(w):
        u = (x / max(1, w - 1)) * n_seg
        idx = min(n_seg - 1, int(u))
        t = u - idx
        L0, a0, b0 = stops_lab[idx]
        L1, a1, b1 = stops_lab[idx + 1]
        r, g, b = oklab_to_rgb(L0 + (L1 - L0) * t, a0 + (a1 - a0) * t, b0 + (b1 - b0) * t)
        row_bytes[x * 3 : x * 3 + 3] = bytes((r, g, b))
    row_img = Image.frombytes("RGB", (w, 1), bytes(row_bytes))
    rgb = row_img.resize((w, h), Image.Resampling.NEAREST)
    strip = Image.new("RGB", (w * 2, h))
    strip.paste(rgb, (0, 0))
    strip.paste(rgb, (w, 0))
    return strip


def eased_progress(
    shown: float, target: float, elapsed: float, min_seconds: float, dt: float
) -> float:
    """Pure monotonic progress easing toward min(target, elapsed/min_seconds)."""
    target_c = max(0.0, min(1.0, float(target)))
    if min_seconds <= 0:
        cap = target_c
    else:
        cap = min(target_c, max(0.0, float(elapsed) / float(min_seconds)))
    if cap <= shown:
        return min(1.0, max(0.0, shown))
    if dt <= 0:
        return shown
    alpha = 1.0 - math.exp(-6.0 * dt)
    nxt = shown + (cap - shown) * alpha
    if target_c >= 1.0 and elapsed >= min_seconds and (1.0 - nxt) < 0.004:
        return 1.0
    return min(cap, max(shown, nxt))


class Splash:
    """Borderless, centered, time-animated splash window with rainbow progress bar."""

    def __init__(self, master: Optional[tk.Misc] = None, state: Optional[dict] = None) -> None:
        self._owns_root = master is None
        self.win: tk.Misc = tk.Tk() if master is None else tk.Toplevel(master)
        self.win.overrideredirect(True)
        try:
            self.win.attributes("-topmost", True)
        except tk.TclError:
            pass

        try:
            scale = max(1.0, self.win.winfo_fpixels("1i") / 96.0)
        except Exception:
            scale = 1.0
        self._scale = scale
        self._w = int(round(720 * scale))
        self._h = int(round(500 * scale))

        if state and state.get("geometry"):
            self.win.geometry(state["geometry"])
        else:
            sw = self.win.winfo_screenwidth()
            sh = self.win.winfo_screenheight()
            x = max(0, (sw - self._w) // 2)
            y = max(0, (sh - self._h) // 2)
            self.win.geometry(f"{self._w}x{self._h}+{x}+{y}")

        self._t0: float = state["t0"] if state else time.perf_counter()
        self._last_tick: float = time.perf_counter()
        self._shown: float = float(state["shown"]) if state else 0.0
        self._hue: float = float(state["hue"]) if state else 0.0
        self._target: float = float(state["target"]) if state else 0.0
        self._status_text: str = str(state["text"]) if state else "Starting..."
        self._closed: bool = False
        self._finishing: bool = False
        self._on_done: Optional[Callable[[], None]] = None
        self._after_id: Optional[str] = None
        self._photos: list = []
        self._frame_costs_ms: list[float] = []
        self._perf_warned: bool = False

        if not state:
            try:
                self.win.attributes("-alpha", 0.0)
            except tk.TclError:
                pass

        self.canvas = tk.Canvas(
            self.win,
            width=self._w,
            height=self._h,
            bg="#0d0e1c",
            highlightthickness=1,
            highlightbackground="#263354",
        )
        self.canvas.pack(fill="both", expand=True)

        self._build_static_assets()
        self._build_bar_assets()

        if not state:
            self._fade_in(time.perf_counter())

        self._after_id = self.win.after(33, self._tick)

    def _fade_in(self, t_start: float) -> None:
        if self._closed:
            return
        try:
            t = min(1.0, (time.perf_counter() - t_start) / 0.25)
            self.win.attributes("-alpha", t)
            if t < 1.0:
                self.win.after(16, lambda: self._fade_in(t_start))
        except tk.TclError:
            pass

    def _build_static_assets(self) -> None:
        w, h, sc = self._w, self._h, self._scale
        # Vertical gradient #0d0e1c -> #1a1a2e + soft radial vignette
        grad_1d = Image.new("RGB", (1, h))
        for y in range(h):
            f = y / max(1, h - 1)
            r = int(round(0x0D + (0x1A - 0x0D) * f))
            g = int(round(0x0E + (0x1A - 0x0E) * f))
            b = int(round(0x1C + (0x2E - 0x1C) * f))
            grad_1d.putpixel((0, y), (r, g, b))
        bg = grad_1d.resize((w, h), Image.Resampling.NEAREST)

        vig = Image.new("L", (w, h), 90)
        vd = ImageDraw.Draw(vig)
        vd.ellipse([int(w * 0.08), int(h * 0.08), int(w * 0.92), int(h * 0.92)], fill=255)
        vig = vig.filter(ImageFilter.GaussianBlur(radius=max(8, int(40 * sc))))
        dark = Image.new("RGB", (w, h), (8, 9, 18))
        bg = Image.composite(bg, dark, vig)

        self._bg_photo = ImageTk.PhotoImage(bg, master=self.win)
        self._photos.append(self._bg_photo)
        self.canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)

        # Logo + breathing glow frames
        logo_cy = int(h * 0.36)
        logo_path = resolve_asset("assets", "icons", "logo.png")
        self._glow_frames: list[ImageTk.PhotoImage] = []
        self._glow_item = None
        if logo_path:
            try:
                logo = Image.open(logo_path).convert("RGBA")
                box = int(round(300 * sc))
                logo.thumbnail((box, box), Image.Resampling.LANCZOS)
                lw, lh = logo.size
                pad = int(round(40 * sc))
                gw, gh = lw + pad * 2, lh + pad * 2
                alpha_ch = logo.split()[3]
                glow_base = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
                tint = Image.new("RGBA", (lw, lh), (0xE9, 0x45, 0x60, 255))
                tint.putalpha(alpha_ch)
                glow_base.paste(tint, (pad, pad))
                glow_base = glow_base.filter(ImageFilter.GaussianBlur(radius=max(4, int(26 * sc))))
                gx, gy = w // 2 - gw // 2, logo_cy - gh // 2
                bg_crop = bg.crop((gx, gy, gx + gw, gy + gh)).convert("RGBA")
                for i in range(10):
                    a = 0.22 + (0.48 - 0.22) * (i / 9.0)
                    ga = glow_base.split()[3].point(lambda p, f=a: int(p * f))
                    g_layer = glow_base.copy()
                    g_layer.putalpha(ga)
                    comp = Image.alpha_composite(bg_crop, g_layer).convert("RGB")
                    tk_g = ImageTk.PhotoImage(comp, master=self.win)
                    self._glow_frames.append(tk_g)
                    self._photos.append(tk_g)
                self._glow_item = self.canvas.create_image(
                    w // 2, logo_cy, anchor="center", image=self._glow_frames[0]
                )
                self._logo_photo = ImageTk.PhotoImage(logo, master=self.win)
                self._photos.append(self._logo_photo)
                self.canvas.create_image(w // 2, logo_cy, anchor="center", image=self._logo_photo)
            except Exception as exc:
                logger.info("Splash logo load failed: %s", exc)
                self._draw_fallback_logo(w // 2, logo_cy)
        else:
            self._draw_fallback_logo(w // 2, logo_cy)

        # Title
        title_y = int(h * 0.67)
        spaced = "  ".join(APP_DISPLAY_NAME)
        font_sz = int(round(22))
        title_font = None
        for fam in ("Segoe UI Semibold", "Segoe UI", "TkDefaultFont"):
            try:
                title_font = (fam, font_sz, "bold")
                self.canvas.create_text(
                    w // 2, title_y, text=spaced, fill="#eaeaea", font=title_font
                )
                break
            except tk.TclError:
                continue

        # Percent & status text
        self._bar_w = int(round(420 * sc))
        self._bar_h = max(4, int(round(8 * sc)))
        self._bar_x = (w - self._bar_w) // 2
        self._bar_y = int(h * 0.78)

        self._last_pct_str = "0%"
        self._pct_item = self.canvas.create_text(
            self._bar_x + self._bar_w,
            self._bar_y - int(round(14 * sc)),
            anchor="se",
            text=self._last_pct_str,
            fill="#eaeaea",
            font=("Segoe UI", 10, "bold"),
        )
        self._last_status_str = self._status_text
        self._status_item = self.canvas.create_text(
            w // 2,
            self._bar_y + self._bar_h + int(round(18 * sc)),
            anchor="n",
            text=self._last_status_str,
            fill="#a0a0b0",
            font=("Segoe UI", 10),
        )

    def _draw_fallback_logo(self, cx: int, cy: int) -> None:
        self.canvas.create_text(
            cx, cy, text=APP_DISPLAY_NAME, fill="#eaeaea", font=("Segoe UI", 46, "bold")
        )

    def _build_bar_assets(self) -> None:
        bw, bh = self._bar_w, self._bar_h
        # 4x supersampled track
        ss = 4
        track_ss = Image.new("RGBA", (bw * ss, bh * ss), (0, 0, 0, 0))
        td = ImageDraw.Draw(track_ss)
        td.rounded_rectangle(
            [0, 0, bw * ss - 1, bh * ss - 1],
            radius=(bh * ss) // 2,
            fill=(0x26, 0x33, 0x54, 255),
            outline=(0x2C, 0x3A, 0x5E, 255),
            width=ss,
        )
        track = track_ss.resize((bw, bh), Image.Resampling.LANCZOS)
        self._track_photo = ImageTk.PhotoImage(track, master=self.win)
        self._photos.append(self._track_photo)
        self.canvas.create_image(self._bar_x, self._bar_y, anchor="nw", image=self._track_photo)

        self._strip = build_gradient_strip(bw, bh)
        self._glow_pad = bh
        self._glow_h = bh * 3
        glow_src = Image.new("RGBA", (bw * 2, self._glow_h), (0, 0, 0, 0))
        glow_src.paste(self._strip.convert("RGBA"), (0, bh))
        self._glow_strip = glow_src.filter(ImageFilter.GaussianBlur(radius=max(2, int(round(10 * self._scale)))))
        # Multiply glow alpha by 0.55
        ga = self._glow_strip.split()[3].point(lambda p: int(p * 0.55))
        self._glow_strip.putalpha(ga)

        self._bar_photo: Optional[ImageTk.PhotoImage] = None
        self._bar_item = self.canvas.create_image(
            self._bar_x, self._bar_y - self._glow_pad, anchor="nw"
        )

    def _render_bar(self) -> None:
        bw, bh = self._bar_w, self._bar_h
        comp = Image.new("RGBA", (bw, self._glow_h), (0, 0, 0, 0))
        if self._shown > 0.0:
            fill_w = max(bh, int(round(self._shown * bw)))
            x_off = int(round((self._hue % 1.0) * bw))
            # Glow crop
            g_crop = self._glow_strip.crop((x_off, 0, x_off + fill_w, self._glow_h))
            comp.paste(g_crop, (0, 0), g_crop)
            # Rounded fill mask
            mask = Image.new("L", (fill_w, bh), 0)
            md = ImageDraw.Draw(mask)
            md.rounded_rectangle([0, 0, fill_w - 1, bh - 1], radius=bh // 2, fill=255)
            f_crop = self._strip.crop((x_off, 0, x_off + fill_w, bh)).convert("RGBA")
            f_crop.putalpha(mask)
            comp.paste(f_crop, (0, self._glow_pad), f_crop)

        new_photo = ImageTk.PhotoImage(comp, master=self.win)
        self.canvas.itemconfigure(self._bar_item, image=new_photo)
        self._bar_photo = new_photo

    def set_target(self, p: float, text: str = "") -> None:
        clamped = max(0.0, min(1.0, float(p)))
        if clamped > self._target:
            self._target = clamped
        if text:
            self._status_text = text

    def pump(self, full: bool = True) -> None:
        if self._closed:
            return
        try:
            if full:
                self.win.update()
            else:
                self.win.update_idletasks()
        except tk.TclError:
            pass

    def snapshot(self) -> dict:
        geom = ""
        try:
            geom = self.win.geometry()
        except tk.TclError:
            pass
        return {
            "t0": self._t0,
            "shown": self._shown,
            "hue": self._hue,
            "target": self._target,
            "text": self._status_text,
            "geometry": geom,
        }

    def _tick(self) -> None:
        if self._closed:
            return
        try:
            if not self.win.winfo_exists():
                self._closed = True
                return
            t_frame0 = time.perf_counter()
            dt = max(0.0, t_frame0 - self._last_tick)
            self._last_tick = t_frame0
            elapsed = t_frame0 - self._t0

            self._shown = eased_progress(self._shown, self._target, elapsed, MIN_SPLASH_SECONDS, dt)
            self._hue = (self._hue + 0.35 * dt) % 1.0

            if self._glow_frames and self._glow_item is not None:
                idx = int(round((math.sin(elapsed * 2.0 * math.pi * 0.8) * 0.5 + 0.5) * (len(self._glow_frames) - 1)))
                self.canvas.itemconfigure(self._glow_item, image=self._glow_frames[idx])

            self._render_bar()

            pct_str = f"{int(round(self._shown * 100))}%"
            if pct_str != self._last_pct_str:
                self._last_pct_str = pct_str
                self.canvas.itemconfigure(self._pct_item, text=pct_str)
            if self._status_text != self._last_status_str:
                self._last_status_str = self._status_text
                self.canvas.itemconfigure(self._status_item, text=self._status_text)

            cost_ms = (time.perf_counter() - t_frame0) * 1000.0
            if len(self._frame_costs_ms) < 60:
                self._frame_costs_ms.append(cost_ms)
                if len(self._frame_costs_ms) == 60 and not self._perf_warned:
                    avg_ms = sum(self._frame_costs_ms) / 60.0
                    if avg_ms > 15.0:
                        self._perf_warned = True
                        logger.warning("Splash average frame cost %.2f ms (>15 ms)", avg_ms)

            if self._finishing and self._shown >= 1.0:
                self._finishing = False
                self._after_id = self.win.after(250, lambda: self._fade_out(time.perf_counter()))
                return

            self._after_id = self.win.after(33, self._tick)
        except Exception as exc:
            logger.debug("Splash tick stopped: %s", exc)
            self._closed = True

    def finish(self, on_done: Optional[Callable[[], None]] = None) -> None:
        self._on_done = on_done
        self._target = 1.0
        self._finishing = True

    def _fade_out(self, t_start: float) -> None:
        if self._closed:
            return
        try:
            t = min(1.0, (time.perf_counter() - t_start) / 0.30)
            try:
                self.win.attributes("-alpha", 1.0 - t)
            except tk.TclError:
                t = 1.0
            if t < 1.0:
                self.win.after(16, lambda: self._fade_out(t_start))
            else:
                cb = self._on_done
                self.close()
                if cb is not None:
                    cb()
        except Exception:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._after_id is not None:
            try:
                self.win.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            self.win.attributes("-topmost", False)
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
        self._photos.clear()
        self._glow_frames.clear()
        self._bar_photo = None


def render_frame_image(progress: float, hue_phase: float = 0.0, width: int = 720, height: int = 500) -> Image.Image:
    """Render a standalone splash frame to an RGB PIL Image without creating a Tk window."""
    bg = Image.new("RGB", (width, height), (0x12, 0x13, 0x24))
    bw, bh = 420, 8
    bx, by = (width - bw) // 2, int(height * 0.78)
    d = ImageDraw.Draw(bg)
    d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=bh // 2, fill=(0x26, 0x33, 0x54))
    p = max(0.0, min(1.0, float(progress)))
    if p > 0.0:
        fill_w = max(bh, int(round(p * bw)))
        strip = build_gradient_strip(bw, bh)
        x_off = int(round((hue_phase % 1.0) * bw))
        f_crop = strip.crop((x_off, 0, x_off + fill_w, bh))
        mask = Image.new("L", (fill_w, bh), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, fill_w - 1, bh - 1], radius=bh // 2, fill=255)
        bg.paste(f_crop, (bx, by), mask)
    return bg


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    args = ap.parse_args()
    os.makedirs(args.frames, exist_ok=True)
    for pct in (0, 25, 50, 75, 100):
        out = os.path.join(args.frames, f"splash_{pct}.png")
        render_frame_image(pct / 100.0, hue_phase=pct / 100.0).save(out)
        print(out)
