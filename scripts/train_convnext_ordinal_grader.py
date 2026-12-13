#!/usr/bin/env python3
"""Train a 6-View ConvNeXt-V2-Large Ordinal PSA 1-10 Grader on DGX Spark.

Why this beats a frozen-vision VLM LoRA for pure PSA grading accuracy:
- Fine-tunes the hierarchical 4x4-stem vision encoder end-to-end on native corner/edge/surface pixels.
- Inspects all 6 views jointly: full front (512x384), full back (512x384), and 4 native-resolution
  corner loupes (256x256) aggregated with learned Attention + Max + Mean pooling so one bad corner
  can dominate the grade (matching real PSA grading standards).
- Predicts 9 cumulative ordinal probabilities P(grade >= k) for k=2..10, trained with
  Ordinal BCE + Huber MAE + monotonicity regularization -> calibrated P(PSA 1..10) probabilities
  directly usable by card-grading-app's EV engine, running in ~50 ms/card.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import math
import os
import random
import re
import time
import warnings
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

# Ensure PyTorch inductor/dynamo cache lookup never fails when running in Docker as an unmapped UID (e.g. 1001)
os.environ.setdefault("USER", "nvidia")
os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", "/tmp/torchinductor")

import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.distributed as dist  # noqa: E402
import torch.nn as nn  # noqa: E402
import torch.nn.functional as F  # noqa: E402
from PIL import Image, ImageEnhance  # noqa: E402
from torch.utils.data import DataLoader, Dataset, Sampler, WeightedRandomSampler  # noqa: E402
from transformers import AutoImageProcessor, ConvNextV2Model  # noqa: E402

IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)


def pil_to_norm_tensor(im: Image.Image, mean: tuple[float, ...], std: tuple[float, ...]) -> torch.Tensor:
    arr = np.asarray(im.convert("RGB"), dtype=np.float32) / 255.0
    t = torch.from_numpy(arr).permute(2, 0, 1)  # (3, H, W)
    mean_t = torch.tensor(mean, dtype=torch.float32).view(3, 1, 1)
    std_t = torch.tensor(std, dtype=torch.float32).view(3, 1, 1)
    return (t - mean_t) / std_t


def normalize_portrait(im: Image.Image) -> tuple[Image.Image, bool]:
    """Rotate landscape cards 90 degrees CCW so every card enters the backbone upright portrait."""
    if im.width > im.height:
        return im.rotate(90, expand=True), True
    return im, False


def encode_six_views(front, back, corners, full_hw, corner_size, mean, std):
    """Normalize a six-view sample identically during evaluation and serving."""
    full_h, full_w = full_hw
    front_resized = front.resize((full_w, full_h), Image.Resampling.LANCZOS)
    back_resized = back.resize((full_w, full_h), Image.Resampling.LANCZOS)
    front_t = pil_to_norm_tensor(front_resized, mean, std)
    back_t = pil_to_norm_tensor(back_resized, mean, std)
    corner_ts = torch.stack(
        [
            pil_to_norm_tensor(
                corners[k].resize((corner_size, corner_size), Image.Resampling.LANCZOS),
                mean,
                std,
            )
            for k in ("tl", "tr", "bl", "br")
        ],
        dim=0,
    )  # (4, 3, C, C)

    return front_t, back_t, corner_ts


class SixViewPsaDataset(Dataset):
    """Loads [front, back, tl, tr, bl, br] with strictly grade-preserving augmentations."""

    def __init__(
        self,
        dataset_dir: Path,
        split_jsonl: Path,
        *,
        full_hw: tuple[int, int] = (512, 384),
        corner_size: int = 256,
        mean: tuple[float, ...] = IMAGENET_MEAN,
        std: tuple[float, ...] = IMAGENET_STD,
        augment: bool = False,
    ) -> None:
        self.dataset_dir = dataset_dir
        self.records = [json.loads(line) for line in split_jsonl.open() if line.strip()]
        self.full_h, self.full_w = full_hw
        self.corner_size = corner_size
        self.mean = mean
        self.std = std
        self.augment = augment

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, idx: int) -> dict[str, Any]:
        rec = self.records[idx]
        paths = rec["paths"]

        with Image.open(self.dataset_dir / paths["front"]) as f_raw:
            front = f_raw.convert("RGB")
        with Image.open(self.dataset_dir / paths["back"]) as b_raw:
            back = b_raw.convert("RGB")

        front, was_landscape = normalize_portrait(front)
        back, _ = normalize_portrait(back)

        corners: dict[str, Image.Image] = {}
        for k in ("tl", "tr", "bl", "br"):
            with Image.open(self.dataset_dir / paths[k]) as c_raw:
                cim = c_raw.convert("RGB")
            if was_landscape:
                cim = cim.rotate(90, expand=True)
            corners[k] = cim

        if was_landscape:
            # After 90 CCW rotation: old TR -> new TL, old BR -> new TR, old TL -> new BL, old BL -> new BR
            corners = {"tl": corners["tr"], "tr": corners["br"], "bl": corners["tl"], "br": corners["bl"]}

        if self.augment:
            # 1. Horizontal flip (preserves exact centering ratio, corner wear, edge wear, surface flaws)
            if random.random() < 0.5:
                front = front.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                back = back.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                corners = {
                    "tl": corners["tr"].transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                    "tr": corners["tl"].transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                    "bl": corners["br"].transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                    "br": corners["bl"].transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                }
            # 2. 180-degree rotation (100% grade-preserving)
            if random.random() < 0.5:
                front = front.rotate(180)
                back = back.rotate(180)
                corners = {
                    "tl": corners["br"].rotate(180),
                    "tr": corners["bl"].rotate(180),
                    "bl": corners["tr"].rotate(180),
                    "br": corners["tl"].rotate(180),
                }
            # 3. Mild scanner/lighting illumination jitter
            bf = random.uniform(0.92, 1.08)
            cf = random.uniform(0.92, 1.08)
            sf = random.uniform(0.95, 1.05)

            def jitter(im: Image.Image) -> Image.Image:
                im = ImageEnhance.Brightness(im).enhance(bf)
                im = ImageEnhance.Contrast(im).enhance(cf)
                return ImageEnhance.Color(im).enhance(sf)

            front = jitter(front)
            back = jitter(back)
            corners = {k: jitter(v) for k, v in corners.items()}

        front_t, back_t, corner_ts = encode_six_views(
            front, back, corners, (self.full_h, self.full_w), self.corner_size, self.mean, self.std
        )
        source = rec.get("source")
        return {
            "front": front_t,
            "back": back_t,
            "corners": corner_ts,
            "grade": torch.tensor(int(rec["grade"]), dtype=torch.long),
            "sport": rec["sport"],
            "source": "" if source is None else str(source),
            "id": rec["id"],
        }


class MultiViewPsaOrdinalGrader(nn.Module):
    """Shared ConvNeXt-V2 backbone with worst-corner-aware pooling and cumulative ordinal PSA 1-10 head."""

    def __init__(self, backbone_name: str, dropout: float = 0.30) -> None:
        super().__init__()
        self.backbone = ConvNextV2Model.from_pretrained(backbone_name)
        dim = self.backbone.config.hidden_sizes[-1]
        self.dim = dim

        # Learned corner salience scorer so a single dinged corner can dominate the corner vector
        self.corner_attn = nn.Sequential(
            nn.LayerNorm(dim),
            nn.Linear(dim, dim // 4),
            nn.GELU(),
            nn.Linear(dim // 4, 1),
        )

        # Fuse: [front, back, corner_attn, corner_max, corner_mean] -> 5 * dim
        self.head = nn.Sequential(
            nn.LayerNorm(dim * 5),
            nn.Dropout(dropout),
            nn.Linear(dim * 5, 512),
            nn.GELU(),
            nn.LayerNorm(512),
            nn.Dropout(dropout * 0.7),
            nn.Linear(512, 9),  # 9 cumulative thresholds: P(grade >= 2) .. P(grade >= 10)
        )

    def _encode(self, x: torch.Tensor) -> torch.Tensor:
        return self.backbone(pixel_values=x).pooler_output  # (N, dim)

    def forward(self, front: torch.Tensor, back: torch.Tensor, corners: torch.Tensor) -> torch.Tensor:
        b = front.shape[0]
        # Encode full front + back in one batched pass (same 512x384 spatial size)
        fb = torch.cat([front, back], dim=0)  # (2B, 3, H, W)
        fb_feat = self._encode(fb)
        f_front, f_back = fb_feat[:b], fb_feat[b:]

        # Encode all 4B native-res corners in one batched pass (same 256x256 spatial size)
        c_flat = corners.view(b * 4, corners.shape[2], corners.shape[3], corners.shape[4])
        c_feat = self._encode(c_flat).view(b, 4, self.dim)  # (B, 4, dim)

        attn_w = torch.softmax(self.corner_attn(c_feat), dim=1)  # (B, 4, 1)
        c_attn = (c_feat * attn_w).sum(dim=1)
        c_max = c_feat.max(dim=1).values
        c_mean = c_feat.mean(dim=1)

        fused = torch.cat([f_front, f_back, c_attn, c_max, c_mean], dim=-1)
        return self.head(fused)  # (B, 9) cumulative logits


def ordinal_loss(logits: torch.Tensor, grades: torch.Tensor) -> torch.Tensor:
    """Combined Cumulative Ordinal BCE + Expected-Grade Huber + Monotonicity Penalty."""
    thresholds = torch.arange(2, 11, device=grades.device).unsqueeze(0)  # (1, 9)
    targets = (grades.unsqueeze(1) >= thresholds).float()  # (B, 9)
    bce = F.binary_cross_entropy_with_logits(logits, targets)

    probs = torch.sigmoid(logits)
    expected_grade = 1.0 + probs.sum(dim=1)  # continuous in [1, 10]
    huber = F.smooth_l1_loss(expected_grade, grades.float(), beta=0.5)

    # Encourage monotonic cumulative probabilities: P(>= k+1) <= P(>= k)
    mono = F.relu(probs[:, 1:] - probs[:, :-1]).mean()
    return bce + 0.5 * huber + 0.2 * mono


def logits_to_grade_probs(logits: torch.Tensor, temperature: float = 1.0) -> tuple[torch.Tensor, torch.Tensor]:
    """Convert cumulative logits (B, 9) -> calibrated 10-class probs (B, 10) and expected grade (B,)."""
    cum = torch.sigmoid(logits / max(temperature, 1e-4))
    # Enforce monotonic non-increasing cumulative survival curve via cummin
    cum_mono, _ = torch.cummin(cum, dim=1)
    ones = torch.ones((cum.shape[0], 1), device=cum.device, dtype=cum.dtype)
    zeros = torch.zeros((cum.shape[0], 1), device=cum.device, dtype=cum.dtype)
    padded = torch.cat([ones, cum_mono, zeros], dim=1)  # (B, 11)
    probs = (padded[:, :-1] - padded[:, 1:]).clamp(min=0.0)
    probs = probs / probs.sum(dim=1, keepdim=True).clamp(min=1e-8)
    grade_vals = torch.arange(1, 11, device=cum.device, dtype=cum.dtype).unsqueeze(0)
    expected = (probs * grade_vals).sum(dim=1)
    return probs, expected


def fit_temperature(val_logits: torch.Tensor, val_grades: torch.Tensor) -> float:
    """Fit post-hoc scalar temperature on validation cumulative logits to minimize NLL/BCE."""
    thresholds = torch.arange(2, 11, device=val_grades.device).unsqueeze(0)
    targets = (val_grades.unsqueeze(1) >= thresholds).float()
    best_t, best_loss = 1.0, float("inf")
    for t in np.linspace(0.5, 2.5, 41):
        loss = float(F.binary_cross_entropy_with_logits(val_logits / float(t), targets).item())
        if loss < best_loss:
            best_loss = loss
            best_t = float(t)
    return round(best_t, 3)


@torch.no_grad()
def evaluate(
    model: MultiViewPsaOrdinalGrader,
    loader: DataLoader,
    device: torch.device,
    *,
    temperature: float = 1.0,
    tag: str = "val",
) -> tuple[dict[str, Any], torch.Tensor, torch.Tensor]:
    model.eval()
    all_logits: list[torch.Tensor] = []
    all_grades: list[torch.Tensor] = []
    all_sports: list[str] = []
    all_sources: list[str] = []

    t0 = time.time()
    for batch in loader:
        front = batch["front"].to(device, non_blocking=True)
        back = batch["back"].to(device, non_blocking=True)
        corners = batch["corners"].to(device, non_blocking=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=device.type == "cuda"):
            logits = model(front, back, corners)
        all_logits.append(logits.float().cpu())
        all_grades.append(batch["grade"])
        all_sports.extend(batch["sport"])
        batch_sources = batch.get("source")
        if batch_sources is not None:
            all_sources.extend("" if s is None else str(s) for s in batch_sources)
        else:
            all_sources.extend([""] * len(batch["grade"]))

    logits_t = torch.cat(all_logits, dim=0)
    grades_t = torch.cat(all_grades, dim=0)
    probs, expected = logits_to_grade_probs(logits_t, temperature=temperature)
    pred_int = expected.round().clamp(1, 10).long()

    abs_err_int = (pred_int - grades_t).abs().float()
    abs_err_cont = (expected - grades_t.float()).abs()
    exact = float((pred_int == grades_t).float().mean().item())
    within1 = float((abs_err_int <= 1).float().mean().item())
    mae_int = float(abs_err_int.mean().item())
    mae_cont = float(abs_err_cont.mean().item())
    rmse_cont = float(torch.sqrt(((expected - grades_t.float()) ** 2).mean()).item())

    by_sport: dict[str, list[float]] = defaultdict(list)
    by_grade: dict[int, list[float]] = defaultdict(list)
    by_source: dict[str, list[float]] = defaultdict(list)
    for sp, src, g, err in zip(all_sports, all_sources, grades_t.tolist(), abs_err_cont.tolist(), strict=True):
        by_sport[sp].append(err)
        by_grade[g].append(err)
        if src:
            by_source[src].append(err)

    # Also compute bucketed PSA 6..10 Brier score (directly measures EV probability calibration!)
    # Bucket grades <=6 into index 0 ('6'), 7->1, 8->2, 9->3, 10->4
    p6_10 = torch.stack([probs[:, :6].sum(dim=1), probs[:, 6], probs[:, 7], probs[:, 8], probs[:, 9]], dim=1)
    y_bucket = (grades_t.clamp(min=6) - 6).long()
    y_onehot = F.one_hot(y_bucket, num_classes=5).float()
    brier_6_10 = float(((p6_10 - y_onehot) ** 2).sum(dim=1).mean().item())

    metrics = {
        "tag": tag,
        "n": int(len(grades_t)),
        "temperature": temperature,
        "mae_cont": round(mae_cont, 4),
        "mae_int": round(mae_int, 4),
        "rmse_cont": round(rmse_cont, 4),
        "exact_acc": round(exact, 4),
        "within1_acc": round(within1, 4),
        "brier_psa6_10": round(brier_6_10, 4),
        "elapsed_s": round(time.time() - t0, 1),
        "per_sport_mae": {
            s: {"n": len(es), "mae": round(sum(es) / len(es), 3)}
            for s, es in sorted(by_sport.items(), key=lambda kv: -len(kv[1]))
        },
        "per_grade_mae": {
            str(g): {"n": len(es), "mae": round(sum(es) / len(es), 3)}
            for g, es in sorted(by_grade.items())
        },
    }
    if by_source:
        metrics["per_source_mae"] = {
            s: {"n": len(es), "mae": round(sum(es) / len(es), 3)}
            for s, es in sorted(by_source.items(), key=lambda kv: -len(kv[1]))
        }
    return metrics, logits_t, grades_t


def compute_grade_weights(records: list[dict[str, Any]], power: float = 0.5) -> list[float]:
    counts = Counter(int(r["grade"]) for r in records)
    return [1.0 / (counts[int(r["grade"])] ** power) for r in records]


def make_balanced_sampler(records: list[dict[str, Any]], power: float = 0.5) -> WeightedRandomSampler:
    weights = compute_grade_weights(records, power=power)
    return WeightedRandomSampler(weights=weights, num_samples=len(records), replacement=True)


class DistributedWeightedSampler(Sampler[int]):
    """Deterministic grade-balanced sampler that shards weighted draws equally across DDP ranks."""

    def __init__(
        self,
        records: list[dict[str, Any]],
        num_replicas: int,
        rank: int,
        power: float = 0.5,
        seed: int = 42,
    ) -> None:
        if num_replicas <= 0:
            raise ValueError(f"num_replicas must be positive, got {num_replicas}")
        if rank < 0 or rank >= num_replicas:
            raise ValueError(f"rank must be in [0, {num_replicas}), got {rank}")
        self.num_replicas = num_replicas
        self.rank = rank
        self.power = power
        self.seed = seed
        self.epoch = 0
        self.num_samples = math.ceil(len(records) / num_replicas)
        self.total_size = self.num_samples * num_replicas
        self.weights = torch.as_tensor(compute_grade_weights(records, power=power), dtype=torch.double)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = epoch

    def __iter__(self) -> Iterator[int]:
        if self.total_size == 0:
            return iter([])
        generator = torch.Generator()
        generator.manual_seed(self.seed + self.epoch)
        indices = torch.multinomial(
            self.weights,
            self.total_size,
            replacement=True,
            generator=generator,
        ).tolist()
        return iter(indices[self.rank : self.total_size : self.num_replicas])

    def __len__(self) -> int:
        return self.num_samples


def strip_module_prefix(state_dict: dict[str, Any]) -> dict[str, Any]:
    """Strip leading 'module.' prefix from DDP-wrapped state dicts."""
    return {(k[len("module.") :] if k.startswith("module.") else k): v for k, v in state_dict.items()}


def get_dist_env() -> tuple[bool, int, int, int]:
    """Return (is_distributed, rank, local_rank, world_size) from torchrun environment variables."""
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    if world_size > 1:
        rank = int(os.environ.get("RANK", "0"))
        local_rank = int(os.environ.get("LOCAL_RANK", "0"))
        return True, rank, local_rank, world_size
    return False, 0, 0, 1


def make_lr_lambda(total_steps: int, warmup_steps: int) -> Callable[[int], float]:
    """Linear warmup followed by cosine decay down to 5% of peak learning rate."""

    def lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        progress = min(1.0, (step - warmup_steps) / float(max(1, total_steps - warmup_steps)))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * progress))

    return lr_lambda


def compute_resume_step(start_epoch: int, steps_per_epoch: int) -> int:
    """Compute optimizer step offset corresponding to the start of `start_epoch` (1-based)."""
    return max(0, start_epoch - 1) * steps_per_epoch


def advance_scheduler_to_step(scheduler: Any, opt_step: int) -> None:
    """Fast-forward a freshly initialized LambdaLR to `opt_step` without restarting warmup."""
    if opt_step <= 0:
        return
    scheduler.last_epoch = opt_step - 1
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        scheduler.step()
    scheduler._step_count = opt_step + 1


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train 6-View ConvNeXt-V2-Large Ordinal PSA Grader")
    parser.add_argument("--dataset_dir", type=Path, required=True)
    parser.add_argument("--v7_schedule", action="store_true", help="Use v7 exposure budgets for training")
    parser.add_argument(
        "--selection_only", action="store_true", help="Select on validation MAE without calibration or test access"
    )
    parser.add_argument("--output_dir", type=Path, required=True)
    parser.add_argument("--backbone", default="facebook/convnextv2-large-22k-384")
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--batch_size", type=int, default=8)
    parser.add_argument("--grad_accum", type=int, default=2)
    parser.add_argument("--backbone_lr", type=float, default=3e-5)
    parser.add_argument("--head_lr", type=float, default=3e-4)
    parser.add_argument("--full_h", type=int, default=512)
    parser.add_argument("--full_w", type=int, default=384)
    parser.add_argument("--corner_size", type=int, default=256)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--tb_logdir", type=Path, default=None)
    parser.add_argument("--log_every", type=int, default=25)
    parser.add_argument(
        "--resume",
        type=Path,
        default=None,
        help="Path to saved checkpoint (best_convnext_ordinal.pt or last_convnext_ordinal.pt) to resume from",
    )
    parser.add_argument(
        "--start_epoch",
        type=int,
        default=None,
        help="Explicit 1-based epoch to start from (defaults to ckpt['epoch'] + 1 when --resume is given, else 1)",
    )
    return parser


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
        print(
            "[TB] torch.utils.tensorboard not installed; relying on metrics_stream.jsonl",
            flush=True,
        )
        return None
    tb_logdir.mkdir(parents=True, exist_ok=True)
    writer = SummaryWriter(log_dir=str(tb_logdir))
    print(f"[TB] Live TensorBoard logging enabled -> {tb_logdir}", flush=True)
    return writer


def log_eval_to_tb(
    writer: Any | None,
    metrics: dict[str, Any],
    *,
    prefix: str,
    step: int,
    temperature: float | None = None,
    walltime: float | None = None,
) -> None:
    if writer is None:
        return
    scalar_map = (
        ("mae_cont", f"{prefix}/mae"),
        ("mae_int", f"{prefix}/mae_int"),
        ("rmse_cont", f"{prefix}/rmse"),
        ("exact_acc", f"{prefix}/exact_acc"),
        ("within1_acc", f"{prefix}/within1_acc"),
        ("brier_psa6_10", f"{prefix}/brier_psa6_10"),
    )
    for src_key, tag in scalar_map:
        val = metrics.get(src_key)
        if val is not None:
            writer.add_scalar(tag, float(val), global_step=step, walltime=walltime)

    temp_val = temperature if temperature is not None else metrics.get("temperature")
    if temp_val is not None:
        writer.add_scalar(f"{prefix}/temperature", float(temp_val), global_step=step, walltime=walltime)

    for grade, info in (metrics.get("per_grade_mae") or {}).items():
        if isinstance(info, dict) and info.get("mae") is not None:
            writer.add_scalar(
                f"{prefix}_grade_mae/psa_{_clean_tag(str(grade))}",
                float(info["mae"]),
                global_step=step,
                walltime=walltime,
            )

    for source, info in (metrics.get("per_source_mae") or {}).items():
        if isinstance(info, dict) and info.get("mae") is not None:
            writer.add_scalar(
                f"{prefix}_source_mae/{_clean_tag(source)}",
                float(info["mae"]),
                global_step=step,
                walltime=walltime,
            )

    for sport, info in (metrics.get("per_sport_mae") or {}).items():
        if isinstance(info, dict) and info.get("mae") is not None:
            writer.add_scalar(
                f"{prefix}_sport_mae/{_clean_tag(sport)}",
                float(info["mae"]),
                global_step=step,
                walltime=walltime,
            )


def main() -> None:
    args = build_arg_parser().parse_args()

    is_distributed, rank, local_rank, world_size = get_dist_env()
    is_main_process = rank == 0

    if is_distributed and torch.cuda.is_available():
        torch.cuda.set_device(local_rank)
        device = torch.device("cuda", local_rank)
    else:
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    tb_writer: Any | None = None
    try:
        if is_distributed:
            backend = "nccl" if device.type == "cuda" else "gloo"
            dist.init_process_group(backend=backend, timeout=datetime.timedelta(minutes=30))

        if is_main_process:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            tb_writer = init_tb_writer(args.tb_logdir)
        stream_path = args.output_dir / "metrics_stream.jsonl"

        torch.manual_seed(42 + rank)
        random.seed(42 + rank)
        np.random.seed(42 + rank)

        img_proc = AutoImageProcessor.from_pretrained(args.backbone)
        mean = tuple(float(x) for x in getattr(img_proc, "image_mean", IMAGENET_MEAN))
        std = tuple(float(x) for x in getattr(img_proc, "image_std", IMAGENET_STD))
        if is_main_process:
            dist_info = f" | ddp_world_size={world_size}" if is_distributed else ""
            print(f"Backbone={args.backbone} | device={device}{dist_info} | mean={mean} std={std}", flush=True)

        train_ds = SixViewPsaDataset(
            args.dataset_dir,
            args.dataset_dir / "train.jsonl",
            full_hw=(args.full_h, args.full_w),
            corner_size=args.corner_size,
            mean=mean,
            std=std,
            augment=True,
        )
        val_ds = SixViewPsaDataset(
            args.dataset_dir,
            args.dataset_dir / "val.jsonl",
            full_hw=(args.full_h, args.full_w),
            corner_size=args.corner_size,
            mean=mean,
            std=std,
            augment=False,
        )
        test_ds = None
        if not args.selection_only:
            test_ds = SixViewPsaDataset(
                args.dataset_dir,
                args.dataset_dir / "test.jsonl",
                full_hw=(args.full_h, args.full_w),
                corner_size=args.corner_size,
                mean=mean,
                std=std,
                augment=False,
            )
        if is_main_process:
            test_n = len(test_ds) if test_ds is not None else "withheld"
            print(f"Splits: train={len(train_ds)}, val={len(val_ds)}, test={test_n}", flush=True)

        pin_memory = device.type == "cuda"
        save_checkpoint = torch.save
        if args.v7_schedule:
            from v7.training import save_checkpoint
            from v7.v7_batches import TrainingBatches

            train_sampler = TrainingBatches(train_ds.records, args.batch_size, world_size, rank)
            train_loader = DataLoader(
                train_ds, batch_sampler=train_sampler, num_workers=args.workers, pin_memory=pin_memory
            )
        else:
            if is_distributed:
                train_sampler = DistributedWeightedSampler(
                    train_ds.records, num_replicas=world_size, rank=rank, power=0.5, seed=42
                )
            else:
                train_sampler = make_balanced_sampler(train_ds.records, power=0.5)
            train_loader = DataLoader(
                train_ds,
                batch_size=args.batch_size,
                sampler=train_sampler,
                num_workers=args.workers,
                pin_memory=pin_memory,
                drop_last=True,
            )
        val_loader = (
            DataLoader(
                val_ds,
                batch_size=args.batch_size,
                shuffle=False,
                num_workers=args.workers,
                pin_memory=pin_memory,
            )
            if is_main_process
            else None
        )
        test_loader = (
            DataLoader(
                test_ds,
                batch_size=args.batch_size,
                shuffle=False,
                num_workers=args.workers,
                pin_memory=pin_memory,
            )
            if is_main_process and test_ds is not None
            else None
        )

        raw_model = MultiViewPsaOrdinalGrader(args.backbone).to(device)
        if is_main_process:
            n_params = sum(p.numel() for p in raw_model.parameters()) / 1e6
            print(f"Model loaded: {n_params:.1f}M trainable parameters", flush=True)

        best_mae = float("inf")
        best_temp = 1.0
        start_epoch = args.start_epoch if args.start_epoch is not None else 1
        resume_ckpt: dict[str, Any] | None = None

        if args.resume is not None:
            if args.resume.is_file():
                resume_ckpt = torch.load(args.resume, map_location="cpu", weights_only=True)
                raw_model.load_state_dict(strip_module_prefix(resume_ckpt["state_dict"]))
                if is_main_process:
                    best_mae = float(resume_ckpt.get("best_val_mae", float("inf")))
                    best_temp = 1.0 if args.selection_only else float(resume_ckpt.get("temperature", 1.0))
                    if args.start_epoch is None:
                        start_epoch = int(resume_ckpt.get("epoch", 0)) + 1
            elif is_main_process or args.v7_schedule:
                raise FileNotFoundError(f"Resume checkpoint not found on rank {rank}: {args.resume}")

        if is_distributed:
            start_epoch_t = torch.tensor([start_epoch], dtype=torch.long, device=device)
            dist.broadcast(start_epoch_t, src=0)
            start_epoch = int(start_epoch_t.item())

        if start_epoch < 1:
            raise ValueError(f"start_epoch must be >= 1, got {start_epoch}")

        model: nn.Module
        if is_distributed:
            model = torch.nn.parallel.DistributedDataParallel(
                raw_model,
                device_ids=[local_rank] if device.type == "cuda" else None,
                find_unused_parameters=False,
            )
        else:
            model = raw_model

        backbone_params = list(raw_model.backbone.parameters())
        head_params = list(raw_model.corner_attn.parameters()) + list(raw_model.head.parameters())
        optimizer = torch.optim.AdamW(
            [
                {"params": backbone_params, "lr": args.backbone_lr, "weight_decay": 0.02},
                {"params": head_params, "lr": args.head_lr, "weight_decay": 0.01},
            ]
        )
        steps_per_epoch = math.ceil(len(train_loader) / args.grad_accum)
        total_steps = steps_per_epoch * args.epochs
        warmup_steps = max(10, int(total_steps * 0.08))
        scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, make_lr_lambda(total_steps, warmup_steps))

        history: list[dict[str, Any]] = []
        t_start = time.time()
        opt_step = 0

        if args.resume is not None:
            has_opt_local = int(resume_ckpt is not None and "optimizer_state_dict" in resume_ckpt)
            has_sched_local = int(resume_ckpt is not None and "scheduler_state_dict" in resume_ckpt)
            if is_distributed:
                state_flags = torch.tensor([has_opt_local, has_sched_local], dtype=torch.long, device=device)
                dist.all_reduce(state_flags, op=dist.ReduceOp.MIN)
                all_have_opt = bool(state_flags[0].item())
                all_have_sched = bool(state_flags[1].item())
            else:
                all_have_opt = bool(has_opt_local)
                all_have_sched = bool(has_sched_local)

            restored_opt = False
            restored_sched = False
            if all_have_opt and resume_ckpt is not None:
                optimizer.load_state_dict(resume_ckpt["optimizer_state_dict"])
                restored_opt = True

            use_ckpt_sched = (
                all_have_sched
                and resume_ckpt is not None
                and (args.start_epoch is None or args.start_epoch == int(resume_ckpt.get("epoch", 0)) + 1)
            )
            if use_ckpt_sched and resume_ckpt is not None:
                scheduler.load_state_dict(resume_ckpt["scheduler_state_dict"])
                restored_sched = True
                sched_last_epoch = int(resume_ckpt["scheduler_state_dict"].get("last_epoch", -1))
                default_step = compute_resume_step(start_epoch, steps_per_epoch)
                opt_step = int(
                    resume_ckpt.get("opt_step", sched_last_epoch if sched_last_epoch >= 0 else default_step)
                )
            else:
                opt_step = compute_resume_step(start_epoch, steps_per_epoch)
                advance_scheduler_to_step(scheduler, opt_step)

            if is_distributed:
                opt_step_t = torch.tensor([opt_step], dtype=torch.long, device=device)
                dist.broadcast(opt_step_t, src=0)
                opt_step = int(opt_step_t.item())

            if is_main_process:
                lr_bb = float(optimizer.param_groups[0]["lr"])
                lr_hd = float(optimizer.param_groups[1]["lr"])
                print(
                    f"[RESUME] Loaded {args.resume} | start_epoch={start_epoch}/{args.epochs} | "
                    f"opt_step={opt_step}/{total_steps} | best_val_mae={best_mae:.4f} | T={best_temp} | "
                    f"opt_state={restored_opt} | sched_state={restored_sched} | "
                    f"lr_backbone={lr_bb:.2e} | lr_head={lr_hd:.2e}",
                    flush=True,
                )
        elif start_epoch > 1:
            opt_step = compute_resume_step(start_epoch, steps_per_epoch)
            advance_scheduler_to_step(scheduler, opt_step)

        if is_main_process and args.resume is not None:
            from v7.training import restore_legacy_best, restore_run

            if args.v7_schedule:
                restore_run(args.resume, resume_ckpt, args.output_dir, "convnext", start_epoch)
            else:
                restore_legacy_best(args.resume, resume_ckpt, args.output_dir, "convnext")

        for epoch in range(start_epoch, args.epochs + 1):
            if args.v7_schedule or isinstance(train_sampler, DistributedWeightedSampler):
                train_sampler.set_epoch(epoch)
            model.train()
            running_loss = 0.0
            n_batches = 0
            window_loss = 0.0
            window_batches = 0
            optimizer.zero_grad(set_to_none=True)

            for step, batch in enumerate(train_loader, 1):
                front = batch["front"].to(device, non_blocking=True)
                back = batch["back"].to(device, non_blocking=True)
                corners = batch["corners"].to(device, non_blocking=True)
                grades = batch["grade"].to(device, non_blocking=True)

                window_start = ((step - 1) // args.grad_accum) * args.grad_accum
                accumulation = min(args.grad_accum, len(train_loader) - window_start)
                is_update_step = step == window_start + accumulation
                sync_ctx = (
                    model.no_sync()
                    if (is_distributed and not is_update_step)
                    else contextlib.nullcontext()
                )
                with sync_ctx:
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=device.type == "cuda"):
                        logits = model(front, back, corners)
                        loss = ordinal_loss(logits, grades)
                    (loss / accumulation).backward()

                batch_loss = float(loss.detach().cpu())
                running_loss += batch_loss
                n_batches += 1
                window_loss += batch_loss
                window_batches += 1

                if is_update_step:
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
                    optimizer.step()
                    scheduler.step()
                    optimizer.zero_grad(set_to_none=True)
                    opt_step += 1

                    if args.log_every > 0 and (opt_step == 1 or opt_step % args.log_every == 0):
                        if is_distributed:
                            win_stats = torch.tensor(
                                [window_loss, float(window_batches)],
                                dtype=torch.float64,
                                device=device,
                            )
                            dist.all_reduce(win_stats, op=dist.ReduceOp.SUM)
                            step_loss = float(win_stats[0].item() / max(1.0, win_stats[1].item()))
                        else:
                            step_loss = window_loss / max(1, window_batches)
                        window_loss = 0.0
                        window_batches = 0
                        if is_main_process:
                            lr_backbone = float(optimizer.param_groups[0]["lr"])
                            lr_head = float(optimizer.param_groups[1]["lr"])
                            now = time.time()
                            print(
                                f"Epoch {epoch:2d}/{args.epochs} | step {opt_step}/{total_steps} | "
                                f"loss={step_loss:.4f} | lr={lr_backbone:.2e}",
                                flush=True,
                            )
                            append_metric_event(
                                stream_path,
                                {
                                    "type": "step",
                                    "step": opt_step,
                                    "epoch": epoch,
                                    "train_loss": round(step_loss, 6),
                                    "lr_backbone": lr_backbone,
                                    "lr_head": lr_head,
                                    "ts": now,
                                },
                            )
                            if tb_writer is not None:
                                tb_writer.add_scalar("train/loss", step_loss, global_step=opt_step, walltime=now)
                                tb_writer.add_scalar(
                                    "train/lr_backbone", lr_backbone, global_step=opt_step, walltime=now
                                )
                                tb_writer.add_scalar("train/lr_head", lr_head, global_step=opt_step, walltime=now)
                                tb_writer.flush()

            if is_distributed:
                loss_stats = torch.tensor([running_loss, float(n_batches)], dtype=torch.float64, device=device)
                dist.all_reduce(loss_stats, op=dist.ReduceOp.SUM)
                avg_loss = float(loss_stats[0].item() / max(1.0, loss_stats[1].item()))
                dist.barrier()
            else:
                avg_loss = running_loss / max(1, n_batches)

            if is_main_process:
                assert val_loader is not None
                val_m, val_logits, val_grades = evaluate(
                    raw_model, val_loader, device, temperature=1.0, tag=f"epoch{epoch}_val"
                )
                temp = 1.0 if args.selection_only else fit_temperature(val_logits, val_grades)
                epoch_ts = time.time()
                elapsed_m = (epoch_ts - t_start) / 60.0
                print(
                    f"Epoch {epoch:2d}/{args.epochs} | train_loss={avg_loss:.4f} | "
                    f"val_mae={val_m['mae_cont']:.4f} (int={val_m['mae_int']:.4f}) | "
                    f"exact={val_m['exact_acc']:.1%} | within1={val_m['within1_acc']:.1%} | "
                    f"brier={val_m['brier_psa6_10']:.4f} | T={temp} | elapsed={elapsed_m:.1f}m",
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
                    tb_writer.add_scalar("train/loss_epoch", avg_loss, global_step=epoch, walltime=epoch_ts)
                    log_eval_to_tb(
                        tb_writer,
                        val_m,
                        prefix="val",
                        step=epoch,
                        temperature=temp,
                        walltime=epoch_ts,
                    )
                    tb_writer.flush()

                if val_m["mae_cont"] < best_mae:
                    best_mae = val_m["mae_cont"]
                    best_temp = temp
                    ckpt = {
                        "backbone": args.backbone,
                        "full_hw": [args.full_h, args.full_w],
                        "corner_size": args.corner_size,
                        "mean": list(mean),
                        "std": list(std),
                        "temperature": best_temp,
                        "best_val_mae": best_mae,
                        "epoch": epoch,
                        "state_dict": raw_model.state_dict(),
                    }
                    save_checkpoint(ckpt, args.output_dir / "best_convnext_ordinal.pt")
                    print(f"  -> Saved new best checkpoint (val_mae={best_mae:.4f}, T={best_temp})", flush=True)

                last_ckpt = {
                    "backbone": args.backbone,
                    "full_hw": [args.full_h, args.full_w],
                    "corner_size": args.corner_size,
                    "mean": list(mean),
                    "std": list(std),
                    "temperature": best_temp,
                    "best_val_mae": best_mae,
                    "epoch": epoch,
                    "opt_step": opt_step,
                    "state_dict": raw_model.state_dict(),
                    "optimizer_state_dict": optimizer.state_dict(),
                    "scheduler_state_dict": scheduler.state_dict(),
                }
                save_checkpoint(last_ckpt, args.output_dir / "last_convnext_ordinal.pt")

            if is_distributed:
                dist.barrier()

        # Final held-out test evaluation using best calibrated checkpoint (rank 0 only)
        if is_main_process and not args.selection_only:
            assert test_loader is not None
            print("\nLoading best calibrated checkpoint for held-out test evaluation...", flush=True)
            best_ckpt_path = args.output_dir / "best_convnext_ordinal.pt"
            best_ckpt = torch.load(best_ckpt_path, map_location=device, weights_only=True)
            raw_model.load_state_dict(strip_module_prefix(best_ckpt["state_dict"]))
            test_m, _, _ = evaluate(
                raw_model, test_loader, device, temperature=best_ckpt["temperature"], tag="final_test"
            )
            test_ts = time.time()
            print("=== FINAL HELD-OUT TEST METRICS ===\n" + json.dumps(test_m, indent=2), flush=True)

            test_step = args.epochs + 1
            append_metric_event(
                stream_path,
                {
                    "type": "test",
                    "epoch": test_step,
                    "step": opt_step,
                    "best_epoch": int(best_ckpt["epoch"]),
                    "temp": float(best_ckpt["temperature"]),
                    "test": test_m,
                    "ts": test_ts,
                },
            )
            if tb_writer is not None:
                log_eval_to_tb(
                    tb_writer,
                    test_m,
                    prefix="test",
                    step=test_step,
                    temperature=float(best_ckpt["temperature"]),
                    walltime=test_ts,
                )
                tb_writer.flush()

            summary = {
                "backbone": args.backbone,
                "best_epoch": best_ckpt["epoch"],
                "best_val_mae": best_ckpt["best_val_mae"],
                "temperature": best_ckpt["temperature"],
                "final_test": test_m,
                "history": history,
            }
            with (args.output_dir / "metrics.json").open("w") as f:
                json.dump(summary, f, indent=2)
            print(f"Saved full metrics to {args.output_dir / 'metrics.json'}", flush=True)

        if is_distributed:
            dist.barrier()
    finally:
        if tb_writer is not None:
            tb_writer.flush()
            tb_writer.close()
        if is_distributed and dist.is_initialized():
            dist.destroy_process_group()


if __name__ == "__main__":
    main()
