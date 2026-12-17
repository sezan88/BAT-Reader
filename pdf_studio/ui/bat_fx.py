"""Separate-process bat swarm overlay effect on PDF open (Windows)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import math
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageTk

logger = logging.getLogger("pdf_studio.bat_fx")

DURATION_S = 0.60
WATCHDOG_S = 0.65
MIN_BATS = 24
MAX_BATS = 56
FLAP_HZ = 20.0
FLAP_FRAMES = 8
VP_X_FRAC = 0.50
VP_Y_FRAC = 0.64
BAT_COLOR = (7, 7, 12, 255)
RIM_COLOR = (42, 74, 102, 204)
# Almost-black transparent color key so antialiased sprite edges blend cleanly on both white and dark pages
KEY_COLOR = "#010103"
BAT_VOLUME = 0.9
STALE_PLAY_S = 0.5


def _setup_helper_logger() -> logging.Logger:
    log_dir = os.path.join(os.path.expanduser("~"), ".pdf_studio")
    try:
        os.makedirs(log_dir, exist_ok=True)
    except Exception:
        pass
    log_path = os.path.join(log_dir, "bat_fx_helper.log")
    lg = logging.getLogger("pdf_studio.bat_fx.helper")
    lg.setLevel(logging.INFO)
    if not lg.handlers:
        try:
            h = RotatingFileHandler(log_path, maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            lg.addHandler(h)
        except Exception:
            pass
    return lg

SIZE_BUCKETS = (56, 96, 150, 230)
TILT_ANGLES = (-20, -10, 0, 10, 20)

_PLAY_RE = re.compile(
    r"^PLAY (\d{10,}) (-?\d{1,5}) (-?\d{1,5}) (\d{1,5}) (\d{1,5}) (\d{1,10})$"
)


def parse_bat_command(line: str) -> Tuple[str, Optional[Tuple[int, int, int, int, int, int]]]:
    """Parse untrusted stdin command for the bat-fx helper."""
    s = line.strip()
    if s == "QUIT":
        return ("QUIT", None)
    m = _PLAY_RE.match(s)
    if m:
        epoch_ms, x, y, w, h, seed = (int(g) for g in m.groups())
        w = max(200, min(8000, w))
        h = max(200, min(8000, h))
        return ("PLAY", (epoch_ms, x, y, w, h, seed))
    return ("IGNORE", None)


def make_bat_specs(w: int, h: int, seed: int) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    count = max(MIN_BATS, min(MAX_BATS, int((w * h) / 28000)))
    r_max = math.hypot(w, h) * 0.78
    specs: List[Dict[str, Any]] = []
    for _ in range(count):
        layer_r = rng.random()
        layer = 0 if layer_r < 0.40 else (1 if layer_r < 0.80 else 2)
        angle = math.radians(rng.uniform(-172.0, -8.0))
        delay = rng.uniform(0.0, 0.16)
        life = rng.uniform(0.34, 0.44)
        phase = rng.uniform(0.0, FLAP_FRAMES)
        wobble_amp = rng.uniform(8.0, 26.0)
        wobble_f = rng.uniform(5.0, 10.0)
        wobble_ph = rng.uniform(0.0, math.tau)
        specs.append(
            {
                "w": w,
                "h": h,
                "angle": angle,
                "layer": layer,
                "delay": delay,
                "life": life,
                "r_max": r_max * (0.75 + 0.15 * layer),
                "phase": phase,
                "wobble_amp": wobble_amp,
                "wobble_f": wobble_f,
                "wobble_ph": wobble_ph,
            }
        )
    return specs


def bat_state(spec: Dict[str, Any], t: float) -> Tuple[float, float, int, int, int, bool]:
    """Pure function: (x, y, size_bucket, flap_frame, tilt_bucket, visible)."""
    delay = spec["delay"]
    life = spec["life"]
    if t < delay or t > delay + life or t >= 0.58:
        return (0.0, 0.0, 0, 0, 2, False)

    u = max(0.0, min(1.0, (t - delay) / max(1e-6, life)))
    r = spec["r_max"] * (u ** 1.7)
    ang = spec["angle"]
    vp_x = spec["w"] * VP_X_FRAC
    vp_y = spec["h"] * VP_Y_FRAC

    wob = spec["wobble_amp"] * math.sin(math.tau * spec["wobble_f"] * t + spec["wobble_ph"]) * u
    nx, ny = -math.sin(ang), math.cos(ang)
    x = vp_x + r * math.cos(ang) + wob * nx
    y = vp_y + r * math.sin(ang) + wob * ny

    layer = spec["layer"]
    raw_bucket = int(min(3, layer + int(u * (2.2 if layer == 2 else 1.5))))
    flap_frame = int(t * FLAP_HZ + spec["phase"]) % FLAP_FRAMES
    wob_vel = math.cos(math.tau * spec["wobble_f"] * t + spec["wobble_ph"])
    tilt_bucket = 4 if wob_vel > 0.5 else (3 if wob_vel > 0.15 else (0 if wob_vel < -0.5 else (1 if wob_vel < -0.15 else 2)))
    return (x, y, raw_bucket, flap_frame, tilt_bucket, True)


def _draw_bat_pil(span_px: int, flap_idx: int, tilt_deg: int) -> Image.Image:
    ss = 4
    w = max(16, int(span_px * ss))
    h = max(12, int(span_px * 0.65 * ss))
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx, cy = w * 0.5, h * 0.52
    wing_phase = math.sin((flap_idx / FLAP_FRAMES) * math.tau)
    tip_y = cy - wing_phase * h * 0.34
    mid_y = cy - wing_phase * h * 0.22

    # Scalloped wings (left & right)
    pts = [
        (cx - w * 0.06, cy - h * 0.04),
        (cx - w * 0.24, mid_y),
        (cx - w * 0.46, tip_y),
        (cx - w * 0.34, cy + h * 0.14),
        (cx - w * 0.22, cy + h * 0.08),
        (cx - w * 0.12, cy + h * 0.16),
        (cx, cy + h * 0.12),
        (cx + w * 0.12, cy + h * 0.16),
        (cx + w * 0.22, cy + h * 0.08),
        (cx + w * 0.34, cy + h * 0.14),
        (cx + w * 0.46, tip_y),
        (cx + w * 0.24, mid_y),
        (cx + w * 0.06, cy - h * 0.04),
    ]
    d.polygon(pts, fill=BAT_COLOR, outline=RIM_COLOR, width=max(2, int(1.5 * ss)))
    # Body + head + ears
    bw, bh = w * 0.06, h * 0.16
    d.ellipse([cx - bw, cy - bh, cx + bw, cy + bh], fill=BAT_COLOR, outline=RIM_COLOR, width=ss)
    hr = w * 0.045
    hy = cy - bh * 0.9
    d.ellipse([cx - hr, hy - hr, cx + hr, hy + hr], fill=BAT_COLOR)
    d.polygon([(cx - hr * 0.8, hy - hr * 0.5), (cx - hr * 0.4, hy - hr * 1.9), (cx - hr * 0.1, hy - hr * 0.7)], fill=BAT_COLOR)
    d.polygon([(cx + hr * 0.8, hy - hr * 0.5), (cx + hr * 0.4, hy - hr * 1.9), (cx + hr * 0.1, hy - hr * 0.7)], fill=BAT_COLOR)

    if tilt_deg != 0:
        im = im.rotate(tilt_deg, resample=Image.Resampling.BICUBIC, expand=True)
    tw = max(8, im.width // ss)
    th = max(6, im.height // ss)
    return im.resize((tw, th), Image.Resampling.LANCZOS)


def render_contact_sheets(out_dir: str) -> List[str]:
    os.makedirs(out_dir, exist_ok=True)
    w, h = 640, 400
    specs = make_bat_specs(w, h, seed=42)
    sprites = {(bi, fi, ti): _draw_bat_pil(span // 2, fi, deg) for bi, span in enumerate(SIZE_BUCKETS) for fi in range(FLAP_FRAMES) for ti, deg in enumerate(TILT_ANGLES)}
    out_paths: List[str] = []
    for name, bg_col in (("white", (255, 255, 255)), ("dark", (26, 26, 46)), ("grey", (128, 128, 128))):
        sheet = Image.new("RGB", (w * 4, h * 2), bg_col)
        for idx, t in enumerate((0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6)):
            frame = Image.new("RGBA", (w, h), bg_col + (255,))
            for sp in specs:
                x, y, sb, ff, tb, vis = bat_state(sp, t)
                if vis:
                    spr = sprites[(sb, ff, tb)]
                    frame.paste(spr, (int(x - spr.width // 2), int(y - spr.height // 2)), spr)
            sheet.paste(frame.convert("RGB"), ((idx % 4) * w, (idx // 4) * h))
        p = os.path.join(out_dir, f"bat_sheet_{name}.png")
        sheet.save(p)
        out_paths.append(p)
    return out_paths


class BatFXHost:
    """Parent-side controller that spawns and triggers the separate-process bat overlay."""

    def __init__(self, settings_getter=None) -> None:
        self._settings_getter = settings_getter
        self._disabled = (
            sys.platform != "win32" or os.environ.get("BATREADER_NO_BATFX") == "1"
        )
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._pending_play: Optional[Tuple[float, int, int, int, int]] = None
        self._last_play_ts: float = 0.0
        self._last_restart_ts: float = 0.0
        self._restarts: int = 0
        self._stderr_fh = None

    def _helper_executable(self) -> str:
        if getattr(sys, "frozen", False):
            return sys.argv[0]
        exe_dir = os.path.dirname(sys.executable)
        pyw = os.path.join(exe_dir, "pythonw.exe")
        if os.path.basename(sys.executable).lower() == "python.exe" and os.path.isfile(pyw):
            return pyw
        return sys.executable

    def start(self) -> None:
        if self._disabled or self._proc is not None:
            return
        try:
            main_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
            entry = sys.argv[0] if getattr(sys, "frozen", False) else main_py
            exe = self._helper_executable()
            cmd = [exe, entry, "--bat-fx"] if not getattr(sys, "frozen", False) else [exe, "--bat-fx"]
            log_dir = os.path.join(os.path.expanduser("~"), ".pdf_studio")
            os.makedirs(log_dir, exist_ok=True)
            self._stderr_fh = open(os.path.join(log_dir, "bat_fx_parent.log"), "a", encoding="utf-8")
            self._ready_event.clear()
            kw: Dict[str, Any] = {}
            if sys.platform == "win32":
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr_fh,
                text=True,
                encoding="utf-8",
                bufsize=1,
                close_fds=True,
                **kw,
            )
            logger.info("BatFX helper started pid=%s exe=%s", self._proc.pid, exe)
            threading.Thread(target=self._read_stdout, args=(self._proc,), daemon=True, name="BatFX-Stdout").start()
        except Exception as exc:
            logger.warning("BatFXHost start failed: %s", exc, exc_info=True)
            self._disabled = True

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        try:
            if proc.stdout is None:
                return
            for line in proc.stdout:
                if line.strip() == "READY":
                    self._ready_event.set()
                    logger.info("BatFX helper READY")
                    pend = self._pending_play
                    self._pending_play = None
                    if pend is not None:
                        ts, x, y, w, h = pend
                        if (time.monotonic() - ts) <= 0.40:
                            self._send_play(x, y, w, h)
        except Exception:
            pass

    def _send_play(self, x: int, y: int, w: int, h: int) -> None:
        with self._proc_lock:
            if self._proc is None or self._proc.stdin is None:
                return
            self._last_play_ts = time.monotonic()
            epoch_ms = int(time.time() * 1000)
            seed = random.randint(1, 999999999)
            try:
                self._proc.stdin.write(f"PLAY {epoch_ms} {x} {y} {w} {h} {seed}\n")
                self._proc.stdin.flush()
                logger.info("BatFX PLAY sent (%dx%d+%d+%d)", w, h, x, y)
            except (BrokenPipeError, OSError) as exc:
                logger.warning("BatFXHost pipe broken: %s", exc)
                self._proc = None

    def play(self, root: tk.Misc) -> None:
        if self._disabled:
            logger.info("BatFX play skipped: disabled")
            return
        if self._settings_getter is not None:
            try:
                if not self._settings_getter().get("bat_fx_enabled", True):
                    logger.info("BatFX play skipped: setting disabled")
                    return
            except Exception:
                pass
        now = time.monotonic()
        if now - self._last_play_ts < 1.5:
            logger.info("BatFX play skipped: rate-limited")
            return
        try:
            st = root.state()
            if st not in ("normal", "zoomed") or not root.winfo_viewable():
                logger.info("BatFX play skipped: state=%s", st)
                return
            x = int(root.winfo_rootx())
            y = int(root.winfo_rooty())
            w = int(root.winfo_width())
            h = int(root.winfo_height())
        except Exception as exc:
            logger.info("BatFX play skipped: geometry error (%s)", exc)
            return
        if self._proc is None or self._proc.poll() is not None:
            if now - self._last_restart_ts < 30.0 and self._restarts >= 1:
                logger.info("BatFX play skipped: helper dead (restart cooldown)")
                return
            self._last_restart_ts = now
            self._restarts += 1
            self._proc = None
            self.start()
            if self._proc is None:
                return
        if not self._ready_event.is_set():
            self._pending_play = (now, x, y, w, h)
            logger.info("BatFX play queued: helper not ready yet")
            return
        self._send_play(x, y, w, h)

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._stderr_fh is not None:
            try:
                self._stderr_fh.close()
            except Exception:
                pass
            self._stderr_fh = None


def _run_helper() -> int:
    if sys.platform != "win32":
        return 0
    hlog = _setup_helper_logger()
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    root = tk.Tk()
    root.withdraw()
    overlay = tk.Toplevel(root)
    overlay.withdraw()
    overlay.overrideredirect(True)
    try:
        overlay.attributes("-topmost", True)
        overlay.attributes("-transparentcolor", KEY_COLOR)
    except tk.TclError:
        pass

    try:
        scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
    except Exception:
        scale = 1.0

    canvas = tk.Canvas(overlay, bg=KEY_COLOR, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    sprites: Dict[Tuple[int, int, int], ImageTk.PhotoImage] = {}
    for bi, span in enumerate(SIZE_BUCKETS):
        for fi in range(FLAP_FRAMES):
            for ti, deg in enumerate(TILT_ANGLES):
                pil = _draw_bat_pil(int(round(span * scale)), fi, deg)
                sprites[(bi, fi, ti)] = ImageTk.PhotoImage(pil, master=overlay)

    sound = None
    audio_len = DURATION_S
    if os.environ.get("BATREADER_BATFX_TEST") != "1":
        try:
            from ui.splash import resolve_asset

            path = resolve_asset("assets", "sounds", "bat_sound.mp3")
            if path:
                os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
                import pygame

                if not pygame.mixer.get_init():
                    pygame.mixer.init()
                sound = pygame.mixer.Sound(path)
                sound.set_volume(BAT_VOLUME)
                audio_len = float(sound.get_length())
        except Exception as exc:
            hlog.info("BatFX sound unavailable: %s", exc)
            sound = None

    cmd_q: queue.Queue[Tuple[str, Any]] = queue.Queue()

    def _stdin_reader() -> None:
        try:
            stream = sys.stdin if sys.stdin is not None else os.fdopen(0, "r", encoding="utf-8", errors="replace")
            for line in stream:
                cmd, args = parse_bat_command(line)
                if cmd != "IGNORE":
                    cmd_q.put((cmd, args))
            cmd_q.put(("QUIT", None))
        except Exception:
            cmd_q.put(("QUIT", None))

    threading.Thread(target=_stdin_reader, daemon=True, name="BatFX-Stdin").start()

    # Apply WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW to top-level HWND
    try:
        import ctypes

        overlay.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(overlay.winfo_id()) or overlay.winfo_id()
        GWL_EXSTYLE = -20
        ex = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex_new = ex | 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_new)
        hlog.info("BatFX overlay hwnd=%s ex_style=0x%x", hwnd, ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
    except Exception as exc:
        hlog.info("BatFX ex_style setup skipped: %s", exc)

    if sys.stdout is not None:
        try:
            sys.stdout.write("READY\n")
            sys.stdout.flush()
        except Exception:
            pass

    playing = [False]
    bat_items: List[int] = []

    def _poll() -> None:
        while not cmd_q.empty():
            cmd, args = cmd_q.get_nowait()
            if cmd == "QUIT":
                root.destroy()
                return
            if cmd == "PLAY" and not playing[0]:
                epoch_ms, x, y, w, h, seed = args
                if (time.time() * 1000.0 - epoch_ms) / 1000.0 > STALE_PLAY_S:
                    continue
                _start_play(x, y, w, h, seed)
        root.after(50, _poll)

    def _start_play(x: int, y: int, w: int, h: int, seed: int) -> None:
        playing[0] = True
        overlay.geometry(f"{w}x{h}+{x}+{y}")
        overlay.deiconify()
        overlay.update_idletasks()
        try:
            overlay.attributes("-topmost", True)
            overlay.lift()
        except tk.TclError:
            pass
        specs = make_bat_specs(w, h, seed)
        while len(bat_items) < len(specs):
            bat_items.append(canvas.create_image(0, 0, anchor="center", state="hidden"))
        if sound is not None:
            try:
                import pygame

                ch = pygame.mixer.find_channel(True)
                if ch is not None:
                    ch.play(sound)
                    hlog.info("BatFX sound playing busy=%s len=%.3fs", ch.get_busy(), audio_len)
                else:
                    sound.play()
            except Exception as exc:
                hlog.info("BatFX sound play error: %s", exc)
        t0 = time.perf_counter()
        eff_dur = min(DURATION_S, audio_len)
        costs: List[float] = []

        def _frame() -> None:
            now = time.perf_counter()
            t = now - t0
            if t >= eff_dur or t >= WATCHDOG_S:
                for it in bat_items:
                    canvas.itemconfigure(it, state="hidden")
                overlay.withdraw()
                playing[0] = False
                avg_ms = sum(costs) / max(1, len(costs))
                print(
                    f"BatFX: frames={len(costs)} avg_ms={avg_ms:.2f} duration={t:.2f} sound={'ok' if sound else 'none'}",
                    file=sys.stderr,
                )
                return
            for idx, sp in enumerate(specs):
                bx, by, sb, ff, tb, vis = bat_state(sp, t)
                it = bat_items[idx]
                if vis:
                    canvas.coords(it, bx, by)
                    canvas.itemconfigure(it, image=sprites[(sb, ff, tb)], state="normal")
                else:
                    canvas.itemconfigure(it, state="hidden")
            costs.append((time.perf_counter() - now) * 1000.0)
            root.after(8, _frame)

        root.after(0, _frame)

    root.after(50, _poll)
    root.mainloop()
    return 0


def main() -> int:
    try:
        return _run_helper()
    except Exception as exc:
        print(f"BatFX helper error: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--frames")
    known, _ = ap.parse_known_args()
    if known.frames:
        for p in render_contact_sheets(known.frames):
            print(p)
        raise SystemExit(0)
    raise SystemExit(main())
