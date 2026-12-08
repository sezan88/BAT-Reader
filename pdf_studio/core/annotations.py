"""Annotation data models, hit-testing, Bezier smoothing, and serialization."""

from __future__ import annotations

import base64
import copy
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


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


def hex_to_rgb_float(hex_color: str) -> Tuple[float, float, float]:
    """Convert #RRGGBB hex string to normalized (r, g, b) floats in [0, 1]."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return (1.0, 1.0, 0.0)
    return (
        int(h[0:2], 16) / 255.0,
        int(h[2:4], 16) / 255.0,
        int(h[4:6], 16) / 255.0,
    )


def hex_to_rgba_int(hex_color: str, alpha_float: float = 1.0) -> Tuple[int, int, int, int]:
    """Convert #RRGGBB and float opacity [0, 1] into (R, G, B, A) ints."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = "FFFF99"
    a = max(0, min(255, int(round(alpha_float * 255))))
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


def smooth_bezier_points(
    points: List[Tuple[float, float]],
    steps_per_segment: int = 6,
) -> List[Tuple[float, float]]:
    """Interpolate raw polyline points using Catmull-Rom spline for smooth curves."""
    if len(points) < 3:
        return list(points)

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
    opacity: float = 0.40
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
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            rects=[tuple(map(float, r)) for r in data.get("rects", [])],
            color=str(data.get("color", "#FFFF99")),
            opacity=float(data.get("opacity", 0.40)),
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
        return cls(
            id=data.get("id", _new_id()),
            page=int(data["page"]),
            x=float(data["x"]),
            y=float(data["y"]),
            width=float(data["width"]),
            height=float(data["height"]),
            image_bytes=base64.b64decode(data["image_b64"].encode("ascii")),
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


class AnnotationManager:
    """Manages per-page annotations, hit-testing, snapshots, and page remapping."""

    def __init__(self) -> None:
        self._pages: Dict[int, List[AnyAnnotation]] = {}
        self.dirty: bool = False

    def get_page_annotations(self, page_num: int) -> List[AnyAnnotation]:
        return list(self._pages.get(page_num, []))

    def all_annotations(self) -> List[AnyAnnotation]:
        items: List[AnyAnnotation] = []
        for page_num in sorted(self._pages):
            items.extend(self._pages[page_num])
        return items

    def add(self, annot: AnyAnnotation) -> None:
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
        new_pages: Dict[int, List[AnyAnnotation]] = {}
        sorted_deleted = sorted(deleted_pages)
        for old_page, annots in self._pages.items():
            if old_page in deleted_pages:
                continue
            shift = sum(1 for d in sorted_deleted if d < old_page)
            new_idx = old_page - shift
            for a in annots:
                a.page = new_idx
            new_pages[new_idx] = annots
        self._pages = new_pages
        self.dirty = True

    def on_pages_reordered(self, new_order: List[int]) -> None:
        """Remap annotations according to new_order (list of old page indices)."""
        old_to_new = {old_idx: new_idx for new_idx, old_idx in enumerate(new_order)}
        new_pages: Dict[int, List[AnyAnnotation]] = {}
        for old_page, annots in self._pages.items():
            if old_page in old_to_new:
                new_idx = old_to_new[old_page]
                for a in annots:
                    a.page = new_idx
                new_pages[new_idx] = annots
        self._pages = new_pages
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

    def load_json_list(self, items: List[Dict[str, Any]]) -> None:
        self._pages.clear()
        for item in items:
            try:
                annot = annotation_from_dict(item)
                self._pages.setdefault(annot.page, []).append(annot)
            except Exception:
                continue
        self.dirty = False
