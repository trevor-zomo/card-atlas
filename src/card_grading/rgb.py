"""Small pixel operations shared by the scanner and grader."""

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
