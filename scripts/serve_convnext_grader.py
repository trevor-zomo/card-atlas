#!/usr/bin/env python3
"""Inference HTTP server for the ConvNeXt-V2 and Ensemble-v4 ordinal PSA 1-10 card graders.

Designed to run on Spark #2 (`nvidia@192.168.100.11:8002`) inside Docker with GPU.
Supports both single-backbone ConvNeXt-V2 checkpoints (`--checkpoint`) and the full
Stage-2 `ensemble_v4` pipeline (`--checkpoint` + `--dinov2-checkpoint` + `--fusion-model`),
reproducing the exact preprocessing, TTA, CV feature extraction, and calibrated ordinal
fusion from `scripts/eval_vision_and_vlm.py`, `scripts/train_multiview_ordinal_grader.py`,
`scripts/extract_card_cv_features.py`, and `scripts/train_ensemble_fusion.py`.

Endpoints:
  GET  /health -> {"ok": true, "model": ..., "backbone": ..., "temperature": ..., ...}
  POST /grade  -> {"front_b64": "...", "back_b64": "..."} -> calibrated PSA 1-10 probs & grade
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import threading
import time
from collections.abc import Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
from PIL import Image, ImageOps
from transformers import ConvNextV2Config, ConvNextV2Model

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
CORNER_FRAC = 0.22
# How build_v2_multisource_dataset.py stores a card: the longest side of a face, the side of a corner, the JPEG quality.
STORED_FACE, STORED_CORNER, STORED_QUALITY = 1024, 320, 92
MAX_BODY_BYTES = 32 * 1024 * 1024
HFLIP_CORNER_ORDER = (1, 0, 3, 2)
CONVNEXT_TTA_BRIGHTNESS = (0.95, 1.05)


def normalize_portrait(im: Image.Image) -> tuple[Image.Image, bool]:
    """Rotate landscape scans 90 degrees CCW so width <= height, matching dataset preparation."""
    im = ImageOps.exif_transpose(im).convert("RGB")
    if im.width > im.height:
        return im.rotate(90, expand=True), True
    return im, False


def extract_corner_crops(
    front_portrait: Image.Image, frac: float = CORNER_FRAC, out_size: int = 256,
) -> dict[str, Image.Image]:
    """Extract the 4 corners from an upright portrait front before resizing full views."""
    w, h = front_portrait.size
    size = max(1, min(w, h, round(min(w, h) * frac)))
    boxes = {
        "tl": (0, 0, size, size),
        "tr": (w - size, 0, w, size),
        "bl": (0, h - size, size, h),
        "br": (w - size, h - size, w, h),
    }
    return {
        name: front_portrait.crop(box).resize((out_size, out_size), Image.Resampling.LANCZOS)
        for name, box in boxes.items()
    }


def as_stored(im: Image.Image) -> Image.Image:
    """A view as the training set keeps it. Some measurements depend on its size and its compression."""
    scale = min(1.0, STORED_FACE / max(im.size))
    if scale < 1:
        im = im.resize([max(1, round(n * scale)) for n in im.size], Image.Resampling.LANCZOS)
    file = io.BytesIO()
    im.save(file, "JPEG", quality=STORED_QUALITY)
    return Image.open(file).convert("RGB")


def pil_to_norm_tensor(im: Image.Image, mean: tuple[float, ...], std: tuple[float, ...]) -> torch.Tensor:
    arr = np.asarray(im, dtype=np.float32) / 255.0
    t = torch.from_numpy(arr).permute(2, 0, 1).contiguous()
    mean_t = torch.tensor(mean, dtype=t.dtype).view(3, 1, 1)
    std_t = torch.tensor(std, dtype=t.dtype).view(3, 1, 1)
    return (t - mean_t) / std_t


def logits_to_grade_probs(logits: torch.Tensor, temperature: float = 1.0) -> tuple[torch.Tensor, torch.Tensor]:
    """Convert cumulative logits (B, 9) -> calibrated 10-class probs (B, 10) and expected grade (B,)."""
    cum = torch.sigmoid(logits / max(temperature, 1e-4))
    cum_mono, _ = torch.cummin(cum, dim=1)
    ones = torch.ones((cum.shape[0], 1), device=cum.device, dtype=cum.dtype)
    zeros = torch.zeros((cum.shape[0], 1), device=cum.device, dtype=cum.dtype)
    padded = torch.cat([ones, cum_mono, zeros], dim=1)
    probs = (padded[:, :-1] - padded[:, 1:]).clamp(min=0.0)
    probs = probs / probs.sum(dim=1, keepdim=True).clamp(min=1e-8)
    grade_vals = torch.arange(1, 11, device=cum.device, dtype=cum.dtype).unsqueeze(0)
    expected = (probs * grade_vals).sum(dim=1)
    return probs, expected


class MultiViewPsaOrdinalGrader(nn.Module):
    """Shared ConvNeXt-V2 backbone with worst-corner-aware pooling and cumulative ordinal PSA 1-10 head."""

    def __init__(self, backbone_name: str, dropout: float = 0.30) -> None:
        super().__init__()
        try:
            config = ConvNextV2Config.from_pretrained(backbone_name, local_files_only=True)
        except Exception:
            config = ConvNextV2Config.from_pretrained(backbone_name)
        self.backbone = ConvNextV2Model(config)
        dim = self.backbone.config.hidden_sizes[-1]
        self.dim = dim

        self.corner_attn = nn.Sequential(
            nn.LayerNorm(dim),
            nn.Linear(dim, dim // 4),
            nn.GELU(),
            nn.Linear(dim // 4, 1),
        )

        self.head = nn.Sequential(
            nn.LayerNorm(dim * 5),
            nn.Dropout(dropout),
            nn.Linear(dim * 5, 512),
            nn.GELU(),
            nn.LayerNorm(512),
            nn.Dropout(dropout * 0.7),
            nn.Linear(512, 9),
        )

    def _encode(self, x: torch.Tensor) -> torch.Tensor:
        return self.backbone(pixel_values=x).pooler_output

    def forward(self, front: torch.Tensor, back: torch.Tensor, corners: torch.Tensor) -> torch.Tensor:
        b = front.shape[0]
        fb = torch.cat([front, back], dim=0)
        fb_feat = self._encode(fb)
        f_front, f_back = fb_feat[:b], fb_feat[b:]

        c_flat = corners.view(b * 4, corners.shape[2], corners.shape[3], corners.shape[4])
        c_feat = self._encode(c_flat).view(b, 4, self.dim)

        attn_w = torch.softmax(self.corner_attn(c_feat), dim=1)
        c_attn = (c_feat * attn_w).sum(dim=1)
        c_max = c_feat.max(dim=1).values
        c_mean = c_feat.mean(dim=1)

        fused = torch.cat([f_front, f_back, c_attn, c_max, c_mean], dim=-1)
        return self.head(fused)


def _decode_b64_image(raw_b64: str) -> Image.Image:
    payload = raw_b64.strip()
    if payload.startswith("data:") and "," in payload:
        payload = payload.split(",", 1)[1]
    raw = base64.b64decode(payload, validate=True)
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        return im.copy()


def _load_checkpoint(path: Path) -> dict[str, Any]:
    try:
        return torch.load(path, map_location="cpu", weights_only=True)
    except Exception:
        return torch.load(path, map_location="cpu", weights_only=False)


def _strip_module_prefix(state_dict: dict[str, Any]) -> dict[str, Any]:
    return {(k[len("module.") :] if k.startswith("module.") else k): v for k, v in state_dict.items()}


def _brighten_norm_tensor(
    x: torch.Tensor, factor: float, mean: Sequence[float], std: Sequence[float],
) -> torch.Tensor:
    shape = [1] * (x.dim() - 3) + [3, 1, 1]
    m = torch.tensor(mean, dtype=x.dtype, device=x.device).view(shape)
    s = torch.tensor(std, dtype=x.dtype, device=x.device).view(shape)
    return (((x * s + m) * factor).clamp(0.0, 1.0) - m) / s


def _convnext_tta_views(
    front: torch.Tensor,
    back: torch.Tensor,
    corners: torch.Tensor,
    mean: Sequence[float],
    std: Sequence[float],
) -> list[tuple[torch.Tensor, torch.Tensor, torch.Tensor]]:
    order = torch.tensor(HFLIP_CORNER_ORDER, device=corners.device)
    views = [
        (front, back, corners),
        (front.flip(-1), back.flip(-1), corners.index_select(1, order).flip(-1)),
    ]
    for factor in CONVNEXT_TTA_BRIGHTNESS:
        views.append(
            (
                _brighten_norm_tensor(front, factor, mean, std),
                _brighten_norm_tensor(back, factor, mean, std),
                _brighten_norm_tensor(corners, factor, mean, std),
            )
        )
    return views


def _format_grade_response(
    probs_list: list[float],
    expected_val: float,
    *,
    model_name: str,
    backbone_name: str,
    temperature: float,
    front_rotated: bool,
    back_rotated: bool,
    has_back: bool,
    latency_ms: float,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pred_grade = max(1, min(10, round(expected_val)))
    probs_dict = {str(g): round(p, 4) for g, p in enumerate(probs_list, start=1)}
    cum_probs_dict = {}
    running = 0.0
    for g in range(10, 1, -1):
        running += probs_list[g - 1]
        cum_probs_dict[str(g)] = round(min(1.0, running), 4)
    cum_probs_ordered = {str(g): cum_probs_dict[str(g)] for g in range(2, 11)}
    lo = max(1, pred_grade - 1)
    hi = min(10, pred_grade + 1)
    within1 = sum(probs_list[g - 1] for g in range(lo, hi + 1))

    payload: dict[str, Any] = {
        "model": model_name,
        "backbone": backbone_name,
        "temperature": round(temperature, 4),
        "grade": pred_grade,
        "expected_grade": round(expected_val, 3),
        "probs": probs_dict,
        "cum_probs": cum_probs_ordered,
        "confidence": round(probs_list[pred_grade - 1], 4),
        "within1_prob": round(min(1.0, within1), 4),
        "front_rotated": front_rotated,
        "back_rotated": back_rotated,
        "has_back": has_back,
        "latency_ms": round(latency_ms, 1),
    }
    if extra:
        payload.update(extra)
    return payload


class GraderService:
    """Thread-safe GPU inference service wrapping MultiViewPsaOrdinalGrader."""

    def __init__(
        self,
        checkpoint_path: Path,
        model_name: str,
        device_str: str = "auto",
        use_tta: bool = False,
    ) -> None:
        ckpt = _load_checkpoint(checkpoint_path)
        self.model_name = model_name
        self.use_tta = use_tta
        self.backbone_name = str(ckpt.get("backbone") or "facebook/convnextv2-large-22k-384")
        full_hw = ckpt.get("full_hw") or [512, 384]
        self.full_h, self.full_w = int(full_hw[0]), int(full_hw[1])
        self.corner_size = int(ckpt.get("corner_size") or 256)
        self.mean = tuple(float(x) for x in (ckpt.get("mean") or IMAGENET_MEAN))
        self.std = tuple(float(x) for x in (ckpt.get("std") or IMAGENET_STD))
        self.temperature = float(ckpt.get("temperature") or 1.0)
        self.epoch = int(ckpt.get("epoch") or 0)
        self.best_val_mae: float | None = ckpt.get("best_val_mae")

        if device_str == "auto":
            self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        else:
            self.device = torch.device(device_str)

        model = MultiViewPsaOrdinalGrader(self.backbone_name)
        model.load_state_dict(_strip_module_prefix(ckpt["state_dict"]), strict=True)
        model.to(self.device)
        model.eval()
        self.model = model
        self._lock = threading.Lock()
        self._warmup()

    def _warmup(self) -> None:
        front = torch.zeros((1, 3, self.full_h, self.full_w), device=self.device)
        back = torch.zeros((1, 3, self.full_h, self.full_w), device=self.device)
        corners = torch.zeros((1, 4, 3, self.corner_size, self.corner_size), device=self.device)
        with torch.inference_mode():
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=self.device.type == "cuda"):
                _ = self.model(front, back, corners)
        if self.device.type == "cuda":
            torch.cuda.synchronize()

    def health_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "model": self.model_name,
            "backbone": self.backbone_name,
            "device": str(self.device),
            "temperature": round(self.temperature, 4),
            "epoch": self.epoch,
            "best_val_mae": None if self.best_val_mae is None else round(self.best_val_mae, 4),
            "full_hw": [self.full_h, self.full_w],
            "corner_size": self.corner_size,
            "tta": self.use_tta,
        }

    def grade(self, front_b64: str, back_b64: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        front_raw = _decode_b64_image(front_b64)
        front_portrait, front_rotated = normalize_portrait(front_raw)

        has_back = bool(back_b64 and back_b64.strip())
        if has_back:
            back_raw = _decode_b64_image(back_b64 or "")
            back_portrait, back_rotated = normalize_portrait(back_raw)
        else:
            back_portrait = Image.new("RGB", (self.full_w, self.full_h), (128, 128, 128))
            back_rotated = False

        corners = extract_corner_crops(front_portrait, frac=CORNER_FRAC, out_size=self.corner_size)
        front_resized = front_portrait.resize((self.full_w, self.full_h), Image.Resampling.LANCZOS)
        back_resized = back_portrait.resize((self.full_w, self.full_h), Image.Resampling.LANCZOS)

        front_t = pil_to_norm_tensor(front_resized, self.mean, self.std).unsqueeze(0)
        back_t = pil_to_norm_tensor(back_resized, self.mean, self.std).unsqueeze(0)
        corner_ts = torch.stack(
            [pil_to_norm_tensor(corners[k], self.mean, self.std) for k in ("tl", "tr", "bl", "br")],
            dim=0,
        ).unsqueeze(0)

        with self._lock:
            front_dev = front_t.to(self.device, non_blocking=True)
            back_dev = back_t.to(self.device, non_blocking=True)
            corners_dev = corner_ts.to(self.device, non_blocking=True)
            views = (
                _convnext_tta_views(front_dev, back_dev, corners_dev, self.mean, self.std)
                if self.use_tta
                else [(front_dev, back_dev, corners_dev)]
            )
            with torch.inference_mode():
                view_logits = []
                for f_v, b_v, c_v in views:
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=self.device.type == "cuda"):
                        view_logits.append(self.model(f_v, b_v, c_v).float())
                logits_cpu = torch.stack(view_logits, dim=0).mean(dim=0).cpu()

        probs_t, expected_t = logits_to_grade_probs(logits_cpu, temperature=self.temperature)
        return _format_grade_response(
            [float(x) for x in probs_t[0].tolist()],
            float(expected_t[0].item()),
            model_name=self.model_name,
            backbone_name=self.backbone_name,
            temperature=self.temperature,
            front_rotated=front_rotated,
            back_rotated=back_rotated,
            has_back=has_back,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )


class EnsembleGraderService:
    """Thread-safe GPU inference service for ConvNeXt v3 + DINOv2 v4 + 23-feature CV fusion."""

    def __init__(
        self,
        convnext_checkpoint: Path,
        dinov2_checkpoint: Path,
        fusion_model_path: Path,
        model_name: str = "ensemble-v4",
        device_str: str = "auto",
        use_tta: bool = True,
    ) -> None:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from extract_card_cv_features import extract_features
        from train_ensemble_fusion import predict_fusion
        from train_multiview_ordinal_grader import build_model_from_checkpoint, tta_variants

        self._extract_features = extract_features
        self._predict_fusion = predict_fusion
        self._dino_tta_variants = tta_variants

        if device_str == "auto":
            self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        else:
            self.device = torch.device(device_str)

        self.model_name = model_name
        self.use_tta = use_tta
        self.fusion_model: dict[str, Any] = json.loads(fusion_model_path.read_text(encoding="utf-8"))
        if {"convnext", "dino_control", "dino_pairs"} & set(self.fusion_model.get("model_names", [])):
            raise ValueError("Load a frozen v7 decision with --v7-run and --validation-dir")
        # The weights belong to these names, in whatever order the fusion was trained.
        self.members = {name: name.startswith("dino")
                        for name in self.fusion_model.get("model_names") or ["convnext_v3", "dinov2_v4"]}
        if len(set(self.members.values())) != len(self.members):
            raise ValueError(f"Expected one ConvNeXt and one DINO member at most, got {list(self.members)}")
        self.temperature = float(self.fusion_model.get("vision", {}).get("temperature", 1.0))

        # 1. ConvNeXt-V2 member (convnext_v3)
        cnx_ckpt = _load_checkpoint(convnext_checkpoint)
        self.convnext_backbone = str(cnx_ckpt.get("backbone") or "facebook/convnextv2-large-22k-384")
        cnx_hw = cnx_ckpt.get("full_hw") or [512, 384]
        self.convnext_full_h, self.convnext_full_w = int(cnx_hw[0]), int(cnx_hw[1])
        self.convnext_corner_size = int(cnx_ckpt.get("corner_size") or 256)
        self.convnext_mean = tuple(float(x) for x in (cnx_ckpt.get("mean") or IMAGENET_MEAN))
        self.convnext_std = tuple(float(x) for x in (cnx_ckpt.get("std") or IMAGENET_STD))
        self.convnext_temp = float(cnx_ckpt.get("temperature") or 1.0)
        self.convnext_epoch = int(cnx_ckpt.get("epoch") or 0)

        self.convnext_model = MultiViewPsaOrdinalGrader(self.convnext_backbone)
        self.convnext_model.load_state_dict(_strip_module_prefix(cnx_ckpt["state_dict"]), strict=True)
        self.convnext_model.to(self.device)
        self.convnext_model.eval()

        # 2. DINOv2-Large multi-view member (dinov2_v4)
        dino_ckpt = _load_checkpoint(dinov2_checkpoint)
        self.dino_backbone = str(dino_ckpt.get("backbone") or "facebook/dinov2-large")
        dino_sizes = dino_ckpt.get("sizes") or {}
        dino_full = dino_sizes.get("full") or [512, 384]
        dino_corner = dino_sizes.get("corner") or [384, 384]
        self.dino_full_h, self.dino_full_w = int(dino_full[0]), int(dino_full[1])
        self.dino_corner_h, self.dino_corner_w = int(dino_corner[0]), int(dino_corner[1])
        self.dino_mean = tuple(float(x) for x in (dino_ckpt.get("mean") or IMAGENET_MEAN))
        self.dino_std = tuple(float(x) for x in (dino_ckpt.get("std") or IMAGENET_STD))
        self.dino_temp = float(dino_ckpt.get("temperature") or 1.0)
        self.dino_epoch = int(dino_ckpt.get("epoch") or 0)

        self.dino_model = build_model_from_checkpoint(dino_ckpt)
        self.dino_model.load_state_dict(_strip_module_prefix(dino_ckpt["state_dict"]), strict=True)
        self.dino_model.to(self.device)
        self.dino_model.eval()

        self.backbone_name = f"{self.convnext_backbone} + {self.dino_backbone} + cv_fusion"
        self.epoch = max(self.convnext_epoch, self.dino_epoch)
        self.best_val_mae = self._read_eval_mae(fusion_model_path)
        self._lock = threading.Lock()
        self._warmup()

    @staticmethod
    def _read_eval_mae(fusion_model_path: Path) -> float | None:
        """The error of the two networks together, from the reports beside the fusion.
        None when they do not tell. The error of one network alone is not the answer."""
        folder = fusion_model_path.parent
        for report in (*sorted(folder.glob("ensemble_*_eval_report.json")), folder / "fusion_report.json"):
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
                if "selected_variant" in data:
                    data = data["test"][data["selected_variant"]]
                return float(data["mae_cont"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return None

    def _warmup(self) -> None:
        with torch.inference_mode():
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=self.device.type == "cuda"):
                _ = self.convnext_model(
                    torch.zeros((1, 3, self.convnext_full_h, self.convnext_full_w), device=self.device),
                    torch.zeros((1, 3, self.convnext_full_h, self.convnext_full_w), device=self.device),
                    torch.zeros((1, 4, 3, self.convnext_corner_size, self.convnext_corner_size), device=self.device),
                )
                _ = self.dino_model(
                    torch.zeros((1, 2, 3, self.dino_full_h, self.dino_full_w), device=self.device),
                    torch.zeros((1, 4, 3, self.dino_corner_h, self.dino_corner_w), device=self.device),
                )
        if self.device.type == "cuda":
            torch.cuda.synchronize()

    def health_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "model": self.model_name,
            "backbone": self.backbone_name,
            "device": str(self.device),
            "temperature": round(self.temperature, 4),
            "epoch": self.epoch,
            "best_val_mae": None if self.best_val_mae is None else round(self.best_val_mae, 4),
            "full_hw": [self.convnext_full_h, self.convnext_full_w],
            "corner_size": self.convnext_corner_size,
            "tta": self.use_tta,
            "ensemble": True,
            "members": list(self.members),
            "use_cv_fusion": bool(self.fusion_model.get("use_cv_fusion", False)),
        }

    def grade(self, front_b64: str, back_b64: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        front_raw = _decode_b64_image(front_b64)
        front_portrait, front_rotated = normalize_portrait(front_raw)

        has_back = bool(back_b64 and back_b64.strip())
        if has_back:
            back_raw = _decode_b64_image(back_b64 or "")
            back_portrait, back_rotated = normalize_portrait(back_raw)
        else:
            back_portrait = Image.new("RGB", (self.convnext_full_w, self.convnext_full_h), (128, 128, 128))
            back_rotated = False

        # Prepare ConvNeXt inputs
        cnx_corners = extract_corner_crops(front_portrait, frac=CORNER_FRAC, out_size=self.convnext_corner_size)
        cnx_front = pil_to_norm_tensor(
            front_portrait.resize((self.convnext_full_w, self.convnext_full_h), Image.Resampling.LANCZOS),
            self.convnext_mean,
            self.convnext_std,
        ).unsqueeze(0)
        cnx_back = pil_to_norm_tensor(
            back_portrait.resize((self.convnext_full_w, self.convnext_full_h), Image.Resampling.LANCZOS),
            self.convnext_mean,
            self.convnext_std,
        ).unsqueeze(0)
        cnx_corner_ts = torch.stack(
            [
                pil_to_norm_tensor(cnx_corners[k], self.convnext_mean, self.convnext_std)
                for k in ("tl", "tr", "bl", "br")
            ],
            dim=0,
        ).unsqueeze(0)

        # Prepare DINOv2 inputs
        dino_corners = (
            cnx_corners
            if (self.dino_corner_h == self.convnext_corner_size and self.dino_corner_w == self.convnext_corner_size)
            else extract_corner_crops(front_portrait, frac=CORNER_FRAC, out_size=self.dino_corner_h)
        )
        dino_front = pil_to_norm_tensor(
            front_portrait.resize((self.dino_full_w, self.dino_full_h), Image.Resampling.LANCZOS),
            self.dino_mean,
            self.dino_std,
        )
        dino_back = pil_to_norm_tensor(
            back_portrait.resize((self.dino_full_w, self.dino_full_h), Image.Resampling.LANCZOS),
            self.dino_mean,
            self.dino_std,
        )
        dino_full_t = torch.stack([dino_front, dino_back], dim=0).unsqueeze(0)
        dino_corner_ts = torch.stack(
            [pil_to_norm_tensor(dino_corners[k], self.dino_mean, self.dino_std) for k in ("tl", "tr", "bl", "br")],
            dim=0,
        ).unsqueeze(0)

        # The measurements of extract_card_cv_features.py, from the views that the fusion was fitted on
        cv_feats: dict[str, float] | None = None
        if self.fusion_model.get("use_cv_fusion"):
            loupes = extract_corner_crops(front_portrait, frac=CORNER_FRAC, out_size=STORED_CORNER)
            cv_feats = self._extract_features(
                as_stored(front_portrait),
                as_stored(back_portrait) if has_back else None,
                {name: as_stored(im) for name, im in loupes.items()},
                already_cropped=True,
                back_already_cropped=True,
            )

        with self._lock:
            # Run ConvNeXt v3
            f_dev = cnx_front.to(self.device, non_blocking=True)
            b_dev = cnx_back.to(self.device, non_blocking=True)
            c_dev = cnx_corner_ts.to(self.device, non_blocking=True)
            cnx_views = (
                _convnext_tta_views(f_dev, b_dev, c_dev, self.convnext_mean, self.convnext_std)
                if self.use_tta
                else [(f_dev, b_dev, c_dev)]
            )
            with torch.inference_mode():
                cnx_view_logits = []
                for f_v, b_v, c_v in cnx_views:
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=self.device.type == "cuda"):
                        cnx_view_logits.append(self.convnext_model(f_v, b_v, c_v).float())
                cnx_logits_cpu = torch.stack(cnx_view_logits, dim=0).mean(dim=0).cpu()

            # Run DINOv2 v4
            df_dev = dino_full_t.to(self.device, non_blocking=True)
            dc_dev = dino_corner_ts.to(self.device, non_blocking=True)
            dino_views = self._dino_tta_variants(
                df_dev, dc_dev, None, None, tta=self.use_tta, mean=self.dino_mean, std=self.dino_std,
            )
            with torch.inference_mode():
                cum_sum = None
                for f_v, c_v, e_v, em_v in dino_views:
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=self.device.type == "cuda"):
                        out = self.dino_model(f_v, c_v, e_v, em_v)
                    cum = torch.sigmoid(out["logits"].float())
                    cum_sum = cum if cum_sum is None else cum_sum + cum
                cum_mean = (cum_sum / len(dino_views)).clamp(1e-6, 1.0 - 1e-6)
                dino_logits_cpu = torch.logit(cum_mean).cpu()

        cnx_probs_t, cnx_exp_t = logits_to_grade_probs(cnx_logits_cpu, temperature=self.convnext_temp)
        dino_probs_t, dino_exp_t = logits_to_grade_probs(dino_logits_cpu, temperature=self.dino_temp)

        cnx_probs_np = cnx_probs_t.numpy()
        dino_probs_np = dino_probs_t.numpy()
        prob_map = {name: dino_probs_np if dino else cnx_probs_np for name, dino in self.members.items()}
        if cv_feats is not None and self.fusion_model.get("requires_feature_validity"):
            from extract_card_cv_features import feature_validity
            cv_feats = {"features": cv_feats, "feature_validity": feature_validity(cv_feats)}

        pred_arr, probs_arr = self._predict_fusion(
            self.fusion_model,
            prob_map,
            [cv_feats] if self.fusion_model.get("use_cv_fusion") else None,
        )
        expected_val = float(pred_arr[0])
        probs_list = [float(x) for x in probs_arr[0].tolist()]

        return _format_grade_response(
            probs_list,
            expected_val,
            model_name=self.model_name,
            backbone_name=self.backbone_name,
            temperature=self.temperature,
            front_rotated=front_rotated,
            back_rotated=back_rotated,
            has_back=has_back,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            extra={
                "members": {k: round(float(np.dot(v[0], np.arange(1, 11))), 3) for k, v in prob_map.items()},
            },
        )


def make_handler(service: GraderService | EnsembleGraderService) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] == "/health":
                self._send_json(service.health_payload())
            else:
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != "/grade":
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send_json({"error": "Invalid Content-Length"}, HTTPStatus.BAD_REQUEST)
                return
            if not 0 < length <= MAX_BODY_BYTES:
                self._send_json({"error": "Request body empty or too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
                return
            if (
                not isinstance(body, dict)
                or not isinstance(body.get("front_b64"), str)
                or not body["front_b64"].strip()
            ):
                self._send_json({"error": "JSON body must include non-empty string 'front_b64'"},
                                HTTPStatus.BAD_REQUEST)
                return
            back_b64 = body.get("back_b64")
            if back_b64 is not None and not isinstance(back_b64, str):
                self._send_json({"error": "'back_b64' must be a base64 string when provided"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                extras = {"corners_b64": body["corners_b64"]} if "corners_b64" in body else {}
                result = service.grade(body["front_b64"], back_b64, **extras)
            except Exception as exc:
                self._send_json({"error": f"Failed to grade image: {exc}"}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json(result, HTTPStatus.OK)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Serve ConvNeXt-V2 or Ensemble-v4 PSA 1-10 ordinal card grader over HTTP."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--checkpoint", type=Path, help="Legacy ConvNeXt checkpoint")
    source.add_argument("--v7-run", type=Path, help="Frozen v7 run including final/fit and checkpoint hashes")
    parser.add_argument("--validation-dir", type=Path, help="Released v7 validation views for the startup parity check")
    parser.add_argument(
        "--dinov2-checkpoint",
        type=Path,
        default=None,
        help="Optional path to DINOv2-Large best_multiview_ordinal.pt (enables ensemble mode)",
    )
    parser.add_argument(
        "--fusion-model",
        type=Path,
        default=None,
        help="Optional path to Stage-2 fusion_model.json (required with --dinov2-checkpoint)",
    )
    parser.add_argument("--model-name", default=None, help="Model name reported in responses")
    parser.add_argument("--tta", action="store_true", help="Enable multi-view test-time augmentation")
    parser.add_argument("--no-tta", action="store_true", help="Disable test-time augmentation in ensemble mode")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--device", default="auto")
    args = parser.parse_args()

    if (args.dinov2_checkpoint is None) != (args.fusion_model is None):
        parser.error("--dinov2-checkpoint and --fusion-model must be provided together")

    service: GraderService | EnsembleGraderService
    if args.v7_run is not None:
        from v7.serving import FrozenGrader

        if args.validation_dir is None or args.tta or args.fusion_model is not None:
            parser.error("v7 requires --validation-dir and its own locked inference settings")
        service = FrozenGrader(args.v7_run, args.validation_dir, args.device, args.model_name)
    elif args.dinov2_checkpoint is not None and args.fusion_model is not None:
        service = EnsembleGraderService(
            convnext_checkpoint=args.checkpoint,
            dinov2_checkpoint=args.dinov2_checkpoint,
            fusion_model_path=args.fusion_model,
            model_name=args.model_name or "ensemble-v4",
            device_str=args.device,
            use_tta=not args.no_tta,
        )
    else:
        service = GraderService(
            args.checkpoint,
            model_name=args.model_name or "convnext-v2-large-v2",
            device_str=args.device,
            use_tta=args.tta,
        )
    print(json.dumps({"event": "ready", **service.health_payload()}), flush=True)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(service))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
