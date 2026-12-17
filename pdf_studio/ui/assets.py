"""Shared asset resolution helper for BATREADER."""

from __future__ import annotations

import logging
import os
import sys
from typing import Optional

logger = logging.getLogger("pdf_studio.assets")
_MISSING_WARNED: set[tuple[str, ...]] = set()


def resolve_asset(*parts: str) -> Optional[str]:
    """Resolve an asset path relative to project root or sys._MEIPASS."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [os.path.join(base, *parts)]
    if hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(getattr(sys, "_MEIPASS"), *parts))
    for p in candidates:
        if os.path.isfile(p):
            return p
    key = tuple(parts)
    if key not in _MISSING_WARNED:
        _MISSING_WARNED.add(key)
        logger.warning("Missing asset: %s", os.path.join(*parts))
    return None
