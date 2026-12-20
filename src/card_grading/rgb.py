"""Small pixel operations shared by the scanner and grader."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

import cv2
import numpy as np
from PIL import Image

# A standard card including its surround at 600 dpi is about 3.2 MP. Avoid holding
# two working sets of full-page scans or high-resolution phone photos at once.
MAX_PARALLEL_PIXELS = 4_000_000
T = TypeVar("T")


def process_sides(front: Image.Image | None, back: Image.Image | None,
                  process: Callable[[str, Image.Image], T]) -> dict[str, T]:
    """Overlap independent face work on one card. Always return front before back."""
    if (front is None or back is None or front is back
            or max(front.width * front.height, back.width * back.height) > MAX_PARALLEL_PIXELS):
        return {side: process(side, image) for side, image in (("front", front), ("back", back))
                if image is not None}
    # The caller keeps the images open until both tasks finish, including on error.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(process, "back", back)
        return {"front": process("front", front), "back": pending.result()}


def pixels(image: Image.Image) -> np.ndarray:
    """Read RGB values without copying an already RGB image through Pillow again."""
    return np.asarray(image if image.mode == "RGB" else image.convert("RGB"))


def minimum(values: np.ndarray) -> np.ndarray:
    """Compare the three channels directly to avoid a reduction for every pixel."""
    return np.minimum(np.minimum(values[..., 0], values[..., 1]), values[..., 2])


def maximum(values: np.ndarray) -> np.ndarray:
    return np.maximum(np.maximum(values[..., 0], values[..., 1]), values[..., 2])


def outside_mask(values: np.ndarray, colour: np.ndarray, tolerance: float) -> np.ndarray:
    """Mark RGB bytes more than the tolerance away in any channel, as a 0/255 mask.

    The median colour can contain half steps. Round the inclusive range inward
    to represent the exact comparison without a full floating-point image.
    """
    colour = np.asarray(colour, dtype=float)
    low = tuple(np.ceil(colour - tolerance).tolist())
    high = tuple(np.floor(colour + tolerance).tolist())
    mask = cv2.inRange(values, low, high)
    return cv2.bitwise_not(mask, dst=mask)
