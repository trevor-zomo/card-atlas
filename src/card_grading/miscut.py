"""Review of a possible sheet miscut on an individual physical copy.

This is a narrow visual cue, never an authentication. Look only at the
trailing edge of an extracted duplex scan. The scanner often loses the
leading edge, even on perfectly ordinary cards.
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from card_grading import scans

REVIEW = "review"
MARKED = "marked"
PRICE_NOTE = "Standard guide prices may not apply to a miscut. Check comparable copies."


def held(row: dict) -> bool:
    return row.get("miscut") in (REVIEW, MARKED)


def _start(mask: np.ndarray, length: int) -> int | None:
    if length > len(mask):
        return None
    spans = np.lib.stride_tricks.sliding_window_view(mask, length).all(axis=1)
    return int(spans.argmax()) if spans.any() else None


def edge_band(card: Image.Image, dpi: float | None) -> str:
    """Find a short band of ink outside a wide paper gutter, with real backing beyond it.

    Use only a fresh feeder crop in its original orientation. Require a band
    across most of the width so a corner, speck, text or edge shadow alone
    cannot trigger review. The reverse may be printed on darker stock.
    """
    edge = scans.feed_edge(card)
    if edge not in ("top", "right") or not dpi or not 150 <= dpi <= 1200:
        return ""

    def pixels(mm):
        return max(1, round(mm * dpi / 25.4))

    w, h = card.size
    depth = pixels(5)
    if min(w, h) < depth * 3:
        return ""
    if edge == "top":
        strip = card.crop((w // 8, h - depth, w - w // 8, h))
    else:
        strip = card.crop((0, h // 8, depth, h - h // 8)).transpose(Image.Transpose.ROTATE_90)
    rgb = np.asarray(strip.convert("RGB"))[::-1]
    outside = rgb[:pixels(.2)].reshape(-1, 3).astype(np.int16)
    backing = np.median(outside, axis=0)
    if (backing.min() < 100 or backing.max() > 225 or np.ptp(backing) > 30
            or (np.abs(outside - backing).max(axis=1) < 18).mean() < .90):
        return ""
    dark = rgb.min(axis=2)
    chroma = rgb.max(axis=2) - dark
    ink = (chroma > 75).mean(axis=1) >= .50
    start = _start(ink, pixels(.25))
    if start is None or start > pixels(2.2) or (dark[:start] > 215).mean() > .20:
        return ""
    # The ink should run out quickly, then give way to at least a millimetre of paper.
    paper = (chroma < 58) & (dark > 80)
    gap = _start(paper[start:].mean(axis=1) >= .85, pixels(1.1))
    if gap is None or gap > pixels(1.6):
        return ""
    gutter = dark[start + gap:start + gap + pixels(1.1)]
    return "white" if (gutter > 210).mean() >= .80 else "stock"


def possible(first: str, second: str) -> bool:
    """Require independent evidence at the same physical edge on both sides."""
    return (first == "white" and second in ("white", "stock")
            or second == "white" and first == "stock")
