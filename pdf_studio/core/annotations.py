"""Annotation data models, hit-testing, Bezier smoothing, and serialization."""

from __future__ import annotations

import base64
import copy
import io
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image


MAX_ANNOTATIONS = 5000
MAX_PEN_POINTS = 20000
MAX_TEXT_CHARS = 20000
MAX_RECTS_PER_HIGHLIGHT = 2000
MAX_TOTAL_IMAGE_BYTES = 30 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_PAYLOAD_BYTES = 48 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

HIGHLIGHT_COLORS: Dict[str, str] = {
    "Yellow": "#FFFF99",
    "Green": "#CCFFCC",
    "Light Blue": "#CCF2FF",
    "Red": "#FFCCCC",
    "Orange": "#FFE5CC",
}

FONT_FAMILIES: List[str] = [
    "Inter",
    "Arial",
    "Times New Roman",
    "Courier New",
    "Verdana",
]


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")
MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB
SUPPORTED_IMAGE_FORMATS = {"PNG", "JPEG", "WEBP", "BMP", "GIF", "TIFF"}


def hex_to_rgb_float(hex_color: str) -> Tuple[float, float, float]:
    """Convert #RRGGBB hex string to normalized (r, g, b) floats in [0, 1]."""
    if not isinstance(hex_color, str) or not _HEX_RE.match(hex_color.strip()):
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    h = hex_color.strip().lstrip("#")
    return (
        int(h[0:2], 16) / 255.0,
        int(h[2:4], 16) / 255.0,
        int(h[4:6], 16) / 255.0,
    )


def hex_to_rgba_int(hex_color: str, alpha_float: float = 1.0) -> Tuple[int, int, int, int]:
    """Convert #RRGGBB and float opacity [0, 1] into (R, G, B, A) ints."""
    if not isinstance(hex_color, str) or not _HEX_RE.match(hex_color.strip()):
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    if not isinstance(alpha_float, (int, float)) or not math.isfinite(alpha_float) or not (0.0 <= alpha_float <= 1.0):
        raise ValueError(f"Alpha must be a finite float in [0.0, 1.0], got {alpha_float!r}")
    h = hex_color.strip().lstrip("#")
    a = max(0, min(255, int(round(alpha_float * 255))))
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


def smooth_bezier_points(
    points: List[Tuple[float, float]],
    steps_per_segment: int = 6,
) -> List[Tuple[float, float]]:
    """Interpolate raw polyline points using Catmull-Rom spline for smooth curves."""
    if not isinstance(steps_per_segment, int) or steps_per_segment <= 0:
        raise ValueError(f"steps_per_segment must be a positive integer, got {steps_per_segment!r}")
    steps_per_segment = min(steps_per_segment, 32)
    if len(points) == 0:
        return []
    if len(points) == 1:
        return [points[0]]
    if len(points) == 2:
        return [points[0], points[1]]

    pts = [points[0]] + list(points) + [points[-1]]
    smoothed: List[Tuple[float, float]] = [points[0]]

    for i in range(1, len(pts) - 2):
        p0 = pts[i - 1]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[i + 2]

        for step in range(1, steps_per_segment + 1):
            t = step / steps_per_segment
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3
            )
            smoothed.append((x, y))

    return smoothed


def _point_to_segment_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx = x2 - x1
    dy = y2 - y1
    if dx == 0 and dy == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


@dataclass
class HighlightAnnot:
    """Transparent highlight rectangle(s) over a PDF page."""

    page: int
    rects: List[Tuple[float, float, float, float]]
    color: str = "#FFFF99"
    opacity: float = 0.20
    id: str = field(default_factory=_new_id)
    kind: str = "highlight"

    def contains_point(self, px: float, py: float, tolerance: float = 4.0) -> bool:
        for x0, y0, x1, y1 in self.rects:
            lx0, lx1 = min(x0, x1) - tolerance, max(x0, x1) + tolerance
            ly0, ly1 = min(y0, y1) - tolerance, max(y0, y1) + tolerance
            if lx0 <= px <= lx1 and ly0 <= py <= ly1:
                return True
        return False

    def bounding_box(self) -> Tuple[float, float, float, float]:
        if not self.rects:
            return (0.0, 0.0, 0.0, 0.0)
        xs = [v for r in self.rects for v in (r[0], r[2])]
        ys = [v for r in self.rects for v in (r[1], r[3])]
        return (min(xs), min(ys), max(xs), max(ys))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "rects": [list(r) for r in self.rects],
            "color": self.color,
            "opacity": self.opacity,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HighlightAnnot":
        raw_op = data.get("opacity", 0.20)
        if isinstance(raw_op, bool):
            op = 0.20
        else:
            try:
                op = float(raw_op)
                if not math.isfinite(op):
                    op = 0.20
                else:
                    op = max(0.05, min(1.0, op))
            except (TypeError, ValueError):
                op = 0.20
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            rects=[tuple(map(float, r)) for r in data.get("rects", [])],
            color=str(data.get("color", "#FFFF99")),
            opacity=op,
        )


@dataclass
class PenStrokeAnnot:
    """Freehand Bezier pen stroke in PDF coordinates."""

    page: int
    points: List[Tuple[float, float]]
    color: str = "#e94560"
    width: float = 2.5
    id: str = field(default_factory=_new_id)
    kind: str = "pen"

    def contains_point(self, px: float, py: float, tolerance: float = 6.0) -> bool:
        eff_tol = tolerance + self.width * 0.5
        if not self.points:
            return False
        if len(self.points) == 1:
            return math.hypot(px - self.points[0][0], py - self.points[0][1]) <= eff_tol
        for i in range(len(self.points) - 1):
            x1, y1 = self.points[i]
            x2, y2 = self.points[i + 1]
            if _point_to_segment_dist(px, py, x1, y1, x2, y2) <= eff_tol:
                return True
        return False

    def bounding_box(self) -> Tuple[float, float, float, float]:
        if not self.points:
            return (0.0, 0.0, 0.0, 0.0)
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        pad = self.width
        return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "points": [list(p) for p in self.points],
            "color": self.color,
            "width": self.width,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PenStrokeAnnot":
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            points=[(float(p[0]), float(p[1])) for p in data.get("points", [])],
            color=str(data.get("color", "#e94560")),
            width=float(data.get("width", 2.5)),
        )


@dataclass
class TextBoxAnnot:
    """Draggable, styled text box annotation on a PDF page."""

    page: int
    x: float
    y: float
    text: str = ""
    width: float = 180.0
    height: float = 40.0
    font_family: str = "Inter"
    font_size: int = 13
    color: str = "#e94560"
    bold: bool = False
    italic: bool = False
    underline: bool = False
    id: str = field(default_factory=_new_id)
    kind: str = "text"

    def contains_point(self, px: float, py: float, tolerance: float = 4.0) -> bool:
        return (
            self.x - tolerance <= px <= self.x + self.width + tolerance
            and self.y - tolerance <= py <= self.y + self.height + tolerance
        )

    def bounding_box(self) -> Tuple[float, float, float, float]:
        return (self.x, self.y, self.x + self.width, self.y + self.height)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "text": self.text,
            "font_family": self.font_family,
            "font_size": self.font_size,
            "color": self.color,
            "bold": self.bold,
            "italic": self.italic,
            "underline": self.underline,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TextBoxAnnot":
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            x=float(data["x"]),
            y=float(data["y"]),
            width=float(data.get("width", 180.0)),
            height=float(data.get("height", 40.0)),
            text=str(data.get("text", "")),
            font_family=str(data.get("font_family", "Inter")),
            font_size=int(data.get("font_size", 13)),
            color=str(data.get("color", "#e94560")),
            bold=bool(data.get("bold", False)),
            italic=bool(data.get("italic", False)),
            underline=bool(data.get("underline", False)),
        )


@dataclass
class ImageAnnot:
    """Inserted image overlay (draggable & proportionally resizable)."""

    page: int
    x: float
    y: float
    width: float
    height: float
    image_bytes: bytes
    visible: bool = True
    id: str = field(default_factory=_new_id)
    kind: str = "image"

    def contains_point(self, px: float, py: float, tolerance: float = 4.0) -> bool:
        return (
            self.x - tolerance <= px <= self.x + self.width + tolerance
            and self.y - tolerance <= py <= self.y + self.height + tolerance
        )

    def bounding_box(self) -> Tuple[float, float, float, float]:
        return (self.x, self.y, self.x + self.width, self.y + self.height)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "image_b64": base64.b64encode(self.image_bytes).decode("ascii"),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ImageAnnot":
        b64_raw = data.get("image_b64")
        if not isinstance(b64_raw, str) or not b64_raw.strip():
            raise ValueError("Missing or empty image_b64 payload.")
        if len(b64_raw) > (MAX_IMAGE_BYTES * 4) // 3 + 8:
            raise ValueError("Image payload too large.")
        try:
            raw_bytes = base64.b64decode(b64_raw.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError(f"Invalid Base64 image data: {exc}") from exc

        if not raw_bytes or len(raw_bytes) > MAX_IMAGE_BYTES:
            raise ValueError(
                f"Image payload size ({len(raw_bytes)} bytes) is empty or exceeds {MAX_IMAGE_BYTES} bytes."
            )

        try:
            with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                fmt = (pil_img.format or "").upper()
                pil_img.verify()
            with Image.open(io.BytesIO(raw_bytes)) as pil_img2:
                pw, ph = pil_img2.size
                if pw <= 0 or ph <= 0 or pw * ph > MAX_IMAGE_PIXELS:
                    raise ValueError(f"Image pixel count exceeds limit ({pw}x{ph}).")
            if fmt and fmt not in SUPPORTED_IMAGE_FORMATS:
                raise ValueError(f"Unsupported image format: {fmt}")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"Corrupted or unsupported image payload: {exc}") from exc

        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            x=float(data["x"]),
            y=float(data["y"]),
            width=float(data["width"]),
            height=float(data["height"]),
            image_bytes=raw_bytes,
            visible=bool(data.get("visible", True)),
        )


@dataclass
class StickyNoteAnnot:
    """Collapsible yellow sticky note annotation."""

    page: int
    x: float
    y: float
    text: str = ""
    collapsed: bool = False
    width: float = 170.0
    height: float = 120.0
    color: str = "#FFF59D"
    id: str = field(default_factory=_new_id)
    kind: str = "sticky"

    ICON_SIZE: float = 24.0

    def contains_point(self, px: float, py: float, tolerance: float = 4.0) -> bool:
        w = self.ICON_SIZE if self.collapsed else self.width
        h = self.ICON_SIZE if self.collapsed else self.height
        return (
            self.x - tolerance <= px <= self.x + w + tolerance
            and self.y - tolerance <= py <= self.y + h + tolerance
        )

    def bounding_box(self) -> Tuple[float, float, float, float]:
        w = self.ICON_SIZE if self.collapsed else self.width
        h = self.ICON_SIZE if self.collapsed else self.height
        return (self.x, self.y, self.x + w, self.y + h)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "x": self.x,
            "y": self.y,
            "text": self.text,
            "collapsed": self.collapsed,
            "width": self.width,
            "height": self.height,
            "color": self.color,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StickyNoteAnnot":
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            x=float(data["x"]),
            y=float(data["y"]),
            text=str(data.get("text", "")),
            collapsed=bool(data.get("collapsed", False)),
            width=float(data.get("width", 170.0)),
            height=float(data.get("height", 120.0)),
            color=str(data.get("color", "#FFF59D")),
        )


@dataclass
class ShapeAnnot:
    """Vector shape annotation: rect, ellipse, arrow, or line."""

    page: int
    shape_type: str  # "rect", "ellipse", "arrow", "line"
    x0: float
    y0: float
    x1: float
    y1: float
    border_color: str = "#e94560"
    fill_color: str = ""
    fill_opacity: float = 0.25
    stroke_width: float = 2.0
    id: str = field(default_factory=_new_id)
    kind: str = "shape"

    def contains_point(self, px: float, py: float, tolerance: float = 6.0) -> bool:
        eff_tol = tolerance + self.stroke_width * 0.5
        if self.shape_type in ("line", "arrow"):
            return _point_to_segment_dist(px, py, self.x0, self.y0, self.x1, self.y1) <= eff_tol

        lx0, lx1 = min(self.x0, self.x1), max(self.x0, self.x1)
        ly0, ly1 = min(self.y0, self.y1), max(self.y0, self.y1)

        if self.shape_type == "ellipse":
            rx = (lx1 - lx0) * 0.5
            ry = (ly1 - ly0) * 0.5
            cx = (lx0 + lx1) * 0.5
            cy = (ly0 + ly1) * 0.5
            if rx <= 1e-6 or ry <= 1e-6:
                return _point_to_segment_dist(px, py, lx0, ly0, lx1, ly1) <= eff_tol
            outer = ((px - cx) / (rx + eff_tol)) ** 2 + ((py - cy) / (ry + eff_tol)) ** 2
            if outer > 1.0:
                return False
            if self.fill_color and self.fill_opacity > 0.05:
                return True
            if rx <= eff_tol or ry <= eff_tol:
                return True
            inner = ((px - cx) / (rx - eff_tol)) ** 2 + ((py - cy) / (ry - eff_tol)) ** 2
            return inner >= 1.0

        if self.fill_color and self.fill_opacity > 0.05:
            return (lx0 - eff_tol <= px <= lx1 + eff_tol) and (ly0 - eff_tol <= py <= ly1 + eff_tol)

        # Edge hit-test for unfilled rect/ellipse
        on_left = abs(px - lx0) <= eff_tol and ly0 - eff_tol <= py <= ly1 + eff_tol
        on_right = abs(px - lx1) <= eff_tol and ly0 - eff_tol <= py <= ly1 + eff_tol
        on_top = abs(py - ly0) <= eff_tol and lx0 - eff_tol <= px <= lx1 + eff_tol
        on_bottom = abs(py - ly1) <= eff_tol and lx0 - eff_tol <= px <= lx1 + eff_tol
        return on_left or on_right or on_top or on_bottom

    def bounding_box(self) -> Tuple[float, float, float, float]:
        return (
            min(self.x0, self.x1),
            min(self.y0, self.y1),
            max(self.x0, self.x1),
            max(self.y0, self.y1),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "shape_type": self.shape_type,
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
            "border_color": self.border_color,
            "fill_color": self.fill_color,
            "fill_opacity": self.fill_opacity,
            "stroke_width": self.stroke_width,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ShapeAnnot":
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            shape_type=str(data.get("shape_type", "rect")),
            x0=float(data["x0"]),
            y0=float(data["y0"]),
            x1=float(data["x1"]),
            y1=float(data["y1"]),
            border_color=str(data.get("border_color", "#e94560")),
            fill_color=str(data.get("fill_color", "")),
            fill_opacity=float(data.get("fill_opacity", 0.25)),
            stroke_width=float(data.get("stroke_width", 2.0)),
        )


AnyAnnotation = (
    HighlightAnnot | PenStrokeAnnot | TextBoxAnnot | ImageAnnot | StickyNoteAnnot | ShapeAnnot
)

_KIND_MAP = {
    "highlight": HighlightAnnot,
    "pen": PenStrokeAnnot,
    "text": TextBoxAnnot,
    "image": ImageAnnot,
    "sticky": StickyNoteAnnot,
    "shape": ShapeAnnot,
}


def annotation_from_dict(data: Dict[str, Any]) -> AnyAnnotation:
    kind = data.get("kind", "")
    cls = _KIND_MAP.get(kind)
    if cls is None:
        raise ValueError(f"Unknown annotation kind: {kind!r}")
    return cls.from_dict(data)


def validate_annotation(annot: AnyAnnotation) -> None:
    """Validate annotation fields, finiteness, and resource bounds."""
    if not isinstance(annot.id, str) or not annot.id or len(annot.id) > 64:
        raise ValueError(f"Invalid annotation id: {annot.id!r}")
    if not isinstance(annot.page, int) or isinstance(annot.page, bool) or not (0 <= annot.page <= 1_000_000):
        raise ValueError(f"Invalid page index: {annot.page!r}")

    def _chk_num(val: float, name: str, lo: float = -1e6, hi: float = 1e6) -> None:
        if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or not (lo <= val <= hi):
            raise ValueError(f"Invalid {name}: {val!r}")

    if isinstance(annot, HighlightAnnot):
        if not annot.rects or len(annot.rects) > MAX_RECTS_PER_HIGHLIGHT:
            raise ValueError("Invalid highlight rect count.")
        for r in annot.rects:
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                raise ValueError("Highlight rect must have 4 elements.")
            for v in r:
                _chk_num(v, "rect_coord")
        _chk_num(annot.opacity, "opacity", 0.0, 1.0)
        if not _HEX_COLOR_RE.match(annot.color):
            raise ValueError(f"Invalid highlight color: {annot.color!r}")
    elif isinstance(annot, PenStrokeAnnot):
        if len(annot.points) < 2 or len(annot.points) > MAX_PEN_POINTS:
            raise ValueError("Invalid pen point count.")
        for pt in annot.points:
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise ValueError("Pen point must be a 2-tuple.")
            _chk_num(pt[0], "point_x")
            _chk_num(pt[1], "point_y")
        _chk_num(annot.width, "pen_width", 0.1, 100.0)
        if not _HEX_COLOR_RE.match(annot.color):
            raise ValueError(f"Invalid pen color: {annot.color!r}")
    elif isinstance(annot, TextBoxAnnot):
        _chk_num(annot.x, "x")
        _chk_num(annot.y, "y")
        _chk_num(annot.width, "width", 1e-6, 1e5)
        _chk_num(annot.height, "height", 1e-6, 1e5)
        _chk_num(annot.font_size, "font_size", 4.0, 200.0)
        if not isinstance(annot.text, str) or len(annot.text) > MAX_TEXT_CHARS:
            raise ValueError("TextBox text exceeds limit.")
        if not _HEX_COLOR_RE.match(annot.color):
            raise ValueError(f"Invalid textbox color: {annot.color!r}")
    elif isinstance(annot, ImageAnnot):
        _chk_num(annot.x, "x")
        _chk_num(annot.y, "y")
        _chk_num(annot.width, "width", 1e-6, 1e5)
        _chk_num(annot.height, "height", 1e-6, 1e5)
    elif isinstance(annot, StickyNoteAnnot):
        _chk_num(annot.x, "x")
        _chk_num(annot.y, "y")
        if not isinstance(annot.text, str) or len(annot.text) > MAX_TEXT_CHARS:
            raise ValueError("StickyNote text exceeds limit.")
    elif isinstance(annot, ShapeAnnot):
        if annot.shape_type not in {"rect", "ellipse", "line", "arrow"}:
            raise ValueError(f"Invalid shape_type: {annot.shape_type!r}")
        _chk_num(annot.x0, "x0")
        _chk_num(annot.y0, "y0")
        _chk_num(annot.x1, "x1")
        _chk_num(annot.y1, "y1")
        _chk_num(annot.stroke_width, "stroke_width", 0.1, 100.0)
        _chk_num(annot.fill_opacity, "fill_opacity", 0.0, 1.0)
        if not _HEX_COLOR_RE.match(annot.border_color):
            raise ValueError(f"Invalid border_color: {annot.border_color!r}")
        if annot.fill_color and not _HEX_COLOR_RE.match(annot.fill_color):
            raise ValueError(f"Invalid fill_color: {annot.fill_color!r}")


class AnnotationManager:
    """Manages per-page annotations, hit-testing, snapshots, and page remapping."""

    def __init__(self) -> None:
        self._pages: Dict[int, List[AnyAnnotation]] = {}
        self.dirty: bool = False
        self.last_load_result: Dict[str, Any] = {
            "loaded": 0,
            "rejected": 0,
            "errors": [],
            "rejected_records": [],
        }

    def get_page_annotations(self, page_num: int) -> List[AnyAnnotation]:
        return list(self._pages.get(page_num, []))

    def all_annotations(self) -> List[AnyAnnotation]:
        items: List[AnyAnnotation] = []
        for page_num in sorted(self._pages):
            items.extend(self._pages[page_num])
        return items

    def add(self, annot: AnyAnnotation) -> None:
        if isinstance(annot, ImageAnnot):
            if len(annot.image_bytes) > MAX_IMAGE_BYTES:
                raise ValueError("Image is larger than 8 MB.")
            total = sum(
                len(a.image_bytes)
                for a in self.all_annotations()
                if isinstance(a, ImageAnnot)
            )
            if total + len(annot.image_bytes) > MAX_TOTAL_IMAGE_BYTES:
                raise ValueError("Total images in this document would exceed 30 MB.")
        if not isinstance(annot.page, int) or annot.page < 0:
            raise ValueError(f"Invalid annotation page index: {annot.page!r}")
        if not isinstance(annot.id, str) or not annot.id.strip():
            raise ValueError("Annotation must have a non-empty string ID.")
        if self.get_by_id(annot.id) is not None:
            raise ValueError(f"Duplicate annotation ID: {annot.id!r}")
        # Validate usable finite coordinates
        bbox = annot.bounding_box()
        if any(not math.isfinite(v) for v in bbox):
            raise ValueError(f"Annotation {annot.id!r} has non-finite coordinates.")
        self._pages.setdefault(annot.page, []).append(annot)
        self.dirty = True

    def get_by_id(self, annot_id: str) -> Optional[AnyAnnotation]:
        for annots in self._pages.values():
            for a in annots:
                if a.id == annot_id:
                    return a
        return None

    def remove_by_id(self, annot_id: str) -> Optional[AnyAnnotation]:
        for page_num, annots in list(self._pages.items()):
            for idx, a in enumerate(annots):
                if a.id == annot_id:
                    removed = annots.pop(idx)
                    if not annots:
                        del self._pages[page_num]
                    self.dirty = True
                    return removed
        return None

    def erase_at(self, page_num: int, px: float, py: float, radius: float = 8.0) -> List[AnyAnnotation]:
        """Remove or split annotations on page_num intersecting (px, py) within radius."""
        annots = self._pages.get(page_num, [])
        if not annots:
            return []
        kept: List[AnyAnnotation] = []
        removed: List[AnyAnnotation] = []
        changed = False

        for a in annots:
            if isinstance(a, PenStrokeAnnot):
                eff_r = radius + a.width * 0.5
                if not a.contains_point(px, py, tolerance=radius):
                    kept.append(a)
                    continue
                # Subdivide sparse segments without exponential Bezier multiplication
                dense_pts: List[Tuple[float, float]] = [a.points[0]]
                max_step = max(2.5, eff_r * 0.5)
                for i in range(len(a.points) - 1):
                    p1, p2 = a.points[i], a.points[i + 1]
                    seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
                    if seg_len > max_step:
                        steps = min(40, int(math.ceil(seg_len / max_step)))
                        for s in range(1, steps):
                            t = s / steps
                            dense_pts.append((p1[0] + (p2[0] - p1[0]) * t, p1[1] + (p2[1] - p1[1]) * t))
                    if math.hypot(p2[0] - dense_pts[-1][0], p2[1] - dense_pts[-1][1]) >= 1.0:
                        dense_pts.append(p2)

                # Split stroke into contiguous segments outside the eraser circle
                changed = True
                removed.append(a)
                segments: List[List[Tuple[float, float]]] = []
                current: List[Tuple[float, float]] = []
                for pt in dense_pts:
                    if math.hypot(pt[0] - px, pt[1] - py) > eff_r:
                        current.append(pt)
                    else:
                        if len(current) >= 2:
                            segments.append(current)
                        current = []
                if len(current) >= 2:
                    segments.append(current)
                for seg in segments:
                    kept.append(
                        PenStrokeAnnot(
                            page=a.page,
                            points=seg,
                            color=a.color,
                            width=a.width,
                        )
                    )
            elif a.contains_point(px, py, tolerance=radius):
                removed.append(a)
                changed = True
            else:
                kept.append(a)

        if changed:
            if kept:
                self._pages[page_num] = kept
            else:
                self._pages.pop(page_num, None)
            self.dirty = True
        return removed

    def find_topmost_at(self, page_num: int, px: float, py: float, tolerance: float = 6.0) -> Optional[AnyAnnotation]:
        """Return topmost annotation containing (px, py) in PDF coordinates."""
        annots = self._pages.get(page_num, [])
        for a in reversed(annots):
            if a.contains_point(px, py, tolerance=tolerance):
                return a
        return None

    def on_pages_deleted(self, deleted_pages: set[int]) -> None:
        """Update page indices after pages are removed."""
        if not deleted_pages or not self._pages:
            return
        new_pages: Dict[int, List[AnyAnnotation]] = {}
        sorted_deleted = sorted(deleted_pages)
        changed = False
        for old_page, annots in self._pages.items():
            if old_page in deleted_pages:
                changed = True
                continue
            shift = sum(1 for d in sorted_deleted if d < old_page)
            new_idx = old_page - shift
            if new_idx != old_page:
                changed = True
            for a in annots:
                a.page = new_idx
            new_pages[new_idx] = annots
        self._pages = new_pages
        if changed:
            self.dirty = True

    def on_pages_duplicated(self, page_index: int) -> None:
        """Duplicate annotations on page_index to page_index+1 and shift subsequent pages."""
        if not self._pages:
            return
        new_pages: Dict[int, List[AnyAnnotation]] = {}
        changed = False
        for pno, annots in self._pages.items():
            if pno < page_index:
                new_pages[pno] = annots
            elif pno == page_index:
                new_pages[pno] = annots
                dup_list: List[AnyAnnotation] = []
                for a in annots:
                    cloned = annotation_from_dict(copy.deepcopy(a.to_dict()))
                    cloned.id = _new_id()
                    cloned.page = page_index + 1
                    dup_list.append(cloned)
                if dup_list:
                    new_pages[page_index + 1] = dup_list
                    changed = True
            else:
                changed = True
                for a in annots:
                    a.page = pno + 1
                new_pages[pno + 1] = annots
        self._pages = new_pages
        if changed:
            self.dirty = True

    def on_pages_reordered(self, new_order: List[int]) -> None:
        """Remap annotations according to new_order (list of old page indices)."""
        if not self._pages:
            return
        old_to_new = {old_idx: new_idx for new_idx, old_idx in enumerate(new_order)}
        new_pages: Dict[int, List[AnyAnnotation]] = {}
        changed = False
        for old_page, annots in self._pages.items():
            if old_page in old_to_new:
                new_idx = old_to_new[old_page]
                if new_idx != old_page:
                    changed = True
                for a in annots:
                    a.page = new_idx
                new_pages[new_idx] = annots
            else:
                changed = True
        self._pages = new_pages
        if changed:
            self.dirty = True

    def snapshot(self) -> Dict[str, Any]:
        """Create a deep serializable snapshot for Undo/Redo."""
        return {
            "dirty": self.dirty,
            "items": [a.to_dict() for a in self.all_annotations()],
        }

    def restore(self, snap: Dict[str, Any]) -> None:
        """Restore manager state from snapshot."""
        self._pages.clear()
        for item in snap.get("items", []):
            annot = annotation_from_dict(copy.deepcopy(item))
            self._pages.setdefault(annot.page, []).append(annot)
        self.dirty = bool(snap.get("dirty", True))

    def to_json_list(self) -> List[Dict[str, Any]]:
        return [a.to_dict() for a in self.all_annotations()]

    def load_json_list(self, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(items, list):
            raise ValueError("Annotation payload must be a JSON list.")

        new_pages: Dict[int, List[AnyAnnotation]] = {}
        seen_ids: set[str] = set()
        loaded_count = 0
        total_image_bytes = 0
        rejected: List[Dict[str, Any]] = []

        for idx, item in enumerate(items):
            try:
                if loaded_count >= MAX_ANNOTATIONS:
                    raise ValueError(f"Annotation count exceeds MAX_ANNOTATIONS ({MAX_ANNOTATIONS}).")
                if not isinstance(item, dict):
                    raise ValueError(f"Record at index {idx} is not a JSON object.")
                annot = annotation_from_dict(item)
                validate_annotation(annot)
                if isinstance(annot, ImageAnnot):
                    if total_image_bytes + len(annot.image_bytes) > MAX_TOTAL_IMAGE_BYTES:
                        raise ValueError("Cumulative image bytes exceed MAX_TOTAL_IMAGE_BYTES.")
                    total_image_bytes += len(annot.image_bytes)
                if not annot.id or annot.id in seen_ids:
                    raise ValueError(f"Missing or duplicate annotation ID: {annot.id!r}")
                seen_ids.add(annot.id)
                new_pages.setdefault(annot.page, []).append(annot)
                loaded_count += 1
            except Exception as exc:
                rec_entry: Dict[str, Any] = {"index": idx, "error": str(exc)}
                try:
                    if len(json.dumps(item, default=str)) <= 1_048_576:
                        rec_entry["record"] = item
                except Exception:
                    pass
                rejected.append(rec_entry)

        self._pages = new_pages
        self.dirty = len(rejected) > 0
        result = {
            "loaded": loaded_count,
            "rejected": len(rejected),
            "errors": [r["error"] for r in rejected],
            "rejected_records": rejected,
        }
        self.last_load_result = result
        return result
