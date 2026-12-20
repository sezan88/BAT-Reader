"""Crisp supersampled line icons for PDF Studio dark UI, cached as CTkImage."""

from __future__ import annotations

from typing import Dict, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw

ICON_PRIMARY = "#e8eaf2"
ICON_RESTING = "#9aa0b8"
ICON_DISABLED = "#4a5068"

ICON_COLORS: Dict[str, str] = {
    "open": "#64b5f6",
    "save": "#4dd0e1",
    "undo": "#90a4ae",
    "redo": "#90a4ae",
    "search": "#81d4fa",
    "zoom_out": "#81d4fa",
    "zoom_in": "#81d4fa",
    "split": "#b39ddb",
    "focus": "#b39ddb",
    "present": "#b39ddb",
    "settings": "#b0bec5",
    "pointer": "#e8eaf2",
    "select": "#90caf9",
    "highlighter": "#ffe066",
    "pen": "#ff6b81",
    "eraser": "#80cbc4",
    "text": "#a5d6a7",
    "sticky": "#a5d6a7",
    "shape": "#ce93d8",
    "image": "#7986cb",
    "tts": "#ffd54f",
    "prev": "#b0bec5",
    "next": "#b0bec5",
    "thumbs": "#b0bec5",
    "trash": "#e94560",
    "close": "#9aa0b8",
    "home": "#64b5f6",
    "cloud": "#4fc3f7",
    "mode_dark": "#ffd54f",
    "mode_sepia": "#ffb74d",
    "mode_light": "#ffe066",
}

_ICON_CACHE: Dict[Tuple[str, int, str, str], ctk.CTkImage] = {}


def _hex_to_rgba(hex_col: str) -> Tuple[int, int, int, int]:
    c = hex_col.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255)


def _draw_icon_pil(name: str, size: int, fg_hex: str) -> Image.Image:
    # 2x supersampling for crisp 1.5px anti-aliased strokes
    s = size * 2
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    col = _hex_to_rgba(fg_hex)
    w = max(2, int(round(1.5 * 2)))
    p = s * 0.18
    q = s - p
    cx, cy = s * 0.5, s * 0.5

    if name == "open":
        d.polygon([(p, p + s * 0.1), (cx - s * 0.06, p + s * 0.1), (cx + s * 0.02, p + s * 0.22), (q, p + s * 0.22), (q, q), (p, q)], outline=col, width=w)
    elif name == "save":
        d.rectangle([p, p, q, q], outline=col, width=w)
        d.rectangle([p + s * 0.12, p, q - s * 0.16, p + s * 0.24], outline=col, width=w)
        d.rectangle([p + s * 0.14, cy + s * 0.06, q - s * 0.14, q], outline=col, width=w)
    elif name == "undo":
        d.arc([p, p + s * 0.12, q, q + s * 0.12], start=200, end=350, fill=col, width=w)
        d.line([(p + s * 0.04, cy - s * 0.04), (p + s * 0.04, p + s * 0.14)], fill=col, width=w)
        d.line([(p + s * 0.04, cy - s * 0.04), (p + s * 0.22, cy - s * 0.04)], fill=col, width=w)
    elif name == "redo":
        d.arc([p, p + s * 0.12, q, q + s * 0.12], start=190, end=340, fill=col, width=w)
        d.line([(q - s * 0.04, cy - s * 0.04), (q - s * 0.04, p + s * 0.14)], fill=col, width=w)
        d.line([(q - s * 0.04, cy - s * 0.04), (q - s * 0.22, cy - s * 0.04)], fill=col, width=w)
    elif name == "search":
        r = s * 0.24
        d.ellipse([cx - r - s * 0.06, cy - r - s * 0.06, cx + r - s * 0.06, cy + r - s * 0.06], outline=col, width=w)
        d.line([(cx + s * 0.10, cy + s * 0.10), (q, q)], fill=col, width=w)
    elif name == "zoom_out":
        d.line([(p + s * 0.06, cy), (q - s * 0.06, cy)], fill=col, width=w)
    elif name == "zoom_in":
        d.line([(p + s * 0.06, cy), (q - s * 0.06, cy)], fill=col, width=w)
        d.line([(cx, p + s * 0.06), (cx, q - s * 0.06)], fill=col, width=w)
    elif name == "split":
        d.rectangle([p, p, q, q], outline=col, width=w)
        d.line([(cx, p), (cx, q)], fill=col, width=w)
    elif name == "focus":
        l = s * 0.20
        for sx, sy, dx, dy in [(p, p, 1, 1), (q, p, -1, 1), (p, q, 1, -1), (q, q, -1, -1)]:
            d.line([(sx, sy), (sx + dx * l, sy)], fill=col, width=w)
            d.line([(sx, sy), (sx, sy + dy * l)], fill=col, width=w)
    elif name == "present":
        d.polygon([(p + s * 0.1, p), (q - s * 0.04, cy), (p + s * 0.1, q)], outline=col, width=w)
    elif name == "settings":
        d.ellipse([cx - s * 0.14, cy - s * 0.14, cx + s * 0.14, cy + s * 0.14], outline=col, width=w)
        d.ellipse([p + s * 0.06, p + s * 0.06, q - s * 0.06, q - s * 0.06], outline=col, width=w)
    elif name == "pointer":
        d.polygon([(p + s * 0.08, p), (p + s * 0.08, q - s * 0.08), (cx - s * 0.04, cy + s * 0.08), (q - s * 0.06, cy + s * 0.04)], outline=col, width=w)
    elif name == "select":
        d.line([(cx - s * 0.12, p), (cx + s * 0.12, p)], fill=col, width=w)
        d.line([(cx, p), (cx, q)], fill=col, width=w)
        d.line([(cx - s * 0.12, q), (cx + s * 0.12, q)], fill=col, width=w)
    elif name == "highlighter":
        d.line([(p + s * 0.08, q - s * 0.08), (q - s * 0.08, p + s * 0.08)], fill=col, width=w + 2)
        d.line([(p, q), (cx, q)], fill=col, width=w)
    elif name == "pen":
        d.line([(p + s * 0.06, q - s * 0.06), (q - s * 0.06, p + s * 0.06)], fill=col, width=w)
        d.polygon([(p, q), (p + s * 0.14, q - s * 0.04), (p + s * 0.04, q - s * 0.14)], fill=col)
    elif name == "eraser":
        # Tilted two-tone eraser block with solid tip, crisp outline, and surface baseline
        tip = [
            (p + s * 0.04, cy + s * 0.06),
            (cx - s * 0.02, cy - s * 0.08),
            (cx + s * 0.14, q - s * 0.22),
            (cx - s * 0.04, q - s * 0.06),
        ]
        body = [
            (p + s * 0.04, cy + s * 0.06),
            (cx + s * 0.08, p + s * 0.06),
            (q - s * 0.04, cy - s * 0.06),
            (cx - s * 0.04, q - s * 0.06),
        ]
        d.polygon(tip, fill=col)
        d.polygon(body, outline=col, width=w)
        d.line([(cx - s * 0.02, cy - s * 0.08), (cx + s * 0.14, q - s * 0.22)], fill=col, width=w)
        d.line([(p + s * 0.02, q - s * 0.04), (q - s * 0.02, q - s * 0.04)], fill=col, width=w)
    elif name == "text":
        d.line([(p + s * 0.04, p + s * 0.06), (q - s * 0.04, p + s * 0.06)], fill=col, width=w)
        d.line([(cx, p + s * 0.06), (cx, q - s * 0.04)], fill=col, width=w)
    elif name == "sticky":
        d.rectangle([p, p, q, q], outline=col, width=w)
        d.line([(p + s * 0.12, cy - s * 0.06), (q - s * 0.12, cy - s * 0.06)], fill=col, width=w)
        d.line([(p + s * 0.12, cy + s * 0.10), (cx + s * 0.08, cy + s * 0.10)], fill=col, width=w)
    elif name == "shape":
        d.rectangle([p, p + s * 0.14, cx + s * 0.06, q], outline=col, width=w)
        d.ellipse([cx - s * 0.06, p, q, cy + s * 0.12], outline=col, width=w)
    elif name == "image":
        d.rectangle([p, p + s * 0.06, q, q - s * 0.06], outline=col, width=w)
        d.line([(p + s * 0.06, q - s * 0.14), (cx - s * 0.08, cy), (cx + s * 0.04, cy + s * 0.1), (q - s * 0.08, cy - s * 0.06)], fill=col, width=w)
    elif name == "tts":
        d.polygon([(p, cy - s * 0.1), (cx - s * 0.08, cy - s * 0.1), (cx + s * 0.08, p + s * 0.06), (cx + s * 0.08, q - s * 0.06), (cx - s * 0.08, cy + s * 0.1), (p, cy + s * 0.1)], outline=col, width=w)
        d.arc([cx + s * 0.06, cy - s * 0.16, q, cy + s * 0.16], start=-60, end=60, fill=col, width=w)
    elif name == "prev":
        d.line([(cx + s * 0.12, p + s * 0.04), (cx - s * 0.12, cy), (cx + s * 0.12, q - s * 0.04)], fill=col, width=w)
    elif name == "next":
        d.line([(cx - s * 0.12, p + s * 0.04), (cx + s * 0.12, cy), (cx - s * 0.12, q - s * 0.04)], fill=col, width=w)
    elif name == "thumbs":
        d.rectangle([p, p, cx - s * 0.04, cy - s * 0.04], outline=col, width=w)
        d.rectangle([cx + s * 0.04, p, q, cy - s * 0.04], outline=col, width=w)
        d.rectangle([p, cy + s * 0.04, cx - s * 0.04, q], outline=col, width=w)
        d.rectangle([cx + s * 0.04, cy + s * 0.04, q, q], outline=col, width=w)
    elif name == "trash":
        d.line([(p, p + s * 0.12), (q, p + s * 0.12)], fill=col, width=w)
        d.rectangle([p + s * 0.08, p + s * 0.12, q - s * 0.08, q], outline=col, width=w)
    elif name == "close":
        d.line([(p + s * 0.06, p + s * 0.06), (q - s * 0.06, q - s * 0.06)], fill=col, width=w)
        d.line([(q - s * 0.06, p + s * 0.06), (p + s * 0.06, q - s * 0.06)], fill=col, width=w)
    elif name == "home":
        d.polygon([(cx, p), (q, cy), (q - s * 0.1, cy), (q - s * 0.1, q), (p + s * 0.1, q), (p + s * 0.1, cy), (p, cy)], outline=col, width=w)
    elif name == "cloud":
        d.arc([p, cy - s * 0.16, q, q], start=180, end=360, fill=col, width=w)
        d.line([(p + s * 0.08, q - s * 0.04), (q - s * 0.08, q - s * 0.04)], fill=col, width=w)
    elif name == "mode_dark":
        d.pieslice([p, p, q, q], start=45, end=315, fill=col)
        d.ellipse([cx - s * 0.02, p + s * 0.04, q + s * 0.08, q - s * 0.04], fill=(0, 0, 0, 0))
    elif name == "mode_sepia":
        d.rectangle([p + s * 0.04, p, q - s * 0.04, q], outline=col, width=w)
        d.line([(p + s * 0.14, cy - s * 0.1), (q - s * 0.14, cy - s * 0.1)], fill=col, width=w)
        d.line([(p + s * 0.14, cy + s * 0.1), (q - s * 0.14, cy + s * 0.1)], fill=col, width=w)
    elif name == "mode_light":
        r = s * 0.18
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=col, width=w)
        for dx, dy in [(0, -1), (0, 1), (-1, 0), (1, 0)]:
            d.line([(cx + dx * s * 0.26, cy + dy * s * 0.26), (cx + dx * s * 0.36, cy + dy * s * 0.36)], fill=col, width=w)
    else:
        d.ellipse([p, p, q, q], outline=col, width=w)

    return img.resize((size, size), Image.Resampling.LANCZOS)


def get_icon(
    name: str,
    size: int = 18,
    fg_hex: str | None = None,
    state: str = "normal",
) -> ctk.CTkImage:
    """Return a cached CTkImage for the requested icon name, size, state, and hex color."""
    resolved_hex = (
        ICON_DISABLED
        if state == "disabled"
        else (fg_hex if fg_hex is not None else ICON_COLORS.get(name, ICON_PRIMARY))
    )
    key = (name, size, state, resolved_hex.lower())
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    img = None
    if name in ("eraser", "pen", "highlighter", "split", "image", "sticky"):
        try:
            from ui.assets import resolve_asset

            asset_path = resolve_asset("assets", "icons", f"{name}.png")
            if asset_path is not None:
                loaded = Image.open(asset_path).convert("RGBA")
                img = loaded.resize((size, size), Image.Resampling.LANCZOS)
                if state == "disabled":
                    r, g, b, a = img.split()
                    a = a.point(lambda px: int(px * 0.45))
                    img = Image.merge("RGBA", (r, g, b, a))
        except Exception:
            img = None
    if img is None:
        img = _draw_icon_pil(name, size, resolved_hex)
    ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
    _ICON_CACHE[key] = ctk_img
    return ctk_img
