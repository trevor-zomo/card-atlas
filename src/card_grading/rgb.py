"""Small pixel operations shared by the scanner and grader."""

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from typing import TypeVar

import cv2
import numpy as np
from PIL import Image

# A standard card including its surround at 600 dpi is about 3.2 MP. Avoid holding
# two working sets of full-page scans or high-resolution phone photos at once.
MAX_PARALLEL_PIXELS = 4_000_000
T = TypeVar("T")
_batch = ContextVar("measuring_cards", default=False)


def fits_batch(paths: Iterable[Path | None], pixel_limit: int | None = None) -> bool:
    """Budget concurrent decodes using headers only. The normal decoder still validates every file."""
    if pixel_limit is None:
        pixel_limit = MAX_PARALLEL_PIXELS
    try:
        for path in paths:
            if not path or path.is_symlink() or not path.is_file():
                return False
            with Image.open(path) as image:
                if image.width * image.height > pixel_limit:
                    return False
    except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
        return False
    return True


def ordered_cards(rows: list[dict], process: Callable[[dict], T], workers: int, stop=None) -> Iterator[T]:
    """Limit work in flight and publish only an ordered prefix on cancellation."""
    if workers <= 1:
        for row in rows:
            if stop is not None and stop():
                break
            yield process(row)
        return

    # An outer worker owns both sides. Avoid a second pool per active card.
    pending = deque()
    with ThreadPoolExecutor(max_workers=workers, initializer=_batch.set, initargs=(True,)) as pool:
        try:
            for index in range(len(rows)):
                if stop is not None and stop():
                    break
                while len(pending) < workers and index + len(pending) < len(rows):
                    pending.append(pool.submit(process, rows[index + len(pending)]))
                yield pending.popleft().result()
        finally:
            for future in pending:
                future.cancel()


def process_sides(front: Image.Image | None, back: Image.Image | None,
                  process: Callable[[str, Image.Image], T]) -> dict[str, T]:
    """Overlap independent face work on one card. Always return front before back."""
    if (_batch.get() or front is None or back is None or front is back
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
