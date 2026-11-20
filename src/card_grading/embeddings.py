"""Visual embedding retrieval index and physical-card micro-fingerprint verification.

Provides three core capabilities for a trading card library:

1. **Multi-backend visual embedding encoder** (``compute_embedding``):
   Produces a 1D ``float32`` unit-L2-normalized embedding vector. The built-in
   ``descriptor`` backend requires only OpenCV, NumPy, and Pillow and extracts a
   512-dim vector combining a spatial CIE LAB color pyramid, spatial unsigned
   HOG gradient orientation histograms, and border/chromaticity histograms.
   Optional neural backends (``open_clip`` and ``onnxruntime``) are supported
   when installed and configured, without forcing network downloads offline.

2. **Persistent SQLite vector index** (``EmbeddingIndex`` at ``<library>/embeddings.sqlite``):
   WAL-mode SQLite store with incremental indexing, vectorized NumPy cosine
   similarity search across both 0° and 180° orientations, and index stats.

3. **Physical-card micro-fingerprint verification** (``compare_physical_cards``):
   Distinguishes rescans of the exact same physical card from two different
   copies of the same card or completely different cards using ORB + BFMatcher
   + RANSAC homography registration, sub-pixel border/cut-offset comparison,
   and 4-corner high-frequency Laplacian & wear-silhouette correlation.
"""

from __future__ import annotations

import contextlib
import datetime
import importlib.util
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from card_grading import centering

INDEX_FILE = "embeddings.sqlite"
DESCRIPTOR_BACKEND = "descriptor"
OPEN_CLIP_BACKEND = "open_clip"
ONNX_BACKEND = "onnxruntime"
VALID_BACKENDS = ("auto", DESCRIPTOR_BACKEND, OPEN_CLIP_BACKEND, ONNX_BACKEND)

# Canonical portrait resolution for the built-in 512-dim visual descriptor.
# 120 x 168 matches the exact 2.5" x 3.5" (5:7) trading card aspect ratio and
# divides evenly into 2, 3, 4, 6, 8, and 12 spatial cells with exact 180° symmetry.
DESCRIPTOR_WIDTH = 120
DESCRIPTOR_HEIGHT = 168
DESCRIPTOR_DIM = 512

# Descriptor block boundaries (total = 512)
_LAB_L0_SLICE = slice(0, 24)         # 4 x 2 x 3
_LAB_L1_SLICE = slice(24, 96)        # 6 x 4 x 3
_LAB_L2_SLICE = slice(96, 240)       # 8 x 6 x 3
_HOG_SLICE = slice(240, 432)         # 6 x 4 x 8
_BORDER_RING_SLICE = slice(432, 456) # 4 sides x 2 rings x 3 LAB
_BORDER_HIST_SLICE = slice(456, 480) # 12 hue + 6 L + 6 chroma
_GLOBAL_HIST_SLICE = slice(480, 512) # 16 hue + 8 L + 8 chroma

# Relative block weights before final unit-L2 normalization
_WEIGHT_LAB = 0.52
_WEIGHT_HOG = 0.50
_WEIGHT_BORDER_RING = 0.28
_WEIGHT_BORDER_HIST = 0.28
_WEIGHT_GLOBAL_HIST = 0.16

# Working portrait resolution for physical-card registration and micro-comparison
_MICRO_WIDTH = 500
_MICRO_HEIGHT = 700

# Card summary fields copied into search results when rows_by_id is supplied
_SUMMARY_FIELDS = (
    "batch",
    "position",
    "front_file",
    "back_file",
    "card_code",
    "year",
    "brand",
    "card_number",
    "player",
    "team",
    "player_position",
    "condition_grade",
    "scan_grade",
    "price_ungraded",
    "same_as",
    "duplicate",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS embeddings (
    card_id TEXT PRIMARY KEY,
    backend TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    image_mtime REAL NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_embeddings_backend ON embeddings (backend);
"""

# Lazy caches for optional neural backends
_neural_lock = threading.Lock()
_open_clip_cache: dict[tuple[str, str], tuple[Any, Any, Any]] = {}
_onnx_cache: dict[str, Any] = {}


class EmbeddingError(Exception):
    """An embedding backend could not be loaded or run."""


def _package_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _onnx_model_path() -> Path | None:
    raw = os.environ.get("CARD_GRADING_ONNX_MODEL", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_file() else None


def _open_clip_auto_configured() -> bool:
    """Whether open_clip is explicitly configured for auto selection (avoids surprise downloads)."""
    if not (_package_available("open_clip") and _package_available("torch")):
        return False
    return bool(os.environ.get("CARD_GRADING_CLIP_MODEL", "").strip())


def available_backends() -> list[str]:
    """Backends that are usable in the current Python environment."""
    backends = [DESCRIPTOR_BACKEND]
    if _package_available("open_clip") and _package_available("torch"):
        backends.append(OPEN_CLIP_BACKEND)
    if _package_available("onnxruntime") and _onnx_model_path() is not None:
        backends.append(ONNX_BACKEND)
    return backends


def resolve_backend(backend: str = "auto") -> str:
    """Resolve ``backend`` (including ``"auto"``) to a concrete backend name."""
    name = (backend or "auto").strip().lower()
    if name not in VALID_BACKENDS:
        raise ValueError(f"Unknown embedding backend {backend!r}; expected one of {', '.join(VALID_BACKENDS)}")
    if name != "auto":
        return name
    if _package_available("onnxruntime") and _onnx_model_path() is not None:
        return ONNX_BACKEND
    if _open_clip_auto_configured():
        return OPEN_CLIP_BACKEND
    return DESCRIPTOR_BACKEND


def _normalize_unit(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).ravel()
    norm = float(np.linalg.norm(arr))
    if norm > 1e-12 and np.isfinite(norm):
        return (arr / norm).astype(np.float32, copy=False)
    out = np.zeros_like(arr, dtype=np.float32)
    if out.size:
        out[0] = 1.0
    return out


def _to_portrait_rgb(image: Image.Image) -> Image.Image:
    rgb = image.convert("RGB")
    if rgb.width > rgb.height:
        rgb = rgb.rotate(90, expand=True)
    return rgb


def _center_and_normalize(vec: np.ndarray, *, center: bool = False) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).ravel()
    if center and arr.size:
        arr = arr - float(arr.mean())
    norm = float(np.linalg.norm(arr))
    if norm > 1e-12 and np.isfinite(norm):
        return (arr / norm).astype(np.float32, copy=False)
    return np.zeros_like(arr, dtype=np.float32)


def _chroma_hue_hist(a_centered: np.ndarray, b_centered: np.ndarray, chroma: np.ndarray, bins: int) -> np.ndarray:
    """Soft-binned chroma-weighted hue histogram in CIE a*b* space."""
    weights = np.maximum(0.0, chroma - 6.0).ravel()
    total_w = float(weights.sum())
    if total_w <= 1e-6:
        return np.zeros(bins, dtype=np.float32)
    ang = np.arctan2(b_centered, a_centered).ravel()
    pos = ((ang + np.pi) / (2.0 * np.pi) * bins) % bins
    b0 = np.floor(pos).astype(np.int32) % bins
    b1 = (b0 + 1) % bins
    frac = (pos - np.floor(pos)).astype(np.float32)
    h0 = np.bincount(b0, weights=weights * (1.0 - frac), minlength=bins)
    h1 = np.bincount(b1, weights=weights * frac, minlength=bins)
    hist = (h0 + h1).astype(np.float32)
    # Scale by chromaticity coverage so neutral cards stay distinct from vivid parallels
    chroma_share = min(1.0, float(np.mean(np.maximum(0.0, chroma - 6.0))) / 28.0)
    return (hist / total_w) * chroma_share


def _value_hist(values: np.ndarray, low: float, high: float, bins: int) -> np.ndarray:
    flat = np.clip(values.ravel(), low, high - 1e-4)
    idx = np.floor((flat - low) / (high - low) * bins).astype(np.int32)
    idx = np.clip(idx, 0, bins - 1)
    counts = np.bincount(idx, minlength=bins).astype(np.float32)
    total = float(counts.sum())
    return counts / total if total > 0 else counts


def _compute_descriptor(image: Image.Image) -> np.ndarray:
    """Compute the 512-dim float32 unit-L2-normalized visual descriptor."""
    portrait = _to_portrait_rgb(image)
    # Fast resize to canonical 120x168 portrait frame
    if portrait.size == (DESCRIPTOR_WIDTH, DESCRIPTOR_HEIGHT):
        rgb = np.asarray(portrait, dtype=np.uint8)
    elif portrait.width >= DESCRIPTOR_WIDTH * 2 and portrait.height >= DESCRIPTOR_HEIGHT * 2:
        # Pillow BILINEAR downscale in C avoids copying multi-megapixel arrays to NumPy
        resized = portrait.resize((DESCRIPTOR_WIDTH, DESCRIPTOR_HEIGHT), Image.Resampling.BILINEAR)
        rgb = np.asarray(resized, dtype=np.uint8)
    else:
        arr = np.asarray(portrait, dtype=np.uint8)
        interp = (
            cv2.INTER_AREA
            if (arr.shape[1] > DESCRIPTOR_WIDTH or arr.shape[0] > DESCRIPTOR_HEIGHT)
            else cv2.INTER_LINEAR
        )
        rgb = cv2.resize(arr, (DESCRIPTOR_WIDTH, DESCRIPTOR_HEIGHT), interpolation=interp)

    lab_u8 = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    lab = lab_u8.astype(np.float32)

    # Signed CIE LAB channels centered at neutral mid-gray; chromatic channels are
    # amplified so parallel border colors (gold/red/blue/white) separate cleanly.
    l_norm = (lab[:, :, 0] - 128.0) / 128.0
    a_centered = lab[:, :, 1] - 128.0
    b_centered = lab[:, :, 2] - 128.0
    a_norm = a_centered / 42.0
    b_norm = b_centered / 42.0
    lab_norm = np.stack((l_norm, a_norm, b_norm), axis=2)  # (168, 120, 3)

    # Interior artwork crop (144 x 108, strictly 180°-symmetric about 168 x 120).
    # Excluding the outer 5-7% card border prevents two unrelated cards from the same
    # set from sharing a large white-border DC bias in the spatial LAB and HOG blocks.
    interior_lab = lab[12:156, 6:114]  # (144, 108, 3)
    int_l = (interior_lab[:, :, 0] - float(interior_lab[:, :, 0].mean())) / 64.0
    int_a = (interior_lab[:, :, 1] - float(interior_lab[:, :, 1].mean())) / 42.0
    int_b = (interior_lab[:, :, 2] - float(interior_lab[:, :, 2].mean())) / 42.0
    lab_spatial = np.stack((int_l, int_a, int_b), axis=2)

    # 1. Spatial LAB Color Pyramid on interior artwork (24 + 72 + 144 = 240 dims)
    l0 = lab_spatial.reshape(4, 36, 2, 54, 3).mean(axis=(1, 3)).ravel()
    l1 = lab_spatial.reshape(6, 24, 4, 27, 3).mean(axis=(1, 3)).ravel()
    l2 = lab_spatial.reshape(8, 18, 6, 18, 3).mean(axis=(1, 3)).ravel()
    lab_block = _center_and_normalize(np.concatenate((l0, l1, l2)), center=False)

    # 2. Spatial HOG / Sobel Gradient Orientation Histograms on interior (6 x 4 x 8 = 192 dims)
    gray = cv2.GaussianBlur(interior_lab[:, :, 0], (3, 3), 0.7)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.hypot(gx, gy)
    ang = np.mod(np.arctan2(gy, gx), np.pi)  # unsigned [0, pi), invariant under 180° rotation
    bin_f = ang * (8.0 / np.pi)
    b0 = np.floor(bin_f).astype(np.int32) & 7
    b1 = (b0 + 1) & 7
    w1 = (bin_f - np.floor(bin_f)).astype(np.float32)
    w0 = 1.0 - w1

    # Pool over 6x4 cells (each 24x27 px) with vectorized bincount
    mag_c = mag.reshape(6, 24, 4, 27).transpose(0, 2, 1, 3).reshape(24, -1)
    b0_c = b0.reshape(6, 24, 4, 27).transpose(0, 2, 1, 3).reshape(24, -1)
    b1_c = b1.reshape(6, 24, 4, 27).transpose(0, 2, 1, 3).reshape(24, -1)
    w0_c = w0.reshape(6, 24, 4, 27).transpose(0, 2, 1, 3).reshape(24, -1)
    w1_c = w1.reshape(6, 24, 4, 27).transpose(0, 2, 1, 3).reshape(24, -1)

    cell_offsets = (np.arange(24, dtype=np.int32) * 8)[:, None]
    flat_b0 = (cell_offsets + b0_c).ravel()
    flat_b1 = (cell_offsets + b1_c).ravel()
    hog_raw = (
        np.bincount(flat_b0, weights=(mag_c * w0_c).ravel(), minlength=192)
        + np.bincount(flat_b1, weights=(mag_c * w1_c).ravel(), minlength=192)
    ).astype(np.float32)
    hog_grid = np.sqrt(np.maximum(hog_raw, 0.0)).reshape(6, 4, 8)
    # Center each orientation bin across spatial cells so cards with similar global
    # horizontal/vertical edge ratios only match when edges occur in the same places.
    hog_centered = hog_grid - hog_grid.mean(axis=(0, 1), keepdims=True)
    hog_block = _center_and_normalize(hog_centered, center=False)

    # 3a. 4-Side Dual-Ring Border LAB Signature (4 sides x 2 rings x 3 = 24 dims)
    # Outer ring samples the true 1.2%..4.2% card border; inner ring captures 4.2%..7.1%
    # (two-tone borders & frame transitions). Coordinates are strictly 180°-symmetric.
    top_out = lab_norm[2:7, 6:114]
    top_in = lab_norm[7:12, 8:112]
    right_out = lab_norm[7:161, 114:118]
    right_in = lab_norm[10:158, 110:114]
    bottom_out = lab_norm[161:166, 6:114]
    bottom_in = lab_norm[156:161, 8:112]
    left_out = lab_norm[7:161, 2:6]
    left_in = lab_norm[10:158, 6:10]

    border_ring = np.concatenate((
        top_out.mean(axis=(0, 1)),
        top_in.mean(axis=(0, 1)),
        right_out.mean(axis=(0, 1)),
        right_in.mean(axis=(0, 1)),
        bottom_out.mean(axis=(0, 1)),
        bottom_in.mean(axis=(0, 1)),
        left_out.mean(axis=(0, 1)),
        left_in.mean(axis=(0, 1)),
    )).astype(np.float32)
    border_ring_block = _center_and_normalize(border_ring, center=False)

    # 3b. Outer Border Chromaticity, Lightness & Chroma Histogram (12 + 6 + 6 = 24 dims)
    chroma = np.hypot(a_centered, b_centered)
    border_slices = (
        (slice(2, 7), slice(6, 114)),
        (slice(161, 166), slice(6, 114)),
        (slice(7, 161), slice(2, 6)),
        (slice(7, 161), slice(114, 118)),
    )
    b_l = np.concatenate([lab[rs, cs, 0].ravel() for rs, cs in border_slices])
    b_a = np.concatenate([a_centered[rs, cs].ravel() for rs, cs in border_slices])
    b_b = np.concatenate([b_centered[rs, cs].ravel() for rs, cs in border_slices])
    b_c = np.concatenate([chroma[rs, cs].ravel() for rs, cs in border_slices])

    border_hue = np.sqrt(np.maximum(_chroma_hue_hist(b_a, b_b, b_c, 12), 0.0))
    border_l_hist = np.sqrt(np.maximum(_value_hist(b_l, 0.0, 256.0, 6), 0.0)) - (1.0 / np.sqrt(6.0))
    border_c_hist = np.sqrt(np.maximum(_value_hist(b_c, 0.0, 96.0, 6), 0.0)) - (1.0 / np.sqrt(6.0))
    border_hist_block = _center_and_normalize(
        np.concatenate((border_hue * 1.6, border_l_hist, border_c_hist * 1.4)),
        center=False,
    )

    # 3c. Global Chromaticity & Tone Histogram (16 + 8 + 8 = 32 dims)
    global_hue = np.sqrt(np.maximum(_chroma_hue_hist(a_centered, b_centered, chroma, 16), 0.0))
    global_l_hist = np.sqrt(np.maximum(_value_hist(lab[:, :, 0], 0.0, 256.0, 8), 0.0)) - (1.0 / np.sqrt(8.0))
    global_c_hist = np.sqrt(np.maximum(_value_hist(chroma, 0.0, 96.0, 8), 0.0)) - (1.0 / np.sqrt(8.0))
    global_hist_block = _center_and_normalize(
        np.concatenate((global_hue * 1.25, global_l_hist, global_c_hist)),
        center=False,
    )

    combined = np.concatenate((
        lab_block * _WEIGHT_LAB,
        hog_block * _WEIGHT_HOG,
        border_ring_block * _WEIGHT_BORDER_RING,
        border_hist_block * _WEIGHT_BORDER_HIST,
        global_hist_block * _WEIGHT_GLOBAL_HIST,
    ))
    return _normalize_unit(combined)


def rotate_descriptor_180(vector: np.ndarray) -> np.ndarray:
    """Analytically transform a 512-dim ``descriptor`` embedding as if the card were rotated 180°.

    Because spatial LAB cells, unsigned HOG bins, and dual-ring border strips are
    strictly 180°-symmetric, this lets index-only queries (such as ``search_by_card``)
    match upside-down scans in microseconds without reopening image files.
    """
    arr = np.asarray(vector, dtype=np.float32).ravel()
    if arr.size != DESCRIPTOR_DIM:
        raise ValueError(f"Expected a {DESCRIPTOR_DIM}-dim descriptor vector, got {arr.size}")
    out = arr.copy()
    out[_LAB_L0_SLICE] = arr[_LAB_L0_SLICE].reshape(4, 2, 3)[::-1, ::-1, :].ravel()
    out[_LAB_L1_SLICE] = arr[_LAB_L1_SLICE].reshape(6, 4, 3)[::-1, ::-1, :].ravel()
    out[_LAB_L2_SLICE] = arr[_LAB_L2_SLICE].reshape(8, 6, 3)[::-1, ::-1, :].ravel()
    out[_HOG_SLICE] = arr[_HOG_SLICE].reshape(6, 4, 8)[::-1, ::-1, :].ravel()
    # Border ring sides: [top, right, bottom, left] -> [bottom, left, top, right]
    ring = arr[_BORDER_RING_SLICE].reshape(4, 6)
    out[_BORDER_RING_SLICE] = ring[[2, 3, 0, 1]].ravel()
    # Border histogram and global histogram are already 180°-invariant
    return out


def _compute_open_clip(image: Image.Image) -> np.ndarray:
    if not (_package_available("open_clip") and _package_available("torch")):
        raise EmbeddingError("open_clip backend requires both 'open_clip' and 'torch' to be installed")
    import open_clip  # type: ignore[import-not-found]
    import torch  # type: ignore[import-not-found]

    model_name = os.environ.get("CARD_GRADING_CLIP_MODEL", "ViT-B-32").strip() or "ViT-B-32"
    pretrained = os.environ.get("CARD_GRADING_CLIP_PRETRAINED", "laion2b_s34b_b79k").strip()
    key = (model_name, pretrained)
    with _neural_lock:
        cached = _open_clip_cache.get(key)
        if cached is None:
            model, _, preprocess = open_clip.create_model_and_transforms(model_name, pretrained=pretrained or None)
            model.eval()
            device = "mps" if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available() else "cpu"
            model = model.to(device)
            cached = (model, preprocess, device)
            _open_clip_cache[key] = cached
    model, preprocess, device = cached
    portrait = _to_portrait_rgb(image)
    tensor = preprocess(portrait).unsqueeze(0).to(device)
    with torch.no_grad():
        features = model.encode_image(tensor)
    vec = features.detach().cpu().numpy().astype(np.float32).ravel()
    return _normalize_unit(vec)


def _compute_onnx(image: Image.Image) -> np.ndarray:
    if not _package_available("onnxruntime"):
        raise EmbeddingError("onnxruntime backend requires 'onnxruntime' to be installed")
    model_path = _onnx_model_path()
    if model_path is None:
        raise EmbeddingError("onnxruntime backend requires CARD_GRADING_ONNX_MODEL to point to an .onnx file")
    import onnxruntime as ort  # type: ignore[import-not-found]

    key = str(model_path.resolve())
    with _neural_lock:
        session = _onnx_cache.get(key)
        if session is None:
            providers = [p for p in ("CoreMLExecutionProvider", "CPUExecutionProvider")
                         if p in ort.get_available_providers()] or ["CPUExecutionProvider"]
            session = ort.InferenceSession(key, providers=providers)
            _onnx_cache[key] = session

    inp = session.get_inputs()[0]
    shape = inp.shape
    height = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) and shape[2] > 0 else 224
    width = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) and shape[3] > 0 else 224
    portrait = _to_portrait_rgb(image).resize((width, height), Image.Resampling.BILINEAR)
    arr = np.asarray(portrait, dtype=np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = (arr - mean) / std
    nchw = np.transpose(arr, (2, 0, 1))[None, ...].astype(np.float32)
    output = session.run(None, {inp.name: nchw})[0]
    return _normalize_unit(np.asarray(output, dtype=np.float32).ravel())


def compute_embedding(image: Image.Image, backend: str = "auto") -> tuple[np.ndarray, str]:
    """Compute a 1D ``float32`` unit-L2-normalized visual embedding for ``image``.

    Returns ``(vector, backend_used)``. When ``backend="auto"``, optional neural
    backends are used only when installed and explicitly configured; otherwise the
    built-in deterministic 512-dim ``descriptor`` backend is used offline.
    """
    requested = (backend or "auto").strip().lower()
    target = resolve_backend(requested)
    if target == OPEN_CLIP_BACKEND:
        try:
            return _compute_open_clip(image), OPEN_CLIP_BACKEND
        except Exception as error:
            if requested == "auto":
                return _compute_descriptor(image), DESCRIPTOR_BACKEND
            raise EmbeddingError(f"open_clip embedding failed: {error}") from error
    if target == ONNX_BACKEND:
        try:
            return _compute_onnx(image), ONNX_BACKEND
        except Exception as error:
            if requested == "auto":
                return _compute_descriptor(image), DESCRIPTOR_BACKEND
            raise EmbeddingError(f"onnxruntime embedding failed: {error}") from error
    return _compute_descriptor(image), DESCRIPTOR_BACKEND


def cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    """Cosine similarity between two 1D embedding vectors (clamped to ``[-1.0, 1.0]``)."""
    a = _normalize_unit(vec_a)
    b = _normalize_unit(vec_b)
    if a.size != b.size:
        raise ValueError(f"Vector dimensions do not match: {a.size} vs {b.size}")
    return float(np.clip(np.dot(a, b), -1.0, 1.0))


def _card_summary(row: dict | None) -> dict[str, Any]:
    if not row:
        return {}
    return {field: row[field] for field in _SUMMARY_FIELDS if field in row and row[field] != ""}


def _open_for_embedding(path: Path, backend: str) -> Image.Image:
    """Open an image file, using fast libjpeg DCT downscaling on the descriptor backend."""
    img = Image.open(path)
    if backend == DESCRIPTOR_BACKEND and (img.format or "").upper() == "JPEG":
        # Libjpeg 1/8 DCT decode reduces 600-dpi scans to ~193x267 in ~2 ms while
        # maintaining >0.998 cosine similarity with full-resolution decodes.
        img.draft("RGB", (DESCRIPTOR_WIDTH, DESCRIPTOR_HEIGHT))
    img.load()
    return img


class EmbeddingIndex:
    """Persistent WAL-mode SQLite vector index for visual card retrieval.

    Accepts either a library directory (stores ``<library>/embeddings.sqlite``)
    or an explicit ``.sqlite``/``.db`` file path.
    """

    def __init__(self, path: Path | str) -> None:
        target = Path(path)
        if target.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
            self.db_path = target
            self.library = target.parent
        else:
            self.library = target
            self.db_path = target / INDEX_FILE
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[int, list[str], np.ndarray]] = {}
        self._version = 0
        with contextlib.closing(self._connect()):
            pass

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.executescript(_SCHEMA)
        return conn

    def _invalidate_cache(self) -> None:
        self._version += 1
        self._cache.clear()

    def upsert(
        self,
        card_id: str,
        vector: np.ndarray,
        *,
        backend: str = DESCRIPTOR_BACKEND,
        image_mtime: float = 0.0,
    ) -> None:
        """Insert or replace a single card's embedding vector."""
        vec = _normalize_unit(vector)
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO embeddings
                        (card_id, backend, dim, vector, image_mtime, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (card_id, backend, int(vec.size), vec.tobytes(), float(image_mtime), now),
                )
            self._invalidate_cache()

    def get(self, card_id: str) -> dict[str, Any] | None:
        """Fetch one indexed embedding row, or ``None`` if absent."""
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT card_id, backend, dim, vector, image_mtime, updated_at FROM embeddings WHERE card_id = ?",
                (card_id,),
            ).fetchone()
        if row is None:
            return None
        vec = np.frombuffer(row["vector"], dtype=np.float32).copy()
        return {
            "card_id": row["card_id"],
            "backend": row["backend"],
            "dim": int(row["dim"]),
            "vector": vec,
            "image_mtime": float(row["image_mtime"]),
            "updated_at": row["updated_at"],
        }

    def delete(self, card_id: str) -> bool:
        """Remove a card from the index. Returns ``True`` if a row was deleted."""
        with self._lock, contextlib.closing(self._connect()) as conn:
            with conn:
                cur = conn.execute("DELETE FROM embeddings WHERE card_id = ?", (card_id,))
            deleted = cur.rowcount > 0
            if deleted:
                self._invalidate_cache()
            return deleted

    def prune(self, valid_card_ids: set[str]) -> int:
        """Delete indexed entries whose ``card_id`` is not in ``valid_card_ids``."""
        with self._lock, contextlib.closing(self._connect()) as conn:
            existing = [row["card_id"] for row in conn.execute("SELECT card_id FROM embeddings")]
            stale = [cid for cid in existing if cid not in valid_card_ids]
            if not stale:
                return 0
            with conn:
                conn.executemany("DELETE FROM embeddings WHERE card_id = ?", [(cid,) for cid in stale])
            self._invalidate_cache()
            return len(stale)

    def _dominant_backend(self, conn: sqlite3.Connection) -> str:
        row = conn.execute(
            "SELECT backend, COUNT(*) AS cnt FROM embeddings GROUP BY backend ORDER BY cnt DESC LIMIT 1"
        ).fetchone()
        return row["backend"] if row is not None else DESCRIPTOR_BACKEND

    def _load_matrix(self, backend: str) -> tuple[list[str], np.ndarray]:
        with self._lock:
            cached = self._cache.get(backend)
            with contextlib.closing(self._connect()) as conn:
                data_ver = int(conn.execute("PRAGMA data_version").fetchone()[0])
                cache_key_ver = self._version + data_ver * 1_000_000
                if cached is not None and cached[0] == cache_key_ver:
                    return cached[1], cached[2]
                rows = conn.execute(
                    "SELECT card_id, dim, vector FROM embeddings WHERE backend = ? ORDER BY card_id",
                    (backend,),
                ).fetchall()
            if not rows:
                empty = np.empty((0, 0), dtype=np.float32)
                self._cache[backend] = (cache_key_ver, [], empty)
                return [], empty
            dim = int(rows[0]["dim"])
            card_ids: list[str] = []
            vectors: list[np.ndarray] = []
            for row in rows:
                if int(row["dim"]) != dim:
                    continue
                vec = np.frombuffer(row["vector"], dtype=np.float32)
                if vec.size == dim:
                    card_ids.append(row["card_id"])
                    vectors.append(vec)
            matrix = np.vstack(vectors).astype(np.float32, copy=False) if vectors else np.empty((0, dim), np.float32)
            self._cache[backend] = (cache_key_ver, card_ids, matrix)
            return card_ids, matrix

    def index_library(
        self,
        library: Path,
        rows: list[dict],
        *,
        backend: str = DESCRIPTOR_BACKEND,
        force: bool = False,
        progress=None,
    ) -> dict[str, Any]:
        """Incrementally embed all cards missing or modified since last indexing."""
        t0 = time.perf_counter()
        library = Path(library)
        resolved = resolve_backend(backend)

        with self._lock, contextlib.closing(self._connect()) as conn:
            existing = {
                row["card_id"]: (row["backend"], float(row["image_mtime"]), int(row["dim"]))
                for row in conn.execute("SELECT card_id, backend, image_mtime, dim FROM embeddings")
            }

        indexed = 0
        unchanged = 0
        skipped = 0
        errors = 0
        used_backend = resolved
        pending: list[tuple[str, str, int, bytes, float, str]] = []
        total = len(rows)

        def flush() -> None:
            if not pending:
                return
            with self._lock, contextlib.closing(self._connect()) as conn:
                with conn:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO embeddings
                            (card_id, backend, dim, vector, image_mtime, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        pending,
                    )
                self._invalidate_cache()
            pending.clear()

        to_embed: list[tuple[str, Path, float]] = []
        done = 0
        for row in rows:
            card_id = (row.get("card_id") or "").strip()
            front_file = (row.get("front_file") or "").strip()
            if not card_id or not front_file:
                skipped += 1
                done += 1
                if progress is not None:
                    progress(done, total)
                continue
            img_path = library / front_file
            if not img_path.is_file():
                skipped += 1
                done += 1
                if progress is not None:
                    progress(done, total)
                continue
            try:
                mtime = float(img_path.stat().st_mtime)
            except OSError:
                errors += 1
                done += 1
                if progress is not None:
                    progress(done, total)
                continue

            prev = existing.get(card_id)
            if not force and prev is not None and prev[0] == resolved and abs(prev[1] - mtime) < 1e-6:
                unchanged += 1
                done += 1
                if progress is not None:
                    progress(done, total)
                continue
            to_embed.append((card_id, img_path, mtime))

        def _embed_one(item: tuple[str, Path, float]) -> tuple[str, str, int, bytes, float, str] | None:
            cid, path, mtime_val = item
            try:
                with _open_for_embedding(path, resolved) as img:
                    vec, actual_backend = compute_embedding(img, backend=backend)
                now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
                return (cid, actual_backend, int(vec.size), vec.tobytes(), mtime_val, now)
            except (OSError, ValueError, EmbeddingError):
                return None

        if to_embed:
            max_workers = min(4, os.cpu_count() or 1) if (resolved == DESCRIPTOR_BACKEND and len(to_embed) >= 4) else 1
            if max_workers > 1:
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    results_iter = list(pool.map(_embed_one, to_embed))
            else:
                results_iter = [_embed_one(item) for item in to_embed]

            for record in results_iter:
                done += 1
                if record is None:
                    errors += 1
                else:
                    used_backend = record[1]
                    pending.append(record)
                    indexed += 1
                    if len(pending) >= 128:
                        flush()
                if progress is not None:
                    progress(done, total)

        flush()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "indexed": indexed,
            "unchanged": unchanged,
            "skipped": skipped,
            "errors": errors,
            "total": total,
            "backend": used_backend,
            "elapsed_ms": round(elapsed_ms, 2),
            "ms_per_card": round(elapsed_ms / indexed, 2) if indexed else 0.0,
        }

    def _rank_queries(
        self,
        q0: np.ndarray,
        q180: np.ndarray | None,
        *,
        backend: str,
        top_k: int,
        exclude_card_id: str | None,
        rows_by_id: dict[str, dict] | None,
    ) -> list[dict[str, Any]]:
        if top_k <= 0:
            return []
        card_ids, matrix = self._load_matrix(backend)
        if not card_ids or matrix.shape[1] != q0.size:
            return []

        sims_0 = matrix @ q0
        if q180 is not None and q180.size == matrix.shape[1]:
            sims_180 = matrix @ q180
            rotated = sims_180 > sims_0
            sims = np.maximum(sims_0, sims_180)
        else:
            rotated = np.zeros(len(card_ids), dtype=bool)
            sims = sims_0

        if exclude_card_id is not None:
            for idx, cid in enumerate(card_ids):
                if cid == exclude_card_id:
                    sims[idx] = -2.0
                    break

        count = len(card_ids)
        k = min(top_k, count)
        if k < count:
            part = np.argpartition(-sims, k - 1)[:k]
            order = part[np.argsort(-sims[part])]
        else:
            order = np.argsort(-sims)

        results: list[dict[str, Any]] = []
        for idx in order:
            score = float(sims[idx])
            if score < -1.5:
                continue
            cid = card_ids[idx]
            entry: dict[str, Any] = _card_summary(rows_by_id.get(cid) if rows_by_id else None)
            entry.update({
                "card_id": cid,
                "similarity": round(float(np.clip(score, -1.0, 1.0)), 4),
                "rotated_180": bool(rotated[idx]),
                "backend": backend,
            })
            results.append(entry)
        return results

    def search_image(
        self,
        image: Image.Image,
        *,
        top_k: int = 8,
        exclude_card_id: str | None = None,
        rows_by_id: dict[str, dict] | None = None,
        backend: str | None = None,
    ) -> list[dict[str, Any]]:
        """Find the visually closest cards to ``image``, checking both 0° and 180°."""
        if backend is None:
            with self._lock, contextlib.closing(self._connect()) as conn:
                target_backend = self._dominant_backend(conn)
        else:
            target_backend = resolve_backend(backend)

        q0, used_backend = compute_embedding(image, backend=target_backend)
        if used_backend == DESCRIPTOR_BACKEND and q0.size == DESCRIPTOR_DIM:
            q180 = rotate_descriptor_180(q0)
        else:
            q180, _ = compute_embedding(image.rotate(180), backend=used_backend)
        return self._rank_queries(
            q0,
            q180,
            backend=used_backend,
            top_k=top_k,
            exclude_card_id=exclude_card_id,
            rows_by_id=rows_by_id,
        )

    def search_by_card(
        self,
        card_id: str,
        top_k: int = 8,
        *,
        rows_by_id: dict[str, dict] | None = None,
    ) -> list[dict[str, Any]]:
        """Find visually similar cards to an already-indexed ``card_id``."""
        record = self.get(card_id)
        if record is None:
            return []
        q0 = record["vector"]
        used_backend = record["backend"]
        q180 = rotate_descriptor_180(q0) if used_backend == DESCRIPTOR_BACKEND and q0.size == DESCRIPTOR_DIM else None
        return self._rank_queries(
            q0,
            q180,
            backend=used_backend,
            top_k=top_k,
            exclude_card_id=card_id,
            rows_by_id=rows_by_id,
        )

    def stats(self) -> dict[str, Any]:
        """Return index statistics: total cards, backend counts, dimension, and DB size."""
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT backend, dim, COUNT(*) AS cnt FROM embeddings GROUP BY backend, dim ORDER BY cnt DESC"
            ).fetchall()
        total = 0
        backends: dict[str, int] = {}
        dominant_dim = 0
        for row in rows:
            cnt = int(row["cnt"])
            total += cnt
            backends[row["backend"]] = backends.get(row["backend"], 0) + cnt
            if dominant_dim == 0:
                dominant_dim = int(row["dim"])
        db_size = self.db_path.stat().st_size if self.db_path.is_file() else 0
        return {
            "total_cards": total,
            "backends": backends,
            "dim": dominant_dim,
            "db_path": str(self.db_path),
            "db_size_bytes": db_size,
        }


# ---------------------------------------------------------------------------
# Physical-Card Micro-Fingerprint Verification
# ---------------------------------------------------------------------------


def _resize_micro(image: Image.Image) -> np.ndarray:
    arr = np.asarray(image.convert("RGB"), dtype=np.uint8)
    interp = cv2.INTER_AREA if (arr.shape[1] > _MICRO_WIDTH or arr.shape[0] > _MICRO_HEIGHT) else cv2.INTER_LINEAR
    return cv2.resize(arr, (_MICRO_WIDTH, _MICRO_HEIGHT), interpolation=interp)


def _border_color_delta_e(arr_a: np.ndarray, arr_b: np.ndarray) -> float:
    """Robust CIE LAB delta-E of the outer card border (resistant to off-center cuts).

    Compares the outer 1.5%..3.8% strip on each of the 4 sides and takes the second-smallest
    side difference: a genuine color parallel changes all 4 borders, whereas an off-center
    cut narrows at most two adjacent sides while widening the opposite two.
    """
    h, w = arr_a.shape[:2]
    y0, y1 = max(2, round(h * 0.015)), max(5, round(h * 0.038))
    x0, x1 = max(2, round(w * 0.015)), max(5, round(w * 0.038))
    lab_a = cv2.cvtColor(arr_a, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab_b = cv2.cvtColor(arr_b, cv2.COLOR_RGB2LAB).astype(np.float32)
    strips = (
        (slice(y0, y1), slice(x1, w - x1)),
        (slice(h - y1, h - y0), slice(x1, w - x1)),
        (slice(y1, h - y1), slice(x0, x1)),
        (slice(y1, h - y1), slice(w - x1, w - x0)),
    )
    diffs = []
    for rs, cs in strips:
        med_a = np.median(lab_a[rs, cs].reshape(-1, 3), axis=0)
        med_b = np.median(lab_b[rs, cs].reshape(-1, 3), axis=0)
        diffs.append(float(np.linalg.norm(med_a - med_b)))
    diffs.sort()
    return float(diffs[1])


def _valid_homography(H: np.ndarray | None, width: int, height: int) -> bool:
    if H is None or H.shape != (3, 3) or not np.all(np.isfinite(H)):
        return False
    det = float(H[0, 0] * H[1, 1] - H[0, 1] * H[1, 0])
    if not (0.55 <= det <= 1.8):
        return False
    if abs(float(H[2, 0])) > 1e-3 or abs(float(H[2, 1])) > 1e-3:
        return False
    corners = np.array([[[0.0, 0.0]], [[width, 0.0]], [[width, height]], [[0.0, height]]], dtype=np.float32)
    warped = cv2.perspectiveTransform(corners, H).reshape(4, 2)
    # Check warped card still spans sane dimensions without extreme distortion
    top_w = float(np.linalg.norm(warped[1] - warped[0]))
    bot_w = float(np.linalg.norm(warped[2] - warped[3]))
    left_h = float(np.linalg.norm(warped[3] - warped[0]))
    right_h = float(np.linalg.norm(warped[2] - warped[1]))
    if min(top_w, bot_w) < width * 0.72 or max(top_w, bot_w) > width * 1.28:
        return False
    if min(left_h, right_h) < height * 0.72 or max(left_h, right_h) > height * 1.28:
        return False
    return True


def _register_orb(
    gray_a: np.ndarray,
    gray_b: np.ndarray,
) -> tuple[np.ndarray | None, int, float, float | None]:
    """Register ``gray_b`` onto ``gray_a`` using ORB + BFMatcher ratio test + RANSAC homography."""
    orb = cv2.ORB_create(nfeatures=1500)
    kp_a, des_a = orb.detectAndCompute(gray_a, None)
    kp_b, des_b = orb.detectAndCompute(gray_b, None)
    if des_a is None or des_b is None or len(des_a) < 8 or len(des_b) < 8:
        return None, 0, 0.0, None

    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    raw = bf.knnMatch(des_b, des_a, k=2)
    good = [pair[0] for pair in raw if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
    if len(good) < 8:
        return None, 0, 0.0, None

    pts_b = np.float32([kp_b[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts_a = np.float32([kp_a[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(pts_b, pts_a, cv2.RANSAC, 4.0)
    h, w = gray_a.shape[:2]
    if mask is None or not _valid_homography(H, w, h):
        return None, 0, 0.0, None

    inlier_mask = mask.ravel().astype(bool)
    inliers = int(inlier_mask.sum())
    if inliers < 6:
        return None, 0, 0.0, None

    proj = cv2.perspectiveTransform(pts_b[inlier_mask], H)
    reproj_err = float(np.linalg.norm(proj - pts_a[inlier_mask], axis=2).mean())
    inlier_ratio = inliers / len(good)
    return H, inliers, inlier_ratio, reproj_err


def _phase_shift(gray_a: np.ndarray, gray_b: np.ndarray) -> tuple[float, float, float]:
    """Estimate sub-pixel ``(dx, dy)`` shift of interior artwork via FFT phase correlation.

    Returns ``(dx_px, dy_px, shift_norm)`` mapping ``gray_b`` onto ``gray_a``.
    """
    h, w = gray_a.shape[:2]
    y0, y1 = round(h * 0.10), round(h * 0.90)
    x0, x1 = round(w * 0.10), round(w * 0.90)
    crop_a = gray_a[y0:y1, x0:x1].astype(np.float32)
    crop_b = gray_b[y0:y1, x0:x1].astype(np.float32)
    # Apply Hann window to avoid border wraparound artifacts
    win = cv2.createHanningWindow((crop_a.shape[1], crop_a.shape[0]), cv2.CV_32F)
    (dx, dy), response = cv2.phaseCorrelate((crop_b - crop_b.mean()) * win, (crop_a - crop_a.mean()) * win)
    if response < 0.15 or not (np.isfinite(dx) and np.isfinite(dy)):
        return 0.0, 0.0, 0.0
    # Cap absurd wraparound jumps (> 18% of card dimensions)
    if abs(dx) > w * 0.18 or abs(dy) > h * 0.18:
        return 0.0, 0.0, 0.0
    return float(dx), float(dy), float(max(abs(dx) / w, abs(dy) / h))


def _centering_border_diff(img_a: Image.Image, img_b: Image.Image) -> float | None:
    """Normalized border-width difference from ``centering.measure_centering`` when measurable."""
    c_a = centering.measure_centering(img_a)
    c_b = centering.measure_centering(img_b)
    if c_a is None or c_b is None:
        return None
    wa, ha = img_a.size
    wb, hb = img_b.size
    if min(wa, ha, wb, hb) <= 0:
        return None
    diffs = (
        abs(c_a.left / wa - c_b.left / wb),
        abs(c_a.right / wa - c_b.right / wb),
        abs(c_a.top / ha - c_b.top / hb),
        abs(c_a.bottom / ha - c_b.bottom / hb),
    )
    return float(max(diffs))


def _estimate_border_median_rgb(arr: np.ndarray) -> np.ndarray:
    h, w = arr.shape[:2]
    y0, y1 = max(2, round(h * 0.02)), max(5, round(h * 0.06))
    x0, x1 = max(2, round(w * 0.02)), max(5, round(w * 0.06))
    ring = np.concatenate((
        arr[y0:y1, x1:w - x1].reshape(-1, 3),
        arr[h - y1:h - y0, x1:w - x1].reshape(-1, 3),
        arr[y1:h - y1, x0:x1].reshape(-1, 3),
        arr[y1:h - y1, w - x1:w - x0].reshape(-1, 3),
    ), axis=0)
    return np.median(ring, axis=0).astype(np.float32)


def _ssim_cov(x: np.ndarray, y: np.ndarray, c2: float) -> float:
    xf = x.astype(np.float32).ravel()
    yf = y.astype(np.float32).ravel()
    if xf.size == 0 or yf.size == 0:
        return 0.0
    xm = xf - float(xf.mean())
    ym = yf - float(yf.mean())
    vx = float(np.mean(xm * xm))
    vy = float(np.mean(ym * ym))
    cov = float(np.mean(xm * ym))
    denom = vx + vy + c2
    if denom <= 1e-12:
        return 1.0
    return float(np.clip((2.0 * cov + c2) / denom, 0.0, 1.0))


def _best_local_shift(patch_a: np.ndarray, patch_b: np.ndarray, max_shift: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """Align two corner patches within ``±max_shift`` px to tolerate tiny scan crop jitter."""
    h, w = patch_a.shape[:2]
    if h <= max_shift * 2 + 8 or w <= max_shift * 2 + 8:
        return patch_a, patch_b
    ga = cv2.cvtColor(patch_a, cv2.COLOR_RGB2GRAY).astype(np.float32)
    gb = cv2.cvtColor(patch_b, cv2.COLOR_RGB2GRAY).astype(np.float32)
    ga_c = ga - float(ga.mean())
    gb_c = gb - float(gb.mean())
    template = ga_c[max_shift:h - max_shift, max_shift:w - max_shift]
    if float(template.std()) < 2.0 or float(gb_c.std()) < 2.0:
        return (
            patch_a[max_shift:h - max_shift, max_shift:w - max_shift],
            patch_b[max_shift:h - max_shift, max_shift:w - max_shift],
        )
    res = cv2.matchTemplate(gb_c, template, cv2.TM_CCOEFF_NORMED)
    _, _, _, max_loc = cv2.minMaxLoc(res)
    sx, sy = max_loc
    th, tw = template.shape[:2]
    return (
        patch_a[max_shift:max_shift + th, max_shift:max_shift + tw],
        patch_b[sy:sy + th, sx:sx + tw],
    )


def _corner_micro_similarity(
    arr_a: np.ndarray,
    arr_b: np.ndarray,
) -> tuple[float, list[float]]:
    """Compare high-frequency Laplacian micro-textures and wear silhouettes across all 4 corners."""
    h, w = arr_a.shape[:2]
    cw = max(32, round(w * 0.16))
    ch = max(32, round(h * 0.14))
    med_a = _estimate_border_median_rgb(arr_a)
    med_b = _estimate_border_median_rgb(arr_b)

    # Normalize global contrast gently so scanner exposure differences don't skew Laplacian magnitudes
    std_a = max(12.0, float(cv2.cvtColor(arr_a, cv2.COLOR_RGB2GRAY).std()))
    std_b = max(12.0, float(cv2.cvtColor(arr_b, cv2.COLOR_RGB2GRAY).std()))
    scale_b = float(np.clip(std_a / std_b, 0.75, 1.35))

    boxes = (
        (slice(0, ch), slice(0, cw)),                 # top-left
        (slice(0, ch), slice(w - cw, w)),             # top-right
        (slice(h - ch, h), slice(0, cw)),             # bottom-left
        (slice(h - ch, h), slice(w - cw, w)),         # bottom-right
    )

    scores: list[float] = []
    for rs, cs in boxes:
        pa, pb = _best_local_shift(arr_a[rs, cs], arr_b[rs, cs], max_shift=3)

        # High-frequency Laplacian texture correlation (suppressing pixel-level sensor noise)
        ga = cv2.GaussianBlur(cv2.cvtColor(pa, cv2.COLOR_RGB2GRAY).astype(np.float32), (3, 3), 0.8)
        gb = cv2.GaussianBlur(cv2.cvtColor(pb, cv2.COLOR_RGB2GRAY).astype(np.float32), (3, 3), 0.8) * scale_b
        lap_a = cv2.Laplacian(ga, cv2.CV_32F, ksize=3)
        lap_b = cv2.Laplacian(gb, cv2.CV_32F, ksize=3)
        lap_sim = _ssim_cov(lap_a, lap_b, c2=24.0)

        # Border-relative wear silhouette comparison (catches rounded tips, chips, creases, toning)
        sil_a = cv2.GaussianBlur(pa.astype(np.float32) - med_a, (3, 3), 0.8)
        sil_b = cv2.GaussianBlur((pb.astype(np.float32) - med_b) * scale_b, (3, 3), 0.8)
        sil_sim = _ssim_cov(sil_a, sil_b, c2=50.0)

        # Localized defect penalty: catches a small sharp chip/ding confined to the very tip
        diff_mag = np.linalg.norm(sil_a - sil_b, axis=2)
        p97 = float(np.percentile(diff_mag, 97))
        # Normal sensor noise + slight JPEG shift has p97 ~ 8-22; a localized ding/wear hits 35-120+
        tip_penalty = float(np.clip((p97 - 26.0) / 75.0, 0.0, 0.55))

        corner_score = float(np.clip(0.5 * lap_sim + 0.5 * sil_sim - tip_penalty, 0.0, 1.0))
        scores.append(corner_score)

    combined = 0.55 * float(np.mean(scores)) + 0.45 * float(np.min(scores))
    return float(np.clip(combined, 0.0, 1.0)), [round(s, 4) for s in scores]


def _interior_photo_similarity(arr_a: np.ndarray, aligned_b: np.ndarray) -> float:
    """Normalized correlation of the interior artwork (15%..85%) after alignment.

    Distinguishes two different players from the same card set (which share an
    identical set border/logo template) from two scans of the same card.
    """
    h, w = arr_a.shape[:2]
    y0, y1 = round(h * 0.15), round(h * 0.85)
    x0, x1 = round(w * 0.15), round(w * 0.85)
    lab_a = cv2.cvtColor(arr_a[y0:y1, x0:x1], cv2.COLOR_RGB2LAB).astype(np.float32)
    lab_b = cv2.cvtColor(aligned_b[y0:y1, x0:x1], cv2.COLOR_RGB2LAB).astype(np.float32)
    # Downsample slightly so sub-pixel registration jitter doesn't penalize identical art
    small_a = cv2.resize(lab_a, (64, 96), interpolation=cv2.INTER_AREA)
    small_b = cv2.resize(lab_b, (64, 96), interpolation=cv2.INTER_AREA)
    corrs = []
    for ch in range(3):
        xa = small_a[:, :, ch].ravel()
        xb = small_b[:, :, ch].ravel()
        xa = xa - float(xa.mean())
        xb = xb - float(xb.mean())
        denom = float(np.linalg.norm(xa) * np.linalg.norm(xb))
        if denom > 1e-6:
            corrs.append(float(np.dot(xa, xb) / denom))
    if not corrs:
        return 0.0
    # Weight luminance structure (50%) and chroma channels (50%)
    if len(corrs) == 3:
        return float(np.clip(0.50 * corrs[0] + 0.25 * corrs[1] + 0.25 * corrs[2], -1.0, 1.0))
    return float(np.clip(np.mean(corrs), -1.0, 1.0))


def compare_physical_cards(img_a: Image.Image, img_b: Image.Image) -> dict[str, Any]:
    """Compare two card scans to decide whether they are the same physical card or different copies.

    Aligns ``img_a`` and ``img_b`` (checking 0° and 180°) via ORB + BFMatcher
    ratio test + RANSAC homography (with a resized + phase-correlation fallback
    when keypoints are sparse), then combines global embedding similarity,
    sub-pixel border/cut-offset difference, and 4-corner high-frequency
    Laplacian & wear-silhouette correlation.

    Returns a dictionary with ``verdict`` in
    ``{"same_physical_card", "different_copy", "different_card", "inconclusive"}``,
    ``confidence``, ``visual_similarity``, ``micro_match_score``,
    ``inlier_matches``, ``inlier_ratio``, ``homography_error_px``,
    ``border_alignment_diff``, ``corner_micro_similarity``, ``rotated_180``,
    ``alignment_method``, and ``reason``.
    """
    port_a = _to_portrait_rgb(img_a)
    port_b = _to_portrait_rgb(img_b)

    emb_a, _ = compute_embedding(port_a, backend=DESCRIPTOR_BACKEND)
    emb_b0, _ = compute_embedding(port_b, backend=DESCRIPTOR_BACKEND)
    emb_b180 = rotate_descriptor_180(emb_b0)
    sim_0 = float(np.clip(np.dot(emb_a, emb_b0), -1.0, 1.0))
    sim_180 = float(np.clip(np.dot(emb_a, emb_b180), -1.0, 1.0))
    rotated_180 = sim_180 > sim_0
    visual_similarity = sim_180 if rotated_180 else sim_0
    oriented_b = port_b.rotate(180) if rotated_180 else port_b

    arr_a = _resize_micro(port_a)
    arr_b = _resize_micro(oriented_b)
    gray_a = cv2.cvtColor(arr_a, cv2.COLOR_RGB2GRAY)
    gray_b = cv2.cvtColor(arr_b, cv2.COLOR_RGB2GRAY)

    H, inliers, inlier_ratio, homography_err = _register_orb(gray_a, gray_b)
    alignment_method = "orb_homography" if H is not None else "resized_fallback"
    phase_dx, phase_dy, phase_shift_norm = (0.0, 0.0, 0.0)
    if H is not None:
        aligned_b = cv2.warpPerspective(
            arr_b,
            H,
            (_MICRO_WIDTH, _MICRO_HEIGHT),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        )
    else:
        phase_dx, phase_dy, phase_shift_norm = _phase_shift(gray_a, gray_b)
        if phase_shift_norm > 0.0:
            shift_mat = np.array([[1.0, 0.0, phase_dx], [0.0, 1.0, phase_dy]], dtype=np.float32)
            aligned_b = cv2.warpAffine(
                arr_b,
                shift_mat,
                (_MICRO_WIDTH, _MICRO_HEIGHT),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
        else:
            aligned_b = arr_b

    border_delta_e = _border_color_delta_e(arr_a, arr_b)
    interior_sim = _interior_photo_similarity(arr_a, aligned_b)

    # Check whether the two scans depict completely different cards or border parallels
    strong_geom = (
        H is not None
        and inliers >= 80
        and inlier_ratio >= 0.45
        and homography_err is not None
        and homography_err <= 2.5
    )
    same_interior = interior_sim >= 0.55 or (interior_sim >= 0.42 and visual_similarity >= 0.88)
    different_parallel = border_delta_e > 26.0 and visual_similarity < 0.88
    low_visual = visual_similarity < 0.72 and not (strong_geom and interior_sim >= 0.65)
    if different_parallel or not same_interior or low_visual:
        effective_sim = max(0.0, min(visual_similarity, max(0.0, interior_sim)))
        confidence = float(np.clip(1.0 - effective_sim * 0.50, 0.65, 0.99))
        if different_parallel and interior_sim >= 0.55:
            reason = (
                f"Border color differs substantially (LAB deltaE {border_delta_e:.1f}) despite similar "
                f"interior artwork (visual similarity {visual_similarity:.2f}), indicating a different parallel."
            )
        else:
            reason = (
                f"Global visual similarity ({visual_similarity:.2f}) and aligned interior artwork correlation "
                f"({interior_sim:.2f}) indicate two different cards."
            )
        return {
            "verdict": "different_card",
            "confidence": round(confidence, 4),
            "visual_similarity": round(visual_similarity, 4),
            "micro_match_score": round(float(np.clip(effective_sim * 0.45, 0.0, 1.0)), 4),
            "inlier_matches": inliers,
            "inlier_ratio": round(inlier_ratio, 4),
            "homography_error_px": round(homography_err, 3) if homography_err is not None else None,
            "border_alignment_diff": 1.0,
            "corner_micro_similarity": 0.0,
            "corner_scores": [0.0, 0.0, 0.0, 0.0],
            "rotated_180": rotated_180,
            "alignment_method": alignment_method,
            "reason": reason,
        }

    # Estimate sub-pixel border/cut-offset difference (as fraction of card width/height)
    center_shift_norm = 0.0
    if H is not None:
        center = np.array([[[_MICRO_WIDTH / 2.0, _MICRO_HEIGHT / 2.0]]], dtype=np.float32)
        warped_center = cv2.perspectiveTransform(center, H)[0, 0]
        dx_norm = abs(float(warped_center[0]) - _MICRO_WIDTH / 2.0) / _MICRO_WIDTH
        dy_norm = abs(float(warped_center[1]) - _MICRO_HEIGHT / 2.0) / _MICRO_HEIGHT
        center_shift_norm = max(dx_norm, dy_norm)
    else:
        center_shift_norm = phase_shift_norm

    centering_diff = _centering_border_diff(port_a, oriented_b)
    if H is not None:
        # When ORB homography succeeds, it measures artwork-to-edge shift directly; also
        # incorporate direct border width comparison when both signals agree or show clear cut shift.
        border_alignment_diff = (
            max(center_shift_norm, centering_diff) if centering_diff is not None and centering_diff > 0.014
            else center_shift_norm
        )
    else:
        border_alignment_diff = (
            max(center_shift_norm, centering_diff) if centering_diff is not None else center_shift_norm
        )

    corner_sim, corner_scores = _corner_micro_similarity(arr_a, arr_b)
    min_corner = min(corner_scores)

    # Combine physical micro-fingerprint signals into micro_match_score in [0, 1]
    border_score = float(np.exp(-border_alignment_diff / 0.015))
    if H is not None and homography_err is not None:
        geom_score = float(np.clip(0.5 * min(1.0, inlier_ratio / 0.6) + 0.5 * np.exp(-homography_err / 3.0), 0.0, 1.0))
        micro_match_score = 0.45 * border_score + 0.40 * corner_sim + 0.15 * geom_score
    else:
        micro_match_score = 0.52 * border_score + 0.48 * corner_sim
    micro_match_score = float(np.clip(micro_match_score, 0.0, 1.0))

    # Verdict classification
    clear_border_shift = border_alignment_diff >= 0.012
    clear_corner_diff = corner_sim < 0.72 or min_corner < 0.62
    if clear_border_shift or clear_corner_diff or micro_match_score < 0.65:
        verdict = "different_copy"
        evidence_strength = max(
            min(1.0, border_alignment_diff / 0.025),
            min(1.0, max(0.0, 0.85 - min_corner) / 0.35),
            min(1.0, max(0.0, 0.80 - micro_match_score) / 0.35),
        )
        confidence = float(np.clip(0.58 + 0.38 * evidence_strength, 0.58, 0.96))
        details = []
        if clear_border_shift:
            details.append(f"border/cut offset differs by {border_alignment_diff * 100:.1f}%")
        if clear_corner_diff:
            details.append(f"corner micro-textures diverge (score {corner_sim:.2f}, min {min_corner:.2f})")
        if not details:
            details.append(f"overall micro-match score is low ({micro_match_score:.2f})")
        reason = (
            f"Same card design (visual similarity {visual_similarity:.2f}), but "
            f"{' and '.join(details)}, indicating two different physical copies."
        )
    elif (
        visual_similarity >= 0.85
        and border_alignment_diff <= 0.009
        and corner_sim >= 0.78
        and min_corner >= 0.70
        and micro_match_score >= 0.78
        and (homography_err is None or homography_err <= 3.5)
    ):
        verdict = "same_physical_card"
        confidence = float(np.clip(0.55 + 0.43 * (0.6 * micro_match_score + 0.4 * visual_similarity), 0.65, 0.98))
        reason = (
            f"Matching card design ({visual_similarity:.2f}), tight border alignment "
            f"({border_alignment_diff * 100:.2f}% offset), and consistent 4-corner micro-textures "
            f"({corner_sim:.2f}) indicate a rescan of the same physical card."
        )
    else:
        verdict = "inconclusive"
        confidence = float(np.clip(0.45 + 0.25 * abs(micro_match_score - 0.72), 0.40, 0.65))
        reason = (
            f"Same card design ({visual_similarity:.2f}), but physical registration signals are "
            f"borderline (border offset {border_alignment_diff * 100:.2f}%, corner match {corner_sim:.2f})."
        )

    return {
        "verdict": verdict,
        "confidence": round(confidence, 4),
        "visual_similarity": round(visual_similarity, 4),
        "micro_match_score": round(micro_match_score, 4),
        "inlier_matches": inliers,
        "inlier_ratio": round(inlier_ratio, 4),
        "homography_error_px": round(homography_err, 3) if homography_err is not None else None,
        "border_alignment_diff": round(border_alignment_diff, 5),
        "corner_micro_similarity": round(corner_sim, 4),
        "corner_scores": corner_scores,
        "rotated_180": rotated_180,
        "alignment_method": alignment_method,
        "reason": reason,
    }
