"""Small pixel operations shared by the scanner and grader."""

import cv2
import numpy as np
from PIL import Image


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
