#!/usr/bin/env python3
"""Train a multi-view, weakest-link PSA 1-10 ordinal grader on any HuggingFace vision backbone.

Successor experiment to ``train_convnext_ordinal_grader.py`` (which it does not touch). It reads the same
``train.jsonl`` / ``val.jsonl`` / ``test.jsonl`` manifests and writes the same ``metrics_stream.jsonl`` events,
so ``scripts/tb_v2_watcher.py`` plots it unchanged.

What is new:

- Any HF vision backbone through ``transformers.AutoModel`` (DINOv2, ConvNeXt-V2, SigLIP, ViT...), with the
  feature size read from the backbone's config, optional gradient checkpointing, and a ``mock_tiny`` backbone
  for CPU tests that downloads nothing.
- Views: front, back, the four corners, and, when a manifest has them, the four edges (``e_top``, ``e_bot``,
  ``e_left``, ``e_right``). Cards without edge crops are masked out of the edge slots.
- ``WeakestLinkViewAggregator``: view-type and slot embeddings, one cross-view attention layer, gated attention
  pooling, and a smooth weakest-link pool (temperature LogSumExp over learned per-view defect severities) whose
  value lowers every ordinal threshold at once, so one dinged corner drags the grade down instead of being
  averaged away. Outputs 9 rank-consistent CORAL logits P(grade > k), k=1..9, and a fused embedding for
  Stage-2 ensembling.
- Loss: CORAL BCE + SmoothL1 on the expected grade + an optional same-card pairwise margin ranking loss fed by
  ``PairAwareBatchSampler``, which puts both slabs of a same-card pair into one rank's mini-batch.
- ``--phone_aug``: scanner-to-phone capture randomization (white balance, exposure, contrast, gamma, glare,
  vignette, JPEG 65-95, defocus, <=2 degree rotation / slight perspective on an expanded canvas). Nothing
  ever crops a card edge or corner. Horizontal flips swap c_tl<->c_tr, c_bl<->c_br and e_left<->e_right.
- ``--tta``: averages ordinal probabilities over original, mirrored (with the same slot swaps) and slightly
  brighter views. ``val_preds.npz`` / ``test_preds.npz`` hold ids, grades, logits, probabilities, expected
  grade, embeddings and the fitted temperature.

The module imports without torch so its pure-Python parts (augmentations, view bookkeeping, samplers,
metrics) can be tested on a Mac; training itself needs torch (the Spark containers have it).

Launch on two Sparks, e.g.::

    torchrun --nnodes 2 --nproc_per_node 1 --node_rank $RANK --master_addr $MASTER --master_port 29500 \\
        scripts/train_multiview_ordinal_grader.py --dataset_dir /work/psa_v2 --output_dir /work/runs/mv_dinov2 \\
        --backbone facebook/dinov2-large --img_size 518 --gradient_checkpointing --batch_size 4 \\
        --phone_aug --tta --pair_index /work/psa_v2/same_card_pairs.jsonl
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import inspect
import io
import json
import math
import os
import random
import re
import time
import warnings
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

# Ensure PyTorch inductor/dynamo cache lookup never fails when running in Docker as an unmapped UID (e.g. 1001)
os.environ.setdefault("USER", "nvidia")
os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", "/tmp/torchinductor")

import numpy as np  # noqa: E402
from PIL import Image, ImageEnhance, ImageFilter  # noqa: E402

try:
    import torch
    import torch.distributed as dist
    import torch.nn as nn
    import torch.nn.functional as F
    from torch.utils.data import DataLoader

    TORCH_IMPORT_ERROR: ImportError | None = None
except ImportError as _exc:  # pragma: no cover - exercised on machines without torch
    torch = None  # type: ignore[assignment]
    dist = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    F = None  # type: ignore[assignment]
    DataLoader = None  # type: ignore[assignment,misc]
    TORCH_IMPORT_ERROR = _exc

# nn.Module subclasses below still need a base class to be *defined* when torch is absent.
_ModuleBase: Any = nn.Module if nn is not None else object

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
MOCK_BACKBONE = "mock_tiny"
DEFAULT_BACKBONE = "facebook/dinov2-large"

NUM_GRADES = 10
NUM_THRESHOLDS = NUM_GRADES - 1  # CORAL thresholds: P(grade > k) for k = 1..9

FULL_VIEWS: tuple[str, ...] = ("front", "back")
CORNER_VIEWS: tuple[str, ...] = ("c_tl", "c_tr", "c_bl", "c_br")
EDGE_VIEWS: tuple[str, ...] = ("e_top", "e_bot", "e_left", "e_right")
BASE_VIEWS: tuple[str, ...] = FULL_VIEWS + CORNER_VIEWS
ALL_VIEWS: tuple[str, ...] = BASE_VIEWS + EDGE_VIEWS
VIEW_TYPE_IDS: dict[str, int] = {"front": 0, "back": 1, "corner": 2, "edge": 3}

# Manifest key aliases -> canonical view names. The live v2 builders write `paths` with tl/tr/bl/br.
VIEW_ALIASES: dict[str, str] = {
    "tl": "c_tl",
    "tr": "c_tr",
    "bl": "c_bl",
    "br": "c_br",
    "corner_tl": "c_tl",
    "corner_tr": "c_tr",
    "corner_bl": "c_bl",
    "corner_br": "c_br",
    "top": "e_top",
    "bottom": "e_bot",
    "bot": "e_bot",
    "left": "e_left",
    "right": "e_right",
    "e_bottom": "e_bot",
    "edge_top": "e_top",
    "edge_bot": "e_bot",
    "edge_bottom": "e_bot",
    "edge_left": "e_left",
    "edge_right": "e_right",
}

# Slot remaps for whole-card geometric operations, written as {new_slot: old_slot}.
HFLIP_MAP: dict[str, str] = {
    "c_tl": "c_tr",
    "c_tr": "c_tl",
    "c_bl": "c_br",
    "c_br": "c_bl",
    "e_left": "e_right",
    "e_right": "e_left",
}
VFLIP_MAP: dict[str, str] = {
    "c_tl": "c_bl",
    "c_bl": "c_tl",
    "c_tr": "c_br",
    "c_br": "c_tr",
    "e_top": "e_bot",
    "e_bot": "e_top",
}
ROT180_MAP: dict[str, str] = {
    "c_tl": "c_br",
    "c_br": "c_tl",
    "c_tr": "c_bl",
    "c_bl": "c_tr",
    "e_top": "e_bot",
    "e_bot": "e_top",
    "e_left": "e_right",
    "e_right": "e_left",
}
# 90 degrees counter-clockwise (PIL ``rotate(90)``): old TR -> new TL, old right edge -> new top edge, ...
ROT90_CCW_MAP: dict[str, str] = {
    "c_tl": "c_tr",
    "c_tr": "c_br",
    "c_br": "c_bl",
    "c_bl": "c_tl",
    "e_top": "e_right",
    "e_left": "e_top",
    "e_bot": "e_left",
    "e_right": "e_bot",
}

PHONE_JPEG_QUALITY: tuple[int, int] = (65, 95)
PHONE_MAX_ROT_DEG = 2.0
PHONE_MAX_PERSPECTIVE = 0.012  # fraction of the short side each corner may move


def require_torch() -> None:
    if torch is None:
        raise ImportError(
            "train_multiview_ordinal_grader.py needs torch for training/inference "
            f"(run it in the Spark training container): {TORCH_IMPORT_ERROR}"
        )


# ----------------------------------------------------------------------------------------------------------------
# View bookkeeping (pure Python)
# ----------------------------------------------------------------------------------------------------------------


def view_type_of(name: str) -> str:
    if name in FULL_VIEWS:
        return name
    if name in CORNER_VIEWS:
        return "corner"
    if name in EDGE_VIEWS:
        return "edge"
    raise KeyError(f"Unknown view name: {name}")


def canonical_view_name(key: str) -> str | None:
    k = str(key).strip().lower()
    if k in ALL_VIEWS:
        return k
    return VIEW_ALIASES.get(k)


def resolve_view_paths(rec: dict[str, Any]) -> dict[str, str]:
    """Map a manifest record's ``views`` (or legacy ``paths``) dict onto canonical view names."""
    raw = rec.get("views") or rec.get("paths") or {}
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        if not value:
            continue
        name = canonical_view_name(key)
        if name is not None:
            out[name] = str(value)
    return out


def has_base_views(rec: dict[str, Any]) -> bool:
    paths = resolve_view_paths(rec)
    return all(v in paths for v in BASE_VIEWS)


def has_any_edge_view(rec: dict[str, Any]) -> bool:
    paths = resolve_view_paths(rec)
    return any(v in paths for v in EDGE_VIEWS)


def decide_use_edges(mode: str, records: Sequence[dict[str, Any]]) -> bool:
    if mode == "base":
        return False
    if mode == "all":
        return True
    if mode == "auto":
        return any(has_any_edge_view(r) for r in records)
    raise ValueError(f"Unknown --views mode: {mode}")


def compose_view_maps(*maps: dict[str, str]) -> dict[str, str]:
    """Compose slot remaps applied left to right; returns {final_slot: original_slot}."""
    out = {name: name for name in ALL_VIEWS}
    for m in maps:
        out = {name: out[m.get(name, name)] for name in ALL_VIEWS}
    return {k: v for k, v in out.items() if k != v}


def remap_views(
    views: dict[str, Image.Image],
    mapping: dict[str, str],
    op: Callable[[Image.Image], Image.Image],
) -> dict[str, Image.Image]:
    """Apply a whole-card geometric op: every crop gets ``op`` and moves to the slot it lands in."""
    out: dict[str, Image.Image] = {}
    for name in ALL_VIEWS:
        src = mapping.get(name, name)
        if src in views:
            out[name] = op(views[src])
    return out


def hflip_views(views: dict[str, Image.Image]) -> dict[str, Image.Image]:
    return remap_views(views, HFLIP_MAP, lambda im: im.transpose(Image.Transpose.FLIP_LEFT_RIGHT))


def rot180_views(views: dict[str, Image.Image]) -> dict[str, Image.Image]:
    return remap_views(views, ROT180_MAP, lambda im: im.rotate(180))


def normalize_card_orientation(views: dict[str, Image.Image]) -> dict[str, Image.Image]:
    """Rotate landscape cards 90 degrees CCW so every card enters upright portrait (as the ConvNeXt trainer does).

    The front decides for the front, corner and edge crops; the back is normalized on its own.
    """
    front = views["front"]
    rest = {k: v for k, v in views.items() if k != "back"}
    if front.width > front.height:
        rest = remap_views(rest, ROT90_CCW_MAP, lambda im: im.rotate(90, expand=True))
    if "back" in views:
        back = views["back"]
        rest["back"] = back.rotate(90, expand=True) if back.width > back.height else back
    return rest


def load_card_views(dataset_dir: Path, rec: dict[str, Any], *, include_edges: bool) -> dict[str, Image.Image]:
    paths = resolve_view_paths(rec)
    names = ALL_VIEWS if include_edges else BASE_VIEWS
    views: dict[str, Image.Image] = {}
    for name in names:
        rel = paths.get(name)
        if rel is None:
            if name in BASE_VIEWS:
                raise KeyError(f"record {rec.get('id')} is missing required view {name}")
            continue
        with Image.open(dataset_dir / rel) as raw:
            views[name] = raw.convert("RGB")
    return views


# ----------------------------------------------------------------------------------------------------------------
# Scanner-to-phone capture randomization (pure numpy / PIL; never crops)
# ----------------------------------------------------------------------------------------------------------------


def border_fill_color(im: Image.Image, ring: int = 2) -> tuple[int, int, int]:
    """Mean colour of the outer ``ring`` pixels, used to pad without inventing a hard border."""
    arr = np.asarray(im.convert("RGB"), dtype=np.float32)
    r = max(1, min(ring, arr.shape[0] // 2, arr.shape[1] // 2))
    ring_px = np.concatenate(
        [arr[:r].reshape(-1, 3), arr[-r:].reshape(-1, 3), arr[:, :r].reshape(-1, 3), arr[:, -r:].reshape(-1, 3)]
    )
    mean = ring_px.mean(axis=0)
    return int(round(mean[0])), int(round(mean[1])), int(round(mean[2]))


def perspective_coeffs(dst_pts: Sequence[tuple[float, float]], src_pts: Sequence[tuple[float, float]]) -> list[float]:
    """Coefficients for PIL ``Image.transform(PERSPECTIVE)`` mapping output points ``dst`` onto input ``src``."""
    rows: list[list[float]] = []
    for (x, y), (u, v) in zip(dst_pts, src_pts, strict=True):
        rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
    a = np.asarray(rows, dtype=np.float64)
    b = np.asarray(src_pts, dtype=np.float64).reshape(8)
    return [float(c) for c in np.linalg.solve(a, b)]


def jitter_geometry(
    im: Image.Image,
    rng: random.Random,
    *,
    max_rot_deg: float = PHONE_MAX_ROT_DEG,
    max_persp: float = PHONE_MAX_PERSPECTIVE,
    fill: tuple[int, int, int] | None = None,
) -> Image.Image:
    """Tiny rotation + perspective onto an expanded canvas, so every original pixel stays inside the output.

    The four image corners are moved (rotation about the centre plus a small per-corner jitter) and the canvas
    is grown to the bounding box of where they land, plus a 1 px margin; empty canvas is filled with the
    image's own border colour. Nothing is cropped.
    """
    w, h = im.size
    rot = math.radians(rng.uniform(-1.0, 1.0) * min(abs(max_rot_deg), PHONE_MAX_ROT_DEG))
    jit = max(0.0, max_persp) * min(w, h)
    cx, cy = w / 2.0, h / 2.0
    cos_t, sin_t = math.cos(rot), math.sin(rot)
    src = [(0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h))]
    dst: list[tuple[float, float]] = []
    for x, y in src:
        dx, dy = x - cx, y - cy
        dst.append(
            (
                cx + dx * cos_t - dy * sin_t + rng.uniform(-jit, jit),
                cy + dx * sin_t + dy * cos_t + rng.uniform(-jit, jit),
            )
        )
    margin = 1.0
    min_x = min(p[0] for p in dst)
    min_y = min(p[1] for p in dst)
    dst = [(x - min_x + margin, y - min_y + margin) for x, y in dst]
    out_w = int(math.ceil(max(p[0] for p in dst) + margin))
    out_h = int(math.ceil(max(p[1] for p in dst) + margin))
    coeffs = perspective_coeffs(dst, src)
    color = fill if fill is not None else border_fill_color(im)
    return im.transform(
        (out_w, out_h),
        Image.Transform.PERSPECTIVE,
        coeffs,
        resample=Image.Resampling.BICUBIC,
        fillcolor=color,
    )


def sample_phone_params(rng: random.Random) -> dict[str, float]:
    """Card-level capture conditions shared by every view of one card (same phone, same lamp)."""
    return {
        "temp": rng.uniform(-0.06, 0.06),
        "brightness": rng.uniform(0.85, 1.15),
        "contrast": rng.uniform(0.85, 1.15),
        "gamma": rng.uniform(0.85, 1.18),
        "glare_p": 0.35,
        "vignette_p": 0.35,
        "jpeg_p": 0.6,
        "blur_p": 0.3,
        "geom_p": 0.5,
    }


def apply_phone_capture(im: Image.Image, params: dict[str, float], rng: random.Random) -> Image.Image:
    """Photometric phone-capture look plus optional tiny geometry; per-view glare/blur/JPEG draws."""
    arr = np.asarray(im.convert("RGB"), dtype=np.float32)
    h, w = arr.shape[:2]
    t = float(params.get("temp", 0.0))
    arr = arr * np.asarray([1.0 + t, 1.0, 1.0 - t], dtype=np.float32)
    arr = arr * float(params.get("brightness", 1.0))
    mean = float(arr.mean())
    arr = (arr - mean) * float(params.get("contrast", 1.0)) + mean
    arr = np.clip(arr, 0.0, 255.0)
    arr = 255.0 * np.power(arr / 255.0, float(params.get("gamma", 1.0)))

    yy, xx = np.ogrid[0:h, 0:w]
    yy = yy.astype(np.float32)
    xx = xx.astype(np.float32)
    if rng.random() < float(params.get("glare_p", 0.0)):
        gx, gy = rng.uniform(0, w), rng.uniform(0, h)
        sigma = rng.uniform(0.08, 0.30) * max(h, w)
        strength = rng.uniform(0.05, 0.25)
        glare = strength * np.exp(-((xx - gx) ** 2 + (yy - gy) ** 2) / (2.0 * sigma * sigma))
        arr = arr + (255.0 - arr) * glare[..., None]
    if rng.random() < float(params.get("vignette_p", 0.0)):
        strength = rng.uniform(0.05, 0.18)
        r2 = ((xx - w / 2.0) / max(w / 2.0, 1.0)) ** 2 + ((yy - h / 2.0) / max(h / 2.0, 1.0)) ** 2
        arr = arr * (1.0 - strength * np.clip(r2 / 2.0, 0.0, 1.0))[..., None]
    out = Image.fromarray(np.clip(arr + 0.5, 0.0, 255.0).astype(np.uint8), mode="RGB")

    if rng.random() < float(params.get("blur_p", 0.0)):
        out = out.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.3, 1.1)))
    if rng.random() < float(params.get("jpeg_p", 0.0)):
        quality = rng.randint(*PHONE_JPEG_QUALITY)
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=quality)
        buf.seek(0)
        with Image.open(buf) as reloaded:
            out = reloaded.convert("RGB")
    if rng.random() < float(params.get("geom_p", 0.0)):
        out = jitter_geometry(out, rng)
    return out


def augment_card_views(
    views: dict[str, Image.Image],
    rng: random.Random,
    *,
    hflip_p: float = 0.5,
    rot180_p: float = 0.5,
    scanner_jitter: bool = True,
    phone_aug: bool = False,
    phone_aug_p: float = 0.8,
) -> dict[str, Image.Image]:
    """Grade-preserving training augmentations for one card's views."""
    if rng.random() < hflip_p:
        views = hflip_views(views)
    if rng.random() < rot180_p:
        views = rot180_views(views)
    if scanner_jitter:
        bf, cf, sf = rng.uniform(0.92, 1.08), rng.uniform(0.92, 1.08), rng.uniform(0.95, 1.05)

        def jitter(im: Image.Image) -> Image.Image:
            im = ImageEnhance.Brightness(im).enhance(bf)
            im = ImageEnhance.Contrast(im).enhance(cf)
            return ImageEnhance.Color(im).enhance(sf)

        views = {k: jitter(v) for k, v in views.items()}
    if phone_aug and rng.random() < phone_aug_p:
        params = sample_phone_params(rng)
        views = {k: apply_phone_capture(v, params, rng) for k, v in views.items()}
    return views


# ----------------------------------------------------------------------------------------------------------------
# Tensorization and test-time augmentation (numpy here, works on torch tensors too)
# ----------------------------------------------------------------------------------------------------------------


def resolve_sizes(args: argparse.Namespace) -> dict[str, tuple[int, int]]:
    """Input sizes (H, W) per view group. ``--img_size`` is the corner/edge base and the full-card width."""
    s = int(args.img_size)
    full_w = int(args.full_w) if args.full_w else s
    full_h = int(args.full_h) if args.full_h else int(round(full_w * 4 / 3))
    corner = int(args.corner_size) if args.corner_size else s
    edge_h = int(args.edge_h) if args.edge_h else max(16, s // 3)
    edge_w = int(args.edge_w) if args.edge_w else max(32, (s * 3) // 2)
    return {"full": (full_h, full_w), "corner": (corner, corner), "edge": (edge_h, edge_w)}


def pil_to_norm_array(
    im: Image.Image, size_hw: tuple[int, int], mean: Sequence[float], std: Sequence[float]
) -> np.ndarray:
    h, w = size_hw
    im = im.convert("RGB")
    if im.size != (w, h):
        im = im.resize((w, h), Image.Resampling.LANCZOS)
    arr = np.asarray(im, dtype=np.float32) / 255.0
    arr = (arr - np.asarray(mean, dtype=np.float32)) / np.asarray(std, dtype=np.float32)
    return np.ascontiguousarray(arr.transpose(2, 0, 1))


def views_to_arrays(
    views: dict[str, Image.Image],
    sizes: dict[str, tuple[int, int]],
    mean: Sequence[float],
    std: Sequence[float],
    *,
    use_edges: bool,
) -> dict[str, np.ndarray]:
    """Stack views into fixed groups: full (2,3,H,W), corners (4,3,S,S), edges (4,3,eh,ew) + edge_mask (4,).

    Side edges (e_left/e_right) are rotated 90 degrees CCW so all four edges share one horizontal strip shape.
    """
    out = {
        "full": np.stack([pil_to_norm_array(views[v], sizes["full"], mean, std) for v in FULL_VIEWS]),
        "corners": np.stack([pil_to_norm_array(views[v], sizes["corner"], mean, std) for v in CORNER_VIEWS]),
    }
    if use_edges:
        eh, ew = sizes["edge"]
        edges = np.zeros((len(EDGE_VIEWS), 3, eh, ew), dtype=np.float32)
        mask = np.zeros((len(EDGE_VIEWS),), dtype=bool)
        for i, name in enumerate(EDGE_VIEWS):
            im = views.get(name)
            if im is None:
                continue
            if name in ("e_left", "e_right"):
                im = im.rotate(90, expand=True)
            edges[i] = pil_to_norm_array(im, (eh, ew), mean, std)
            mask[i] = True
        out["edges"] = edges
        out["edge_mask"] = mask
    return out


def _flip(x: Any, axis: int) -> Any:
    if isinstance(x, np.ndarray):
        return np.flip(x, axis=axis)
    return x.flip(axis)


def _cat(xs: Sequence[Any], axis: int) -> Any:
    if isinstance(xs[0], np.ndarray):
        return np.concatenate(xs, axis=axis)
    return torch.cat(list(xs), dim=axis)


def tta_hflip_views(full: Any, corners: Any, edges: Any = None, edge_mask: Any = None) -> tuple[Any, Any, Any, Any]:
    """Mirror a batch already in model layout (numpy or torch), swapping c_tl<->c_tr, c_bl<->c_br, e_left<->e_right.

    full: (B,2,3,H,W); corners: (B,4,3,S,S) in c_tl,c_tr,c_bl,c_br order; edges: (B,4,3,eh,ew) in
    e_top,e_bot,e_left,e_right order with the side edges stored rotated 90 CCW, which turns their mirror into a
    vertical flip of the stored strip.
    """
    full_f = _flip(full, -1)
    corners_f = _flip(corners[:, [1, 0, 3, 2]], -1)
    edges_f = None
    mask_f = None
    if edges is not None:
        e = edges[:, [0, 1, 3, 2]]
        edges_f = _cat([_flip(e[:, :2], -1), _flip(e[:, 2:], -2)], 1)
    if edge_mask is not None:
        mask_f = edge_mask[:, [0, 1, 3, 2]]
    return full_f, corners_f, edges_f, mask_f


def tta_brightness(x: Any, factor: float, mean: Sequence[float], std: Sequence[float]) -> Any:
    """Brighten an already-normalized tensor (..., 3, H, W) by ``factor`` in pixel space."""
    mean_t = torch.tensor(mean, dtype=x.dtype, device=x.device).view(3, 1, 1)
    std_t = torch.tensor(std, dtype=x.dtype, device=x.device).view(3, 1, 1)
    raw = (x * std_t + mean_t) * factor
    return (raw.clamp(0.0, 1.0) - mean_t) / std_t


# ----------------------------------------------------------------------------------------------------------------
# Ordinal maths and metrics (numpy)
# ----------------------------------------------------------------------------------------------------------------


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return np.where(z >= 0, 1.0 / (1.0 + np.exp(-np.abs(z))), np.exp(-np.abs(z)) / (1.0 + np.exp(-np.abs(z))))


def _bce_with_logits(z: np.ndarray, y: np.ndarray) -> float:
    return float(np.mean(np.maximum(z, 0) - z * y + np.log1p(np.exp(-np.abs(z)))))


def ordinal_targets(grades: np.ndarray) -> np.ndarray:
    """(N,) grades 1..10 -> (N, 9) binary targets [grade > k for k=1..9] (== grade >= k+1)."""
    thresholds = np.arange(2, NUM_GRADES + 1)[None, :]
    return (np.asarray(grades)[:, None] >= thresholds).astype(np.float64)


def cumulative_logits_to_probs(logits: np.ndarray, temperature: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """(N,9) cumulative logits -> (N,10) grade probabilities and (N,) expected grade."""
    z = np.asarray(logits, dtype=np.float64) / max(float(temperature), 1e-4)
    cum = np.minimum.accumulate(_sigmoid(z), axis=1)
    n = cum.shape[0]
    padded = np.concatenate([np.ones((n, 1)), cum, np.zeros((n, 1))], axis=1)
    probs = np.clip(padded[:, :-1] - padded[:, 1:], 0.0, None)
    probs = probs / np.clip(probs.sum(axis=1, keepdims=True), 1e-8, None)
    expected = probs @ np.arange(1, NUM_GRADES + 1, dtype=np.float64)
    return probs, expected


def fit_temperature(logits: np.ndarray, grades: np.ndarray) -> float:
    """Post-hoc scalar temperature on the cumulative logits that minimizes validation BCE (grid 0.5..2.5)."""
    if len(grades) == 0:
        return 1.0
    z = np.asarray(logits, dtype=np.float64)
    y = ordinal_targets(np.asarray(grades))
    best_t, best_loss = 1.0, float("inf")
    for t in np.linspace(0.5, 2.5, 41):
        loss = _bce_with_logits(z / float(t), y)
        if loss < best_loss:
            best_loss, best_t = loss, float(t)
    return round(best_t, 3)


def _group_mae(keys: Sequence[Any], errs: np.ndarray) -> dict[Any, dict[str, float]]:
    groups: dict[Any, list[float]] = defaultdict(list)
    for k, e in zip(keys, errs.tolist(), strict=True):
        groups[k].append(e)
    return {k: {"n": len(v), "mae": round(sum(v) / len(v), 3)} for k, v in groups.items()}


def summarize_predictions(
    logits: np.ndarray,
    grades: np.ndarray,
    sports: Sequence[str],
    sources: Sequence[str],
    *,
    temperature: float = 1.0,
    tag: str = "val",
    elapsed_s: float = 0.0,
) -> dict[str, Any]:
    """Same metric keys as the ConvNeXt trainer (so tb_v2_watcher plots both)."""
    grades = np.asarray(grades, dtype=np.int64)
    n = int(len(grades))
    base: dict[str, Any] = {"tag": tag, "n": n, "temperature": temperature, "elapsed_s": round(elapsed_s, 1)}
    if n == 0:
        return {**base, "per_grade_mae": {}, "per_source_mae": {}, "per_sport_mae": {}}
    probs, expected = cumulative_logits_to_probs(logits, temperature)
    pred_int = np.clip(np.rint(expected), 1, NUM_GRADES).astype(np.int64)
    err_cont = np.abs(expected - grades)
    err_int = np.abs(pred_int - grades).astype(np.float64)

    p6_10 = np.stack([probs[:, :6].sum(axis=1), probs[:, 6], probs[:, 7], probs[:, 8], probs[:, 9]], axis=1)
    y_bucket = np.clip(grades, 6, None) - 6
    onehot = np.eye(5)[y_bucket]
    brier = float(((p6_10 - onehot) ** 2).sum(axis=1).mean())

    by_sport = _group_mae([str(s) for s in sports], err_cont)
    by_grade = _group_mae([int(g) for g in grades], err_cont)
    src_keys = [str(s) if s else "" for s in sources]
    by_source = _group_mae(src_keys, err_cont)
    by_source.pop("", None)
    return {
        **base,
        "mae_cont": round(float(err_cont.mean()), 4),
        "mae_int": round(float(err_int.mean()), 4),
        "rmse_cont": round(float(np.sqrt(((expected - grades) ** 2).mean())), 4),
        "exact_acc": round(float((pred_int == grades).mean()), 4),
        "within1_acc": round(float((err_int <= 1).mean()), 4),
        "brier_psa6_10": round(brier, 4),
        "per_sport_mae": dict(sorted(by_sport.items(), key=lambda kv: -kv[1]["n"])),
        "per_grade_mae": {str(g): v for g, v in sorted(by_grade.items())},
        "per_source_mae": dict(sorted(by_source.items(), key=lambda kv: -kv[1]["n"])),
    }


def save_predictions_npz(
    path: Path,
    *,
    ids: Sequence[str],
    grades: np.ndarray,
    sources: Sequence[str],
    sports: Sequence[str],
    logits: np.ndarray,
    embeddings: np.ndarray,
    temperature: float,
) -> None:
    """Stage-2 handoff: everything a downstream ensemble / CV fusion needs, aligned row by row."""
    logits = np.asarray(logits, dtype=np.float32).reshape(-1, NUM_THRESHOLDS)
    probs, expected = cumulative_logits_to_probs(logits, temperature)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(
        path,
        ids=np.asarray([str(i) for i in ids]),
        grades=np.asarray(grades, dtype=np.int64),
        sources=np.asarray([str(s) for s in sources]),
        sports=np.asarray([str(s) for s in sports]),
        logits=logits,
        probs=probs.astype(np.float32),
        pred_cont=expected.astype(np.float32),
        embeddings=np.asarray(embeddings, dtype=np.float32),
        temperature=np.asarray(float(temperature), dtype=np.float32),
    )


def compute_grade_weights(grades: Sequence[int], power: float = 0.5) -> list[float]:
    counts = Counter(int(g) for g in grades)
    return [1.0 / (counts[int(g)] ** power) for g in grades]


def prior_threshold_logits(grades: Sequence[int], power: float = 0.5) -> np.ndarray:
    """logit P(grade > k) under the grade-balanced sampling distribution (Laplace-smoothed), k=1..9."""
    counts = Counter(int(g) for g in grades)
    mass = np.asarray([(counts.get(g, 0) + 1.0) ** (1.0 - power) for g in range(1, NUM_GRADES + 1)])
    p = mass / mass.sum()
    survival = np.clip(1.0 - np.cumsum(p)[:-1], 1e-4, 1 - 1e-4)
    return np.log(survival / (1.0 - survival))


def inv_softplus(x: float) -> float:
    x = max(float(x), 1e-6)
    return x + math.log(-math.expm1(-x))


def infer_hidden_dim(config: Any) -> int:
    """Backbone feature width: ``hidden_sizes[-1]`` (ConvNeXt-style) or ``hidden_size`` (ViT-style)."""
    for cfg in (config, getattr(config, "vision_config", None)):
        if cfg is None:
            continue
        sizes = getattr(cfg, "hidden_sizes", None)
        if sizes:
            return int(sizes[-1])
        size = getattr(cfg, "hidden_size", None)
        if size:
            return int(size)
    raise ValueError(f"Cannot infer hidden size from backbone config {type(config).__name__}")


# ----------------------------------------------------------------------------------------------------------------
# Same-card pairs and the pair-aware distributed batch sampler (pure Python + numpy)
# ----------------------------------------------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_pair_index(
    lines: Sequence[dict[str, Any]], records: Sequence[dict[str, Any]]
) -> tuple[list[tuple[int, int]], dict[int, int]]:
    """Resolve same-card pairs onto record indices of one split.

    Returns ``(pairs, cluster)``: ``pairs`` are (low_idx, high_idx) with strictly lower/higher manifest grade;
    ``cluster`` maps each paired record index to a same-card group id (union of pair edges and ``issue_key``).
    Pairs naming ids outside this split (e.g. val/test slabs) are dropped, so nothing leaks across splits.
    Manifest grades win over the grades written in the pair file.
    """
    id_to_idx = {str(r["id"]): i for i, r in enumerate(records)}
    grades = [int(r["grade"]) for r in records]
    parent: dict[int, int] = {}

    def find(a: int) -> int:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    pairs: set[tuple[int, int]] = set()
    issue_groups: dict[str, list[int]] = defaultdict(list)
    for obj in lines:
        a = id_to_idx.get(str(obj.get("low_id")))
        b = id_to_idx.get(str(obj.get("high_id")))
        if a is None or b is None or a == b:
            continue
        union(a, b)
        key = obj.get("issue_key")
        if key:
            issue_groups[str(key)].extend((a, b))
        if grades[a] == grades[b]:
            continue
        lo, hi = (a, b) if grades[a] < grades[b] else (b, a)
        pairs.add((lo, hi))
    for members in issue_groups.values():
        for m in members[1:]:
            union(members[0], m)
    cluster = {idx: find(idx) for idx in list(parent)}
    return sorted(pairs), cluster


def find_batch_pairs(
    indices: Sequence[int],
    grades: Sequence[int],
    cluster: dict[int, int],
    allowed: set[tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """Positions (lo_pos, hi_pos) of every same-card, different-grade couple inside one mini-batch."""
    by_cluster: dict[int, list[int]] = defaultdict(list)
    for pos, idx in enumerate(indices):
        c = cluster.get(int(idx))
        if c is not None:
            by_cluster[c].append(pos)
    out: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for positions in by_cluster.values():
        for i, pa in enumerate(positions):
            for pb in positions[i + 1 :]:
                ga, gb = int(grades[pa]), int(grades[pb])
                if ga == gb or int(indices[pa]) == int(indices[pb]):
                    continue
                pair = (pa, pb) if ga < gb else (pb, pa)
                if allowed is not None and (indices[pair[0]], indices[pair[1]]) not in allowed:
                    continue
                if pair not in seen:
                    seen.add(pair)
                    out.append(pair)
    return out


class PairAwareBatchSampler:
    """Grade-balanced, DDP-sharded batch sampler that injects same-card (low, high) pairs into mini-batches.

    Every rank builds the same global list of batches from ``seed + epoch`` and keeps every
    ``num_replicas``-th one, so ranks never need to talk. Each batch holds on average
    ``batch_size * pair_ratio / 2`` complete pairs (both slabs in the same batch, hence on the same rank);
    the rest are grade-balanced draws (weight ``count ** -power``). With no pairs it is a plain distributed
    grade-balanced batch sampler. Pass it to ``DataLoader(batch_sampler=...)``.
    """

    def __init__(
        self,
        grades: Sequence[int],
        *,
        batch_size: int,
        num_replicas: int = 1,
        rank: int = 0,
        pairs: Sequence[tuple[int, int]] = (),
        pair_ratio: float = 0.25,
        power: float = 0.5,
        seed: int = 42,
    ) -> None:
        if num_replicas <= 0:
            raise ValueError(f"num_replicas must be positive, got {num_replicas}")
        if rank < 0 or rank >= num_replicas:
            raise ValueError(f"rank must be in [0, {num_replicas}), got {rank}")
        if batch_size <= 0:
            raise ValueError(f"batch_size must be positive, got {batch_size}")
        if not 0.0 <= pair_ratio <= 1.0:
            raise ValueError(f"pair_ratio must be in [0, 1], got {pair_ratio}")
        if len(grades) == 0:
            raise ValueError("PairAwareBatchSampler needs at least one record")
        self.n = len(grades)
        self.batch_size = int(batch_size)
        self.num_replicas = int(num_replicas)
        self.rank = int(rank)
        self.pairs = [(int(a), int(b)) for a, b in pairs]
        self.pair_ratio = float(pair_ratio) if self.pairs else 0.0
        self.seed = int(seed)
        self.epoch = 0
        w = np.asarray(compute_grade_weights(grades, power=power), dtype=np.float64)
        self.weights = w / w.sum()
        self.num_batches = max(1, math.ceil(self.n / self.num_replicas) // self.batch_size)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def global_batches(self) -> list[list[int]]:
        rng = np.random.default_rng(self.seed + self.epoch)
        total = self.num_batches * self.num_replicas
        mean_pairs = self.batch_size * self.pair_ratio / 2.0
        max_pairs = self.batch_size // 2
        batches: list[list[int]] = []
        for _ in range(total):
            n_pairs = 0
            if mean_pairs > 0 and max_pairs > 0:
                n_pairs = int(math.floor(mean_pairs)) + int(rng.random() < (mean_pairs - math.floor(mean_pairs)))
                n_pairs = min(n_pairs, max_pairs)
            batch: list[int] = []
            if n_pairs:
                for j in rng.integers(0, len(self.pairs), size=n_pairs).tolist():
                    batch.extend(self.pairs[j])
            fill = self.batch_size - len(batch)
            if fill:
                batch.extend(rng.choice(self.n, size=fill, replace=True, p=self.weights).tolist())
            batches.append([int(i) for i in rng.permutation(batch).tolist()])
        return batches

    def __iter__(self) -> Iterator[list[int]]:
        return iter(self.global_batches()[self.rank :: self.num_replicas])

    def __len__(self) -> int:
        return self.num_batches


# ----------------------------------------------------------------------------------------------------------------
# Dataset
# ----------------------------------------------------------------------------------------------------------------


class MultiViewPsaDataset:
    """Loads every view of a card, applies grade-preserving (and optionally phone) augmentation, tensorizes."""

    def __init__(
        self,
        dataset_dir: Path,
        records: Sequence[dict[str, Any]],
        *,
        sizes: dict[str, tuple[int, int]],
        mean: Sequence[float] = IMAGENET_MEAN,
        std: Sequence[float] = IMAGENET_STD,
        use_edges: bool = False,
        augment: bool = False,
        phone_aug: bool = False,
        phone_aug_p: float = 0.8,
        rot180: bool = True,
    ) -> None:
        self.dataset_dir = Path(dataset_dir)
        self.records = list(records)
        self.sizes = sizes
        self.mean = tuple(mean)
        self.std = tuple(std)
        self.use_edges = use_edges
        self.augment = augment
        self.phone_aug = phone_aug
        self.phone_aug_p = phone_aug_p
        self.rot180 = rot180

    def __len__(self) -> int:
        return len(self.records)

    def prepare_views(self, idx: int, rng: random.Random | None = None) -> dict[str, Image.Image]:
        rec = self.records[idx]
        views = normalize_card_orientation(load_card_views(self.dataset_dir, rec, include_edges=self.use_edges))
        if self.augment:
            # torch seeds Python's `random` per DataLoader worker, so draw this item's generator from it.
            rng = rng or random.Random(random.getrandbits(64))
            views = augment_card_views(
                views,
                rng,
                rot180_p=0.5 if self.rot180 else 0.0,
                phone_aug=self.phone_aug,
                phone_aug_p=self.phone_aug_p,
            )
        return views

    def __getitem__(self, idx: int) -> dict[str, Any]:
        require_torch()
        rec = self.records[idx]
        arrays = views_to_arrays(self.prepare_views(idx), self.sizes, self.mean, self.std, use_edges=self.use_edges)
        source = rec.get("source")
        item: dict[str, Any] = {
            "full": torch.from_numpy(arrays["full"]),
            "corners": torch.from_numpy(arrays["corners"]),
            "grade": torch.tensor(int(rec["grade"]), dtype=torch.long),
            "index": idx,
            "id": str(rec["id"]),
            "sport": str(rec.get("sport") or ""),
            "source": "" if source is None else str(source),
        }
        if self.use_edges:
            item["edges"] = torch.from_numpy(arrays["edges"])
            item["edge_mask"] = torch.from_numpy(arrays["edge_mask"])
        return item


# ----------------------------------------------------------------------------------------------------------------
# Model
# ----------------------------------------------------------------------------------------------------------------


class TinyMockBackbone(_ModuleBase):
    """Two-conv stand-in for unit tests: no download, any input size >= 8 px."""

    def __init__(self, hidden: int = 32) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv2d(3, 16, kernel_size=4, stride=4),
            nn.GELU(),
            nn.Conv2d(16, hidden, kernel_size=3, stride=2, padding=1),
            nn.GELU(),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        f = self.net(x)
        return torch.cat([f.mean(dim=(2, 3)), f.amax(dim=(2, 3))], dim=1)


def checkpoint_blocks(blocks: Any) -> int:
    """Wrap each block's forward in non-reentrant activation checkpointing (only while training with grads)."""
    from torch.utils.checkpoint import checkpoint

    n = 0
    for blk in blocks:
        orig = blk.forward

        def fwd(*a: Any, _orig: Callable[..., Any] = orig, _blk: Any = blk, **k: Any) -> Any:
            if _blk.training and torch.is_grad_enabled():
                return checkpoint(_orig, *a, use_reentrant=False, **k)
            return _orig(*a, **k)

        blk.forward = fwd
        n += 1
    return n


def enable_gradient_checkpointing(model: Any) -> str:
    """Turn on activation checkpointing; returns how ("hf", "stages" or "none").

    Uses the model's own switch when it has one (DINOv2, SigLIP, ViT; transformers v5 renamed it
    ``activation_checkpointing_enable``), else checkpoints ``encoder.stages`` / ``encoder.layer`` blocks
    directly (HF ConvNeXt-V2 has no switch of its own).
    """
    if getattr(model, "supports_gradient_checkpointing", False):
        # Non-reentrant checkpointing is the DDP-safe variant: the shared backbone runs 2-3 times per step.
        non_reentrant = {"use_reentrant": False}
        if hasattr(model, "activation_checkpointing_enable"):
            model.activation_checkpointing_enable(activation_checkpointing_kwargs=non_reentrant)
        else:
            try:
                model.gradient_checkpointing_enable(gradient_checkpointing_kwargs=non_reentrant)
            except TypeError:  # very old transformers: reentrant only
                warnings.warn("transformers too old for non-reentrant checkpointing; DDP may fail", stacklevel=2)
                model.gradient_checkpointing_enable()
        return "hf"
    encoder = getattr(model, "encoder", None)
    for attr in ("stages", "layer", "layers"):
        blocks = getattr(encoder, attr, None)
        if blocks is not None and len(blocks) > 0:
            checkpoint_blocks(blocks)
            return "stages"
    warnings.warn(f"{type(model).__name__}: no way to enable gradient checkpointing; ignoring", stacklevel=2)
    return "none"


def pool_backbone_output(out: Any) -> torch.Tensor:
    """[global, local] features: CNN maps -> [pooled, spatial max]; ViT tokens -> [CLS/pooled, token mean]."""
    hidden = out.last_hidden_state
    pooled = getattr(out, "pooler_output", None)
    if hidden.dim() == 4:
        glob = pooled.flatten(1) if pooled is not None else hidden.mean(dim=(2, 3))
        local = hidden.amax(dim=(2, 3))
    elif hidden.dim() == 3:
        glob = pooled if (pooled is not None and pooled.dim() == 2) else hidden[:, 0]
        local = hidden.mean(dim=1)
    else:
        raise ValueError(f"Unexpected backbone output rank {hidden.dim()}")
    return torch.cat([glob, local], dim=1)


class VisionBackbone(_ModuleBase):
    """Shared encoder for every view. ``feat_dim`` is twice the backbone's hidden width ([global, local])."""

    def __init__(self, name: str, *, gradient_checkpointing: bool = False) -> None:
        super().__init__()
        self.name = name
        self.accepts_interp = False
        self.checkpointing = "none"
        if name == MOCK_BACKBONE:
            self.mock = TinyMockBackbone(hidden=32)
            self.model = None
            self.hidden_dim = 32
        else:
            from transformers import AutoModel

            model = AutoModel.from_pretrained(name)
            if hasattr(model, "vision_model"):  # CLIP / SigLIP: keep the image tower only
                if gradient_checkpointing:  # switch lives on the PreTrainedModel, before we take the tower
                    self.checkpointing = enable_gradient_checkpointing(model)
                model = model.vision_model
            elif gradient_checkpointing:
                self.checkpointing = enable_gradient_checkpointing(model)
            self.mock = None
            self.model = model
            self.hidden_dim = infer_hidden_dim(model.config)
            self.accepts_interp = "interpolate_pos_encoding" in inspect.signature(model.forward).parameters
            # DINOv2/ViT mask tokens only take part in masked pre-training; DDP rejects params without grads.
            for pname, p in model.named_parameters():
                if "mask_token" in pname:
                    p.requires_grad_(False)
        self.feat_dim = 2 * self.hidden_dim

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.mock is not None:
            return self.mock(x)
        kwargs = {"interpolate_pos_encoding": True} if self.accepts_interp else {}
        return pool_backbone_output(self.model(pixel_values=x, **kwargs))


class WeakestLinkViewAggregator(_ModuleBase):
    """Fuse per-view features into rank-consistent CORAL logits with an explicit weakest-link path.

    Per view: project, add a view-type embedding (front/back/corner/edge) and a slot embedding (which corner),
    then one pre-norm transformer layer lets views compare notes (e.g. front vs back centering). Three pools:

    - gated attention pooling (Ilse et al. 2018) - what the card looks like overall;
    - defect-salience pooling - a learned severity per view, softmax(severity / tau) weights the views' defect
      features, and ``tau * logsumexp(severity / tau)`` (a smooth max) is the card's weakest-link severity;
    - front/back context - mean of the two full-card views.

    The fused embedding feeds a CORAL head (shared weights, ordered biases ``b0 - cumsum(softplus(d))``), and
    the weakest-link severity is subtracted from all 9 thresholds with a learned positive gain. Because one
    shift moves every threshold, the logits stay monotone and the grade follows the worst view.
    """

    def __init__(
        self,
        feat_dim: int,
        *,
        hidden_dim: int = 512,
        embed_dim: int = 512,
        num_slots: int = len(ALL_VIEWS),
        num_view_types: int = len(VIEW_TYPE_IDS),
        num_thresholds: int = NUM_THRESHOLDS,
        fusion_layers: int = 1,
        num_heads: int = 8,
        dropout: float = 0.2,
        init_tau: float = 0.5,
        init_gain: float = 0.5,
    ) -> None:
        super().__init__()
        if hidden_dim % num_heads:
            num_heads = 1
        self.in_proj = nn.Sequential(
            nn.LayerNorm(feat_dim), nn.Linear(feat_dim, hidden_dim), nn.GELU(), nn.Dropout(dropout * 0.5)
        )
        self.view_type_emb = nn.Embedding(num_view_types, hidden_dim)
        self.slot_emb = nn.Embedding(num_slots, hidden_dim)
        nn.init.normal_(self.view_type_emb.weight, std=0.02)
        nn.init.normal_(self.slot_emb.weight, std=0.02)
        self.view_mixer = None
        if fusion_layers > 0:
            layer = nn.TransformerEncoderLayer(
                hidden_dim,
                num_heads,
                dim_feedforward=hidden_dim * 2,
                dropout=dropout * 0.5,
                activation="gelu",
                batch_first=True,
                norm_first=True,
            )
            self.view_mixer = nn.TransformerEncoder(layer, fusion_layers, enable_nested_tensor=False)
        self.norm = nn.LayerNorm(hidden_dim)
        half = max(1, hidden_dim // 2)
        self.attn_v = nn.Linear(hidden_dim, half)
        self.attn_u = nn.Linear(hidden_dim, half)
        self.attn_w = nn.Linear(half, 1)
        self.severity = nn.Sequential(nn.Linear(hidden_dim, half), nn.GELU(), nn.Linear(half, 1))
        self.defect_value = nn.Linear(hidden_dim, hidden_dim)
        self.raw_tau = nn.Parameter(torch.tensor(inv_softplus(max(init_tau - 0.05, 1e-3))))
        self.raw_gain = nn.Parameter(torch.tensor(inv_softplus(init_gain)))
        self.fuse = nn.Sequential(
            nn.LayerNorm(3 * hidden_dim),
            nn.Dropout(dropout),
            nn.Linear(3 * hidden_dim, embed_dim),
            nn.GELU(),
            nn.LayerNorm(embed_dim),
        )
        self.head_dropout = nn.Dropout(dropout * 0.5)
        self.coral_fc = nn.Linear(embed_dim, 1, bias=False)
        self.coral_b0 = nn.Parameter(torch.tensor(2.0))
        self.coral_raw_deltas = nn.Parameter(torch.full((num_thresholds - 1,), inv_softplus(0.5)))

    @property
    def tau(self) -> torch.Tensor:
        return F.softplus(self.raw_tau) + 0.05

    @property
    def gain(self) -> torch.Tensor:
        return F.softplus(self.raw_gain)

    def coral_biases(self) -> torch.Tensor:
        steps = torch.cumsum(F.softplus(self.coral_raw_deltas), dim=0)
        return self.coral_b0 - torch.cat([steps.new_zeros(1), steps])

    def init_biases_from_prior(self, threshold_logits: Sequence[float]) -> None:
        """Start the CORAL biases at the (grade-balanced) training prior so epoch 1 does not chase the mean."""
        z = [float(v) for v in threshold_logits]
        deltas = [inv_softplus(max(z[k] - z[k + 1], 1e-2)) for k in range(len(z) - 1)]
        with torch.no_grad():
            self.coral_b0.fill_(z[0])
            self.coral_raw_deltas.copy_(torch.tensor(deltas, dtype=self.coral_raw_deltas.dtype))

    def forward(
        self, feats: torch.Tensor, slot_ids: torch.Tensor, type_ids: torch.Tensor, mask: torch.Tensor
    ) -> dict[str, torch.Tensor]:
        mask = mask.bool()
        h = self.in_proj(feats) + self.view_type_emb(type_ids)[None] + self.slot_emb(slot_ids)[None]
        if self.view_mixer is not None:
            h = self.view_mixer(h, src_key_padding_mask=~mask)
        h = self.norm(h)

        gate = torch.tanh(self.attn_v(h)) * torch.sigmoid(self.attn_u(h))
        attn_logits = self.attn_w(gate).squeeze(-1).float().masked_fill(~mask, -1e4)
        attn = torch.softmax(attn_logits, dim=1)
        attn_pool = (attn.unsqueeze(-1).to(h.dtype) * h).sum(dim=1)

        tau = self.tau.float()
        severity = self.severity(h).squeeze(-1).float()
        sev_masked = severity.masked_fill(~mask, -1e4)
        sev_w = torch.softmax(sev_masked / tau, dim=1)
        weakest = tau * torch.logsumexp(sev_masked / tau, dim=1)  # smooth max over valid views
        defect_pool = (sev_w.unsqueeze(-1).to(h.dtype) * self.defect_value(h)).sum(dim=1)

        fb = (mask & (type_ids <= VIEW_TYPE_IDS["back"])[None]).unsqueeze(-1).to(h.dtype)
        ctx = (h * fb).sum(dim=1) / fb.sum(dim=1).clamp(min=1.0)

        emb = self.fuse(torch.cat([attn_pool, defect_pool, ctx], dim=-1))
        logits = (
            self.coral_fc(self.head_dropout(emb)).float()
            + self.coral_biases().float()[None]
            - self.gain.float() * weakest[:, None]
        )
        return {
            "logits": logits,
            "embedding": emb,
            "severity": severity,
            "severity_weights": sev_w,
            "attention": attn,
            "weakest_link": weakest,
        }


class MultiViewOrdinalGrader(_ModuleBase):
    """Shared backbone over every view group + ``WeakestLinkViewAggregator``."""

    def __init__(
        self,
        backbone_name: str,
        *,
        use_edges: bool = False,
        embed_dim: int = 512,
        fusion_layers: int = 1,
        dropout: float = 0.2,
        gradient_checkpointing: bool = False,
    ) -> None:
        super().__init__()
        self.backbone = VisionBackbone(backbone_name, gradient_checkpointing=gradient_checkpointing)
        self.use_edges = use_edges
        self.view_names = BASE_VIEWS + (EDGE_VIEWS if use_edges else ())
        self.aggregator = WeakestLinkViewAggregator(
            self.backbone.feat_dim,
            hidden_dim=embed_dim,
            embed_dim=embed_dim,
            fusion_layers=fusion_layers,
            dropout=dropout,
        )
        self.embed_dim = embed_dim
        self.register_buffer("slot_ids", torch.arange(len(self.view_names)), persistent=False)
        self.register_buffer(
            "type_ids",
            torch.tensor([VIEW_TYPE_IDS[view_type_of(v)] for v in self.view_names]),
            persistent=False,
        )

    def forward(
        self,
        full: torch.Tensor,
        corners: torch.Tensor,
        edges: torch.Tensor | None = None,
        edge_mask: torch.Tensor | None = None,
    ) -> dict[str, torch.Tensor]:
        b = full.shape[0]
        f_full = self.backbone(full.flatten(0, 1)).view(b, len(FULL_VIEWS), -1)
        f_corner = self.backbone(corners.flatten(0, 1)).view(b, len(CORNER_VIEWS), -1)
        feats = [f_full, f_corner]
        masks = [torch.ones(b, len(BASE_VIEWS), dtype=torch.bool, device=full.device)]
        if self.use_edges:
            f_edge = f_full.new_zeros(b, len(EDGE_VIEWS), f_full.shape[-1])
            em = torch.zeros(b, len(EDGE_VIEWS), dtype=torch.bool, device=full.device)
            if edges is not None and edge_mask is not None and bool(edge_mask.any()):
                em = edge_mask.bool()
                f_edge = f_edge.index_put((em,), self.backbone(edges[em]).to(f_edge.dtype))
            feats.append(f_edge)
            masks.append(em)
        return self.aggregator(torch.cat(feats, dim=1), self.slot_ids, self.type_ids, torch.cat(masks, dim=1))


def build_model_from_checkpoint(ckpt: dict[str, Any]) -> MultiViewOrdinalGrader:
    """Reconstruct ``MultiViewOrdinalGrader`` from a saved checkpoint dict (for external evaluators)."""
    cfg = ckpt.get("model_config") or ckpt.get("args") or {}
    backbone_name = str(ckpt.get("backbone") or cfg.get("backbone") or "facebook/dinov2-large")
    return MultiViewOrdinalGrader(
        backbone_name,
        use_edges=bool(ckpt.get("use_edges", cfg.get("use_edges", False))),
        embed_dim=int(cfg.get("embed_dim", 512)),
        fusion_layers=int(cfg.get("fusion_layers", 1)),
        dropout=float(cfg.get("dropout", 0.2)),
        gradient_checkpointing=False,
    )


# ----------------------------------------------------------------------------------------------------------------
# Losses
# ----------------------------------------------------------------------------------------------------------------


def expected_grade_from_logits(logits: torch.Tensor) -> torch.Tensor:
    return 1.0 + torch.sigmoid(logits.float()).sum(dim=1)


def pair_margin_ranking_loss(
    expected: torch.Tensor, grades: torch.Tensor, lo: torch.Tensor, hi: torch.Tensor, margin: float
) -> torch.Tensor:
    """mean relu(margin * (g_hi - g_lo) - (E[g_hi] - E[g_lo])) over same-card couples in the batch."""
    if lo.numel() == 0:
        return expected.sum() * 0.0
    gap = (grades[hi] - grades[lo]).float()
    return F.relu(margin * gap - (expected[hi] - expected[lo])).mean()


def composite_ordinal_loss(
    logits: torch.Tensor,
    grades: torch.Tensor,
    *,
    l1_weight: float = 0.25,
    pair_lo: torch.Tensor | None = None,
    pair_hi: torch.Tensor | None = None,
    pair_weight: float = 0.30,
    pair_margin: float = 0.5,
) -> tuple[torch.Tensor, dict[str, float]]:
    logits = logits.float()
    thresholds = torch.arange(2, NUM_GRADES + 1, device=grades.device).unsqueeze(0)
    targets = (grades.unsqueeze(1) >= thresholds).float()
    coral = F.binary_cross_entropy_with_logits(logits, targets)
    expected = expected_grade_from_logits(logits)
    exp_l1 = F.smooth_l1_loss(expected, grades.float(), beta=0.5)
    total = coral + l1_weight * exp_l1
    pair = logits.new_zeros(())
    n_pairs = 0
    if pair_lo is not None and pair_hi is not None and pair_lo.numel() > 0:
        pair = pair_margin_ranking_loss(expected, grades, pair_lo, pair_hi, pair_margin)
        n_pairs = int(pair_lo.numel())
        total = total + pair_weight * pair
    parts = {
        "coral": float(coral.detach()),
        "exp_l1": float(exp_l1.detach()),
        "pair_rank": float(pair.detach()),
        "n_pairs": float(n_pairs),
    }
    return total, parts


# ----------------------------------------------------------------------------------------------------------------
# Inference
# ----------------------------------------------------------------------------------------------------------------


def _batch_to_device(batch: dict[str, Any], device: Any) -> tuple[Any, Any, Any, Any]:
    full = batch["full"].to(device, non_blocking=True)
    corners = batch["corners"].to(device, non_blocking=True)
    edges = batch["edges"].to(device, non_blocking=True) if "edges" in batch else None
    edge_mask = batch["edge_mask"].to(device, non_blocking=True) if "edge_mask" in batch else None
    return full, corners, edges, edge_mask


def tta_variants(
    full: Any, corners: Any, edges: Any, edge_mask: Any, *, tta: bool, mean: Sequence[float], std: Sequence[float]
) -> list[tuple[Any, Any, Any, Any]]:
    variants = [(full, corners, edges, edge_mask)]
    if tta:
        variants.append(tta_hflip_views(full, corners, edges, edge_mask))
        variants.append(
            (
                tta_brightness(full, 1.06, mean, std),
                tta_brightness(corners, 1.06, mean, std),
                None if edges is None else tta_brightness(edges, 1.06, mean, std),
                edge_mask,
            )
        )
    return variants


def run_inference(
    model: Any,
    loader: Any,
    device: Any,
    *,
    tta: bool = False,
    mean: Sequence[float] = IMAGENET_MEAN,
    std: Sequence[float] = IMAGENET_STD,
) -> dict[str, Any]:
    """Logits (TTA: logit of the mean cumulative probabilities) and embeddings for every card in ``loader``."""
    model.eval()
    logits_all: list[np.ndarray] = []
    emb_all: list[np.ndarray] = []
    ids: list[str] = []
    grades: list[int] = []
    sports: list[str] = []
    sources: list[str] = []
    t0 = time.time()
    with torch.no_grad():
        for batch in loader:
            full, corners, edges, edge_mask = _batch_to_device(batch, device)
            cum_sum = None
            emb_sum = None
            variants = tta_variants(full, corners, edges, edge_mask, tta=tta, mean=mean, std=std)
            for f, c, e, em in variants:
                with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=device.type == "cuda"):
                    out = model(f, c, e, em)
                cum = torch.sigmoid(out["logits"].float())
                emb = out["embedding"].float()
                cum_sum = cum if cum_sum is None else cum_sum + cum
                emb_sum = emb if emb_sum is None else emb_sum + emb
            cum_mean = (cum_sum / len(variants)).clamp(1e-6, 1 - 1e-6)
            logits_all.append(torch.logit(cum_mean).cpu().numpy())
            emb_all.append((emb_sum / len(variants)).cpu().numpy())
            ids.extend(str(i) for i in batch["id"])
            grades.extend(int(g) for g in batch["grade"].tolist())
            sports.extend(str(s) for s in batch["sport"])
            sources.extend("" if s is None else str(s) for s in batch["source"])
    embed_dim = int(getattr(model, "embed_dim", 0))
    return {
        "ids": ids,
        "grades": np.asarray(grades, dtype=np.int64),
        "sports": sports,
        "sources": sources,
        "logits": np.concatenate(logits_all) if logits_all else np.zeros((0, NUM_THRESHOLDS), np.float32),
        "embeddings": np.concatenate(emb_all) if emb_all else np.zeros((0, embed_dim), np.float32),
        "elapsed_s": time.time() - t0,
    }


# ----------------------------------------------------------------------------------------------------------------
# Training plumbing (mirrors train_convnext_ordinal_grader.py)
# ----------------------------------------------------------------------------------------------------------------


def strip_module_prefix(state_dict: dict[str, Any]) -> dict[str, Any]:
    return {(k[len("module.") :] if k.startswith("module.") else k): v for k, v in state_dict.items()}


def get_dist_env() -> tuple[bool, int, int, int]:
    """(is_distributed, rank, local_rank, world_size) from torchrun environment variables."""
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    if world_size > 1:
        return True, int(os.environ.get("RANK", "0")), int(os.environ.get("LOCAL_RANK", "0")), world_size
    return False, 0, 0, 1


def make_lr_lambda(total_steps: int, warmup_steps: int) -> Callable[[int], float]:
    """Linear warmup followed by cosine decay down to 5% of peak learning rate."""

    def lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(max(1, warmup_steps))
        progress = min(1.0, (step - warmup_steps) / float(max(1, total_steps - warmup_steps)))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * progress))

    return lr_lambda


def compute_resume_step(start_epoch: int, steps_per_epoch: int) -> int:
    return max(0, start_epoch - 1) * steps_per_epoch


def advance_scheduler_to_step(scheduler: Any, opt_step: int) -> None:
    """Fast-forward a freshly initialized LambdaLR to ``opt_step`` without restarting warmup."""
    if opt_step <= 0:
        return
    scheduler.last_epoch = opt_step - 1
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        scheduler.step()
    scheduler._step_count = opt_step + 1


def _clean_tag(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("_") or "other"


def append_metric_event(stream_path: Path, event: dict[str, Any]) -> None:
    stream_path.parent.mkdir(parents=True, exist_ok=True)
    with stream_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")


def init_tb_writer(tb_logdir: Path | None) -> Any | None:
    if tb_logdir is None:
        return None
    try:
        from torch.utils.tensorboard import SummaryWriter  # type: ignore[import-not-found]
    except ImportError:
        print("[TB] torch.utils.tensorboard not installed; relying on metrics_stream.jsonl", flush=True)
        return None
    tb_logdir.mkdir(parents=True, exist_ok=True)
    return SummaryWriter(log_dir=str(tb_logdir))


def log_eval_to_tb(writer: Any | None, metrics: dict[str, Any], *, prefix: str, step: int, walltime: float) -> None:
    if writer is None:
        return
    for key, tag in (
        ("mae_cont", "mae"),
        ("mae_int", "mae_int"),
        ("rmse_cont", "rmse"),
        ("exact_acc", "exact_acc"),
        ("within1_acc", "within1_acc"),
        ("brier_psa6_10", "brier_psa6_10"),
        ("temperature", "temperature"),
    ):
        if metrics.get(key) is not None:
            writer.add_scalar(f"{prefix}/{tag}", float(metrics[key]), global_step=step, walltime=walltime)
    for group, sub in (
        ("per_grade_mae", "grade_mae"),
        ("per_source_mae", "source_mae"),
        ("per_sport_mae", "sport_mae"),
    ):
        for name, info in (metrics.get(group) or {}).items():
            label = f"psa_{_clean_tag(name)}" if group == "per_grade_mae" else _clean_tag(name)
            writer.add_scalar(f"{prefix}_{sub}/{label}", float(info["mae"]), global_step=step, walltime=walltime)


def json_safe_args(args: argparse.Namespace) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()}


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Train a multi-view weakest-link ordinal PSA 1-10 grader")
    p.add_argument("--dataset_dir", type=Path, required=True)
    p.add_argument("--output_dir", type=Path, required=True)
    p.add_argument(
        "--backbone",
        default=DEFAULT_BACKBONE,
        help="Any HF vision backbone (facebook/dinov2-large, facebook/convnextv2-large-22k-384, "
        f"google/siglip-so400m-patch14-384, ...) or '{MOCK_BACKBONE}' for CPU tests",
    )
    p.add_argument(
        "--img_size", type=int, default=384, help="Corner/edge base size and full-card width (518 for DINOv2)"
    )
    p.add_argument("--full_h", type=int, default=None, help="Full-card height (default img_size * 4/3)")
    p.add_argument("--full_w", type=int, default=None, help="Full-card width (default img_size)")
    p.add_argument("--corner_size", type=int, default=None, help="Corner loupe side (default img_size)")
    p.add_argument("--edge_h", type=int, default=None, help="Edge strip short side (default img_size / 3)")
    p.add_argument("--edge_w", type=int, default=None, help="Edge strip long side (default img_size * 1.5)")
    p.add_argument(
        "--views",
        choices=("auto", "base", "all"),
        default="auto",
        help="base = front/back/4 corners; all = + 4 edges (masked where missing); "
        "auto = edges if any train card has them",
    )
    p.add_argument("--gradient_checkpointing", action="store_true")
    p.add_argument("--embed_dim", type=int, default=512)
    p.add_argument("--fusion_layers", type=int, default=1)
    p.add_argument("--dropout", type=float, default=0.2)
    p.add_argument("--epochs", type=int, default=12)
    p.add_argument("--batch_size", type=int, default=8)
    p.add_argument("--eval_batch_size", type=int, default=None)
    p.add_argument("--grad_accum", type=int, default=2)
    p.add_argument("--backbone_lr", type=float, default=2e-5)
    p.add_argument("--head_lr", type=float, default=3e-4)
    p.add_argument("--weight_decay", type=float, default=0.05)
    p.add_argument("--warmup_frac", type=float, default=0.08)
    p.add_argument("--grade_balance_power", type=float, default=0.5)
    p.add_argument("--v7_schedule", action="store_true", help="Use v7 exposure budgets and explicit train pairs")
    p.add_argument(
        "--selection_only", action="store_true", help="Select on validation MAE without calibration or test access"
    )
    p.add_argument("--l1_weight", type=float, default=0.25)
    p.add_argument("--pair_index", type=Path, default=None, help="same_card_pairs.jsonl (low_id, high_id, ...)")
    p.add_argument("--pair_ratio", type=float, default=0.25, help="Fraction of each batch filled by same-card pairs")
    p.add_argument("--pair_weight", type=float, default=0.30)
    p.add_argument("--pair_margin", type=float, default=0.5)
    p.add_argument("--phone_aug", action="store_true", help="Scanner-to-phone capture randomization")
    p.add_argument("--phone_aug_prob", type=float, default=0.8)
    p.add_argument("--no_rot180", action="store_true", help="Disable 180-degree rotation augmentation")
    p.add_argument("--tta", action="store_true", help="Average original + mirrored + brighter views at eval")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--tb_logdir", type=Path, default=None)
    p.add_argument("--log_every", type=int, default=25)
    p.add_argument(
        "--dist_timeout_min",
        type=int,
        default=240,
        help="How long a rank may wait on the others. The other ranks wait through the whole closing "
        "validation and test on rank 0, which took 61 minutes with --tta on v5 and ended the run at 60",
    )
    p.add_argument("--find_unused_parameters", action="store_true")
    p.add_argument("--resume", type=Path, default=None, help="best_/last_multiview_ordinal.pt to resume from")
    p.add_argument(
        "--start_epoch",
        type=int,
        default=None,
        help="Explicit 1-based epoch to start from (defaults to ckpt['epoch'] + 1 when --resume is given, else 1)",
    )
    return p


def backbone_norm_stats(backbone: str) -> tuple[tuple[float, ...], tuple[float, ...]]:
    if backbone == MOCK_BACKBONE:
        return IMAGENET_MEAN, IMAGENET_STD
    try:
        from transformers import AutoImageProcessor

        proc = AutoImageProcessor.from_pretrained(backbone)
        mean = tuple(float(x) for x in getattr(proc, "image_mean", IMAGENET_MEAN))
        std = tuple(float(x) for x in getattr(proc, "image_std", IMAGENET_STD))
        return mean, std
    except Exception as exc:  # noqa: BLE001 - fall back rather than die on a processor quirk
        print(f"[WARN] AutoImageProcessor failed for {backbone} ({exc}); using ImageNet stats", flush=True)
        return IMAGENET_MEAN, IMAGENET_STD


def build_optimizer(raw_model: Any, args: argparse.Namespace) -> Any:
    groups: dict[str, list[Any]] = {"bb_decay": [], "bb_no": [], "hd_decay": [], "hd_no": []}
    for name, p in raw_model.named_parameters():
        if not p.requires_grad:
            continue
        prefix = "bb" if name.startswith("backbone.") else "hd"
        decay = "no" if (p.ndim <= 1 or name.endswith(".bias") or "emb" in name) else "decay"
        groups[f"{prefix}_{decay}"].append(p)
    # Group order matters: [0] backbone lr is what step events report as lr_backbone, [2] as lr_head.
    return torch.optim.AdamW(
        [
            {"params": groups["bb_decay"], "lr": args.backbone_lr, "weight_decay": args.weight_decay},
            {"params": groups["bb_no"], "lr": args.backbone_lr, "weight_decay": 0.0},
            {"params": groups["hd_decay"], "lr": args.head_lr, "weight_decay": args.weight_decay},
            {"params": groups["hd_no"], "lr": args.head_lr, "weight_decay": 0.0},
        ]
    )


def main(argv: Sequence[str] | None = None) -> dict[str, Any] | None:
    args = build_arg_parser().parse_args(argv)
    require_torch()

    is_distributed, rank, local_rank, world_size = get_dist_env()
    is_main = rank == 0
    if is_distributed and torch.cuda.is_available():
        torch.cuda.set_device(local_rank)
        device = torch.device("cuda", local_rank)
    else:
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    tb_writer: Any | None = None
    summary: dict[str, Any] | None = None
    try:
        if is_distributed:
            dist.init_process_group(
                backend="nccl" if device.type == "cuda" else "gloo",
                timeout=datetime.timedelta(minutes=args.dist_timeout_min),
            )
        if is_main:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            tb_writer = init_tb_writer(args.tb_logdir)
        stream_path = args.output_dir / "metrics_stream.jsonl"

        torch.manual_seed(args.seed + rank)
        random.seed(args.seed + rank)
        np.random.seed(args.seed + rank)

        mean, std = backbone_norm_stats(args.backbone)
        sizes = resolve_sizes(args)

        splits: dict[str, list[dict[str, Any]]] = {}
        for split in (("train", "val") if args.selection_only else ("train", "val", "test")):
            rows = read_jsonl(args.dataset_dir / f"{split}.jsonl")
            kept = [r for r in rows if has_base_views(r)]
            if is_main and len(kept) != len(rows):
                print(f"[DATA] {split}: skipped {len(rows) - len(kept)} records missing a base view", flush=True)
            splits[split] = kept
        use_edges = decide_use_edges(args.views, splits["train"])

        ds_kwargs: dict[str, Any] = {"sizes": sizes, "mean": mean, "std": std, "use_edges": use_edges}
        train_ds = MultiViewPsaDataset(
            args.dataset_dir,
            splits["train"],
            augment=True,
            phone_aug=args.phone_aug,
            phone_aug_p=args.phone_aug_prob,
            rot180=not args.no_rot180,
            **ds_kwargs,
        )
        val_ds = MultiViewPsaDataset(args.dataset_dir, splits["val"], **ds_kwargs)
        test_ds = None if args.selection_only else MultiViewPsaDataset(args.dataset_dir, splits["test"], **ds_kwargs)

        train_grades = [int(r["grade"]) for r in train_ds.records]
        pairs: list[tuple[int, int]] = []
        cluster: dict[int, int] = {}
        if args.v7_schedule:
            packaged = args.dataset_dir / "same_card_pairs_train.jsonl"
            core = args.dataset_dir / "same_card_pairs_core_train.jsonl"
            if args.pair_ratio == 0 and args.pair_weight == 0:
                args.pair_index = None
            elif args.pair_index is None:
                args.pair_index = packaged
            elif args.pair_index.resolve() not in {packaged.resolve(), core.resolve()}:
                raise ValueError("The v7 schedule requires a packaged train pair index")
        if args.pair_index is not None:
            pairs, cluster = load_pair_index(read_jsonl(args.pair_index), train_ds.records)
        exact_pairs = set(pairs) if train_ds.records and train_ds.records[0].get("dataset_version") == "v7" else None
        if is_main:
            print(
                f"Backbone={args.backbone} | device={device} | world_size={world_size} | sizes={sizes} | "
                f"edges={use_edges} | phone_aug={args.phone_aug} | tta={args.tta} | "
                f"splits train={len(train_ds)} val={len(val_ds)} "
                f"test={len(test_ds) if test_ds is not None else 'withheld'} | same-card pairs={len(pairs)}",
                flush=True,
            )

        save_checkpoint = torch.save
        if args.v7_schedule:
            from v7.training import save_checkpoint
            from v7.v7_batches import TrainingBatches

            train_sampler = TrainingBatches(
                train_ds.records, args.batch_size, world_size, rank, pairs=pairs, pair_ratio=args.pair_ratio
            )
        else:
            train_sampler = PairAwareBatchSampler(
                train_grades,
                batch_size=args.batch_size,
                num_replicas=world_size,
                rank=rank,
                pairs=pairs,
                pair_ratio=args.pair_ratio,
                power=args.grade_balance_power,
                seed=args.seed,
            )
        pin = device.type == "cuda"
        loader_kw: dict[str, Any] = {"num_workers": args.workers, "pin_memory": pin}
        if args.workers > 0:
            loader_kw["persistent_workers"] = True
        train_loader = DataLoader(train_ds, batch_sampler=train_sampler, **loader_kw)
        eval_bs = args.eval_batch_size or args.batch_size
        val_loader = DataLoader(val_ds, batch_size=eval_bs, shuffle=False, **loader_kw) if is_main else None
        test_loader = (
            DataLoader(test_ds, batch_size=eval_bs, shuffle=False, **loader_kw)
            if is_main and test_ds is not None
            else None
        )

        raw_model = MultiViewOrdinalGrader(
            args.backbone,
            use_edges=use_edges,
            embed_dim=args.embed_dim,
            fusion_layers=args.fusion_layers,
            dropout=args.dropout,
            gradient_checkpointing=args.gradient_checkpointing,
        )
        raw_model.aggregator.init_biases_from_prior(prior_threshold_logits(train_grades, args.grade_balance_power))
        raw_model.to(device)
        if is_main:
            n_train = sum(p.numel() for p in raw_model.parameters() if p.requires_grad) / 1e6
            print(
                f"Model: {n_train:.1f}M trainable params | feat_dim={raw_model.backbone.feat_dim} | "
                f"grad_checkpointing={raw_model.backbone.checkpointing}",
                flush=True,
            )

        ckpt_meta = {
            "backbone": args.backbone,
            "sizes": {k: list(v) for k, v in sizes.items()},
            "view_names": list(raw_model.view_names),
            "use_edges": use_edges,
            "embed_dim": args.embed_dim,
            "fusion_layers": args.fusion_layers,
            "mean": list(mean),
            "std": list(std),
            "args": json_safe_args(args),
        }

        best_mae = float("inf")
        best_temp = 1.0
        start_epoch = args.start_epoch if args.start_epoch is not None else 1
        resume_ckpt: dict[str, Any] | None = None
        if args.resume is not None:
            if args.resume.is_file():
                resume_ckpt = torch.load(args.resume, map_location="cpu", weights_only=True)
                raw_model.load_state_dict(strip_module_prefix(resume_ckpt["state_dict"]))
                best_mae = float(resume_ckpt.get("best_val_mae", float("inf")))
                best_temp = 1.0 if args.selection_only else float(resume_ckpt.get("temperature", 1.0))
                if args.start_epoch is None:
                    start_epoch = int(resume_ckpt.get("epoch", 0)) + 1
            elif is_main or args.v7_schedule:
                raise FileNotFoundError(f"Resume checkpoint not found on rank {rank}: {args.resume}")

        if is_distributed:
            t = torch.tensor([start_epoch], dtype=torch.long, device=device)
            dist.broadcast(t, src=0)
            start_epoch = int(t.item())
        if start_epoch < 1:
            raise ValueError(f"start_epoch must be >= 1, got {start_epoch}")

        model: Any = raw_model
        if is_distributed:
            model = torch.nn.parallel.DistributedDataParallel(
                raw_model,
                device_ids=[local_rank] if device.type == "cuda" else None,
                find_unused_parameters=args.find_unused_parameters,
            )

        optimizer = build_optimizer(raw_model, args)
        steps_per_epoch = math.ceil(len(train_loader) / args.grad_accum)
        total_steps = steps_per_epoch * args.epochs
        warmup_steps = max(10, int(total_steps * args.warmup_frac))
        scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, make_lr_lambda(total_steps, warmup_steps))

        opt_step = 0
        if args.resume is not None:
            has_opt = int(resume_ckpt is not None and "optimizer_state_dict" in resume_ckpt)
            has_sched = int(resume_ckpt is not None and "scheduler_state_dict" in resume_ckpt)
            if is_distributed:
                flags = torch.tensor([has_opt, has_sched], dtype=torch.long, device=device)
                dist.all_reduce(flags, op=dist.ReduceOp.MIN)
                has_opt, has_sched = int(flags[0].item()), int(flags[1].item())
            if has_opt and resume_ckpt is not None:
                optimizer.load_state_dict(resume_ckpt["optimizer_state_dict"])
            use_ckpt_sched = (
                has_sched
                and resume_ckpt is not None
                and (args.start_epoch is None or args.start_epoch == int(resume_ckpt.get("epoch", 0)) + 1)
            )
            if use_ckpt_sched and resume_ckpt is not None:
                scheduler.load_state_dict(resume_ckpt["scheduler_state_dict"])
                opt_step = int(resume_ckpt.get("opt_step", compute_resume_step(start_epoch, steps_per_epoch)))
            else:
                opt_step = compute_resume_step(start_epoch, steps_per_epoch)
                advance_scheduler_to_step(scheduler, opt_step)
            if is_distributed:
                t = torch.tensor([opt_step], dtype=torch.long, device=device)
                dist.broadcast(t, src=0)
                opt_step = int(t.item())
            if is_main:
                print(
                    f"[RESUME] {args.resume} | start_epoch={start_epoch}/{args.epochs} | opt_step={opt_step}/"
                    f"{total_steps} | best_val_mae={best_mae:.4f} | T={best_temp} | opt_state={bool(has_opt)} | "
                    f"sched_state={bool(use_ckpt_sched)}",
                    flush=True,
                )
        elif start_epoch > 1:
            opt_step = compute_resume_step(start_epoch, steps_per_epoch)
            advance_scheduler_to_step(scheduler, opt_step)

        history: list[dict[str, Any]] = []
        t_start = time.time()
        autocast_on = device.type == "cuda"
        best_path = args.output_dir / "best_multiview_ordinal.pt"
        last_path = args.output_dir / "last_multiview_ordinal.pt"

        if is_main and args.resume is not None:
            from v7.training import restore_legacy_best, restore_run

            if args.v7_schedule:
                restore_run(args.resume, resume_ckpt, args.output_dir, "multiview", start_epoch)
            else:
                restore_legacy_best(args.resume, resume_ckpt, args.output_dir, "multiview")

        for epoch in range(start_epoch, args.epochs + 1):
            train_sampler.set_epoch(epoch)
            model.train()
            # [loss, coral, exp_l1, pair_rank, n_pairs, batches]
            epoch_stats = np.zeros(6, dtype=np.float64)
            window = np.zeros(6, dtype=np.float64)
            optimizer.zero_grad(set_to_none=True)
            n_steps = len(train_loader)
            for step, batch in enumerate(train_loader, 1):
                full, corners, edges, edge_mask = _batch_to_device(batch, device)
                grades = batch["grade"].to(device, non_blocking=True)
                couples = (
                    find_batch_pairs(batch["index"].tolist(), batch["grade"].tolist(), cluster, exact_pairs)
                    if cluster
                    else []
                )
                pair_lo = torch.tensor([c[0] for c in couples], dtype=torch.long, device=device)
                pair_hi = torch.tensor([c[1] for c in couples], dtype=torch.long, device=device)

                window_start = ((step - 1) // args.grad_accum) * args.grad_accum
                accumulation = min(args.grad_accum, n_steps - window_start)
                is_update = step == window_start + accumulation
                sync_ctx = model.no_sync() if (is_distributed and not is_update) else contextlib.nullcontext()
                with sync_ctx:
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=autocast_on):
                        out = model(full, corners, edges, edge_mask)
                    loss, parts = composite_ordinal_loss(
                        out["logits"],
                        grades,
                        l1_weight=args.l1_weight,
                        pair_lo=pair_lo,
                        pair_hi=pair_hi,
                        pair_weight=args.pair_weight,
                        pair_margin=args.pair_margin,
                    )
                    (loss / accumulation).backward()

                row = np.asarray(
                    [float(loss.detach()), parts["coral"], parts["exp_l1"], parts["pair_rank"], parts["n_pairs"], 1.0]
                )
                epoch_stats += row
                window += row

                if is_update:
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
                    optimizer.step()
                    scheduler.step()
                    optimizer.zero_grad(set_to_none=True)
                    opt_step += 1
                    if args.log_every > 0 and (opt_step == 1 or opt_step % args.log_every == 0):
                        win = window
                        if is_distributed:
                            wt = torch.tensor(window, dtype=torch.float64, device=device)
                            dist.all_reduce(wt, op=dist.ReduceOp.SUM)
                            win = wt.cpu().numpy()
                        window = np.zeros(6, dtype=np.float64)
                        if is_main:
                            nb = max(1.0, win[5])
                            now = time.time()
                            lr_bb = float(optimizer.param_groups[0]["lr"])
                            lr_hd = float(optimizer.param_groups[2]["lr"])
                            print(
                                f"Epoch {epoch:2d}/{args.epochs} | step {opt_step}/{total_steps} | "
                                f"loss={win[0] / nb:.4f} (coral={win[1] / nb:.4f} l1={win[2] / nb:.4f} "
                                f"pair={win[3] / nb:.4f}, {win[4] / nb:.2f}/batch) | lr={lr_bb:.2e}",
                                flush=True,
                            )
                            append_metric_event(
                                stream_path,
                                {
                                    "type": "step",
                                    "step": opt_step,
                                    "epoch": epoch,
                                    "train_loss": round(win[0] / nb, 6),
                                    "loss_coral": round(win[1] / nb, 6),
                                    "loss_exp_l1": round(win[2] / nb, 6),
                                    "loss_pair_rank": round(win[3] / nb, 6),
                                    "pairs_per_batch": round(win[4] / nb, 3),
                                    "lr_backbone": lr_bb,
                                    "lr_head": lr_hd,
                                    "ts": now,
                                },
                            )
                            if tb_writer is not None:
                                tb_writer.add_scalar("train/loss", win[0] / nb, opt_step, walltime=now)
                                tb_writer.add_scalar("train/lr_backbone", lr_bb, opt_step, walltime=now)
                                tb_writer.add_scalar("train/lr_head", lr_hd, opt_step, walltime=now)
                                tb_writer.flush()

            if is_distributed:
                et = torch.tensor(epoch_stats, dtype=torch.float64, device=device)
                dist.all_reduce(et, op=dist.ReduceOp.SUM)
                epoch_stats = et.cpu().numpy()
                dist.barrier()
            avg_loss = float(epoch_stats[0] / max(1.0, epoch_stats[5]))

            if is_main:
                assert val_loader is not None
                val_out = run_inference(raw_model, val_loader, device, tta=args.tta, mean=mean, std=std)
                temp = 1.0 if args.selection_only else fit_temperature(val_out["logits"], val_out["grades"])
                val_m = summarize_predictions(
                    val_out["logits"],
                    val_out["grades"],
                    val_out["sports"],
                    val_out["sources"],
                    temperature=1.0,
                    tag=f"epoch{epoch}_val",
                    elapsed_s=val_out["elapsed_s"],
                )
                epoch_ts = time.time()
                print(
                    f"Epoch {epoch:2d}/{args.epochs} | train_loss={avg_loss:.4f} | val_mae={val_m.get('mae_cont')} "
                    f"(int={val_m.get('mae_int')}) | exact={val_m.get('exact_acc')} | "
                    f"within1={val_m.get('within1_acc')} | brier={val_m.get('brier_psa6_10')} | T={temp} | "
                    f"elapsed={(epoch_ts - t_start) / 60:.1f}m",
                    flush=True,
                )
                history.append({"epoch": epoch, "train_loss": round(avg_loss, 4), "val": val_m, "temp": temp})
                append_metric_event(
                    stream_path,
                    {
                        "type": "epoch",
                        "epoch": epoch,
                        "step": opt_step,
                        "train_loss": round(avg_loss, 6),
                        "val": val_m,
                        "temp": temp,
                        "ts": epoch_ts,
                    },
                )
                if tb_writer is not None:
                    tb_writer.add_scalar("train/loss_epoch", avg_loss, epoch, walltime=epoch_ts)
                    log_eval_to_tb(
                        tb_writer, {**val_m, "temperature": temp}, prefix="val", step=epoch, walltime=epoch_ts
                    )
                    tb_writer.flush()

                val_mae = float(val_m.get("mae_cont", float("inf")))
                if val_mae < best_mae:
                    best_mae = val_mae
                    best_temp = temp
                    save_checkpoint(
                        {
                            **ckpt_meta,
                            "temperature": best_temp,
                            "best_val_mae": best_mae,
                            "epoch": epoch,
                            "state_dict": raw_model.state_dict(),
                        },
                        best_path,
                    )
                    print(f"  -> Saved new best checkpoint (val_mae={best_mae:.4f}, T={best_temp})", flush=True)
                save_checkpoint(
                    {
                        **ckpt_meta,
                        "temperature": best_temp,
                        "best_val_mae": best_mae,
                        "epoch": epoch,
                        "opt_step": opt_step,
                        "state_dict": raw_model.state_dict(),
                        "optimizer_state_dict": optimizer.state_dict(),
                        "scheduler_state_dict": scheduler.state_dict(),
                    },
                    last_path,
                )
            if is_distributed:
                dist.barrier()

        if is_main and not args.selection_only:
            assert val_loader is not None and test_loader is not None
            ckpt_path = best_path
            best_ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
            raw_model.load_state_dict(strip_module_prefix(best_ckpt["state_dict"]))
            print(f"\nBest checkpoint: epoch {best_ckpt['epoch']} ({ckpt_path.name})", flush=True)

            val_out = run_inference(raw_model, val_loader, device, tta=args.tta, mean=mean, std=std)
            temp = fit_temperature(val_out["logits"], val_out["grades"])
            test_out = run_inference(raw_model, test_loader, device, tta=args.tta, mean=mean, std=std)
            final = {}
            for tag, res in (("final_val", val_out), ("final_test", test_out)):
                final[tag] = summarize_predictions(
                    res["logits"],
                    res["grades"],
                    res["sports"],
                    res["sources"],
                    temperature=temp,
                    tag=tag,
                    elapsed_s=res["elapsed_s"],
                )
                save_predictions_npz(
                    args.output_dir / ("val_preds.npz" if tag == "final_val" else "test_preds.npz"),
                    ids=res["ids"],
                    grades=res["grades"],
                    sources=res["sources"],
                    sports=res["sports"],
                    logits=res["logits"],
                    embeddings=res["embeddings"],
                    temperature=temp,
                )
            test_m = final["final_test"]
            test_ts = time.time()
            print("=== FINAL HELD-OUT TEST METRICS ===\n" + json.dumps(test_m, indent=2), flush=True)
            append_metric_event(
                stream_path,
                {
                    "type": "test",
                    "epoch": args.epochs + 1,
                    "step": opt_step,
                    "best_epoch": int(best_ckpt["epoch"]),
                    "temp": temp,
                    "test": test_m,
                    "ts": test_ts,
                },
            )
            if tb_writer is not None:
                log_eval_to_tb(tb_writer, test_m, prefix="test", step=args.epochs + 1, walltime=test_ts)
                tb_writer.flush()
            summary = {
                "backbone": args.backbone,
                "view_names": list(raw_model.view_names),
                "sizes": {k: list(v) for k, v in sizes.items()},
                "tta": args.tta,
                "phone_aug": args.phone_aug,
                "same_card_pairs": len(pairs),
                "best_epoch": int(best_ckpt["epoch"]),
                "best_val_mae": float(best_ckpt["best_val_mae"]),
                "temperature": temp,
                "final_val": final["final_val"],
                "final_test": test_m,
                "per_grade_mae": test_m.get("per_grade_mae", {}),
                "per_source_mae": test_m.get("per_source_mae", {}),
                "per_sport_mae": test_m.get("per_sport_mae", {}),
                "brier_psa6_10": test_m.get("brier_psa6_10"),
                "history": history,
            }
            with (args.output_dir / "metrics.json").open("w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2)
            print(f"Saved metrics, val_preds.npz and test_preds.npz to {args.output_dir}", flush=True)
        if is_distributed:
            dist.barrier()
    finally:
        if tb_writer is not None:
            tb_writer.flush()
            tb_writer.close()
        if is_distributed and dist.is_initialized():
            dist.destroy_process_group()
    return summary


if __name__ == "__main__":
    main()
