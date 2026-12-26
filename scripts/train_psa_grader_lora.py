#!/usr/bin/env python3
"""Fine-tune Qwen2.5-VL-7B-Instruct with LoRA as an All-Sports PSA 1-10 card grader on DGX Spark.

Trains strictly on real PSA-graded sports cards (front, back, and 4 native-resolution corner loupes
with 100% of the PSA slab header cropped off). Computes loss ONLY on the assistant JSON response,
uses inverse-sqrt grade-balanced sampling so grades 1-10 all get strong gradient signal, and
evaluates exact-match accuracy, within-1 accuracy, MAE, and per-sport/per-grade breakdown on
the held-out validation and test splits.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import torch
from peft import LoraConfig, get_peft_model
from PIL import Image, ImageEnhance
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler
from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration, get_cosine_schedule_with_warmup

PSA_TIER_LABELS: dict[int, str] = {
    1: "PR 1",
    2: "GOOD 2",
    3: "VG 3",
    4: "VG-EX 4",
    5: "EX 5",
    6: "EX-MT 6",
    7: "NM 7",
    8: "NM-MT 8",
    9: "MINT 9",
    10: "GEM-MT 10",
}

GRADING_PROMPT = (
    "You are a calibrated PSA sports card grader inspecting this raw card across all sports.\n"
    "Attached images in exact order: front, back, corner_tl, corner_tr, corner_bl, corner_br.\n"
    "Evaluate centering, corners, edges, and surface strictly by PSA 1-10 standards.\n"
    'Respond ONLY with a single JSON object: {"psa_grade": <integer 1-10>, "grade_label": "<PSA tier>"}'
)

IMAGE_KEYS = ("front", "back", "tl", "tr", "bl", "br")
IMAGE_LABELS = ("front", "back", "corner_tl", "corner_tr", "corner_bl", "corner_br")
GRADE_JSON_RE = re.compile(r'"psa_grade"\s*:\s*(\d{1,2})')


def _resize_to_multiple_of_28(im: Image.Image, target_max_side: int) -> Image.Image:
    w, h = im.size
    scale = min(1.0, target_max_side / float(max(w, h)))
    nw = max(28, int(round((w * scale) / 28.0)) * 28)
    nh = max(28, int(round((h * scale) / 28.0)) * 28)
    if (nw, nh) != (w, h):
        return im.resize((nw, nh), Image.Resampling.LANCZOS)
    return im


def load_six_images(
    dataset_dir: Path,
    record: dict[str, Any],
    *,
    full_max_side: int = 504,
    corner_size: int = 224,
    augment: bool = False,
    rng: random.Random | None = None,
) -> list[Image.Image]:
    """Load [front, back, tl, tr, bl, br] sized cleanly to multiples of 28px for Qwen2.5-VL."""
    paths = record["paths"]
    imgs: list[Image.Image] = []
    b_factor = 1.0
    c_factor = 1.0
    if augment and rng is not None:
        b_factor = rng.uniform(0.94, 1.06)
        c_factor = rng.uniform(0.94, 1.06)

    for key in IMAGE_KEYS:
        with Image.open(dataset_dir / paths[key]) as raw:
            im = raw.convert("RGB")
        if key in ("front", "back"):
            im = _resize_to_multiple_of_28(im, full_max_side)
        else:
            if im.size != (corner_size, corner_size):
                im = im.resize((corner_size, corner_size), Image.Resampling.LANCZOS)
        if augment:
            im = ImageEnhance.Brightness(im).enhance(b_factor)
            im = ImageEnhance.Contrast(im).enhance(c_factor)
        imgs.append(im)
    return imgs


def build_user_messages() -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    for label in IMAGE_LABELS:
        content.append({"type": "text", "text": f"[{label}]"})
        content.append({"type": "image"})
    content.append({"type": "text", "text": GRADING_PROMPT})
    return [{"role": "user", "content": content}]


def target_json_str(grade: int) -> str:
    return json.dumps({"psa_grade": grade, "grade_label": PSA_TIER_LABELS[grade]})


class PsaSportsDataset(Dataset):
    def __init__(
        self,
        dataset_dir: Path,
        split_jsonl: Path,
        *,
        full_max_side: int = 504,
        corner_size: int = 224,
        augment: bool = False,
        seed: int = 42,
    ) -> None:
        self.dataset_dir = dataset_dir
        self.records = [json.loads(line) for line in split_jsonl.open() if line.strip()]
        self.full_max_side = full_max_side
        self.corner_size = corner_size
        self.augment = augment
        self.rng = random.Random(seed)

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, idx: int) -> dict[str, Any]:
        rec = self.records[idx]
        imgs = load_six_images(
            self.dataset_dir,
            rec,
            full_max_side=self.full_max_side,
            corner_size=self.corner_size,
            augment=self.augment,
            rng=self.rng,
        )
        return {"record": rec, "images": imgs, "grade": int(rec["grade"])}


class QwenVLCollator:
    """Encode 6-image user prompt + JSON grade target, masking non-assistant tokens with -100."""

    def __init__(self, processor: Any) -> None:
        self.processor = processor
        self.user_msgs = build_user_messages()

    def __call__(self, batch: list[dict[str, Any]]) -> dict[str, torch.Tensor]:
        assert len(batch) == 1, "Use batch_size=1 with gradient accumulation for Qwen2.5-VL multi-image"
        item = batch[0]
        grade = item["grade"]
        images = item["images"]

        prompt_text = self.processor.apply_chat_template(
            self.user_msgs, tokenize=False, add_generation_prompt=True
        )
        full_msgs = self.user_msgs + [{"role": "assistant", "content": target_json_str(grade)}]
        full_text = self.processor.apply_chat_template(
            full_msgs, tokenize=False, add_generation_prompt=False
        )

        prompt_inputs = self.processor(text=[prompt_text], images=images, return_tensors="pt")
        full_inputs = self.processor(text=[full_text], images=images, return_tensors="pt")

        prompt_len = prompt_inputs["input_ids"].shape[1]
        assert torch.equal(prompt_inputs["input_ids"][0], full_inputs["input_ids"][0, :prompt_len]), (
            "Prompt token prefix mismatch between prompt_text and full_text"
        )
        labels = full_inputs["input_ids"].clone()
        labels[:, :prompt_len] = -100
        full_inputs["labels"] = labels
        return full_inputs


def parse_predicted_grade(text: str) -> int | None:
    m = GRADE_JSON_RE.search(text or "")
    if m:
        g = int(m.group(1))
        if 1 <= g <= 10:
            return g
    nums = re.findall(r"\b(10|[1-9])\b", text or "")
    return int(nums[0]) if nums else None


@torch.no_grad()
def evaluate_split(
    model: Any,
    processor: Any,
    dataset: PsaSportsDataset,
    device: torch.device,
    *,
    max_samples: int = 0,
    tag: str = "eval",
) -> dict[str, Any]:
    model.eval()
    user_msgs = build_user_messages()
    prompt_text = processor.apply_chat_template(user_msgs, tokenize=False, add_generation_prompt=True)

    indices = list(range(len(dataset)))
    if max_samples and max_samples < len(indices):
        rng = random.Random(123)
        rng.shuffle(indices)
        indices = indices[:max_samples]

    preds: list[int] = []
    trues: list[int] = []
    parse_fail = 0
    by_sport_err: dict[str, list[int]] = defaultdict(list)
    by_grade_err: dict[int, list[int]] = defaultdict(list)

    t0 = time.time()
    for step, idx in enumerate(indices, 1):
        item = dataset[idx]
        rec = item["record"]
        true_g = item["grade"]
        inputs = processor(text=[prompt_text], images=item["images"], return_tensors="pt").to(device)
        gen = model.generate(
            **inputs,
            max_new_tokens=36,
            do_sample=False,
            temperature=None,
            top_p=None,
            top_k=None,
            pad_token_id=processor.tokenizer.eos_token_id,
        )
        out_ids = gen[0, inputs["input_ids"].shape[1] :]
        text = processor.decode(out_ids, skip_special_tokens=True).strip()
        pred_g = parse_predicted_grade(text)
        if pred_g is None:
            parse_fail += 1
            # No readable answer is the worst answer. Left out, a model that says nothing would have no error.
            pred_g = 1 if true_g > 5 else 10
        preds.append(pred_g)
        trues.append(true_g)
        abs_e = abs(pred_g - true_g)
        by_sport_err[rec["sport"]].append(abs_e)
        by_grade_err[true_g].append(abs_e)
        if step % 50 == 0 or step == len(indices):
            mae = sum(abs(p - t) for p, t in zip(preds, trues, strict=True)) / max(1, len(preds))
            print(f"  [{tag} {step}/{len(indices)}] mae={mae:.3f} parse_fail={parse_fail}", flush=True)

    n = max(1, len(preds))
    exact = sum(p == t for p, t in zip(preds, trues, strict=True)) / n
    within1 = sum(abs(p - t) <= 1 for p, t in zip(preds, trues, strict=True)) / n
    mae = sum(abs(p - t) for p, t in zip(preds, trues, strict=True)) / n
    rmse = math.sqrt(sum((p - t) ** 2 for p, t in zip(preds, trues, strict=True)) / n)

    metrics = {
        "tag": tag,
        "n": len(preds),
        "evaluated": len(preds) - parse_fail,
        "parse_fail": parse_fail,
        "exact_acc": round(exact, 4),
        "within1_acc": round(within1, 4),
        "mae": round(mae, 4),
        "rmse": round(rmse, 4),
        "elapsed_s": round(time.time() - t0, 1),
        "per_sport_mae": {
            s: {"n": len(es), "mae": round(sum(es) / len(es), 3)}
            for s, es in sorted(by_sport_err.items(), key=lambda kv: -len(kv[1]))
        },
        "per_grade_mae": {
            str(g): {"n": len(es), "mae": round(sum(es) / len(es), 3)}
            for g, es in sorted(by_grade_err.items())
        },
    }
    print(f"=== {tag.upper()} METRICS ===\n{json.dumps(metrics, indent=2)}", flush=True)
    return metrics


def make_balanced_sampler(records: list[dict[str, Any]], power: float = 0.5) -> WeightedRandomSampler:
    """Inverse-frequency^power sampling so rarer PSA 1-6 grades aren't drowned out by PSA 8-10."""
    counts = Counter(int(r["grade"]) for r in records)
    weights = [1.0 / (counts[int(r["grade"])] ** power) for r in records]
    return WeightedRandomSampler(weights=weights, num_samples=len(records), replacement=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Train Qwen2.5-VL-7B LoRA All-Sports PSA Grader on DGX Spark")
    parser.add_argument("--dataset_dir", type=Path, required=True)
    parser.add_argument("--output_dir", type=Path, required=True)
    parser.add_argument("--base_model", default="Qwen/Qwen2.5-VL-7B-Instruct")
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--grad_accum", type=int, default=16)
    parser.add_argument("--lr", type=float, default=1.5e-4)
    parser.add_argument("--lora_r", type=int, default=32)
    parser.add_argument("--lora_alpha", type=int, default=64)
    parser.add_argument("--full_max_side", type=int, default=504)
    parser.add_argument("--corner_size", type=int, default=224)
    parser.add_argument("--eval_baseline", action="store_true", help="Evaluate zero-shot base model on val first")
    parser.add_argument("--val_max_samples", type=int, default=200)
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(42)
    random.seed(42)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    print(f"Loading processor & base model {args.base_model} on {device}...", flush=True)
    processor = AutoProcessor.from_pretrained(args.base_model)
    model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        args.base_model,
        torch_dtype=torch.bfloat16,
        device_map={"": 0} if torch.cuda.is_available() else None,
    )
    model.config.use_cache = False

    train_ds = PsaSportsDataset(
        args.dataset_dir,
        args.dataset_dir / "train.jsonl",
        full_max_side=args.full_max_side,
        corner_size=args.corner_size,
        augment=True,
    )
    val_ds = PsaSportsDataset(
        args.dataset_dir,
        args.dataset_dir / "val.jsonl",
        full_max_side=args.full_max_side,
        corner_size=args.corner_size,
        augment=False,
    )
    test_ds = PsaSportsDataset(
        args.dataset_dir,
        args.dataset_dir / "test.jsonl",
        full_max_side=args.full_max_side,
        corner_size=args.corner_size,
        augment=False,
    )
    print(f"Splits loaded: train={len(train_ds)}, val={len(val_ds)}, test={len(test_ds)}", flush=True)

    summary: dict[str, Any] = {"args": {k: str(v) for k, v in vars(args).items()}}

    if args.eval_baseline:
        model.config.use_cache = True
        summary["baseline_val"] = evaluate_split(
            model, processor, val_ds, device, max_samples=args.val_max_samples, tag="baseline_val"
        )
        model.config.use_cache = False

    # Language-model attention + MLP LoRA modules (100% compatible with vLLM --enable-lora!)
    lora_cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.enable_input_require_grads()
    model = get_peft_model(model, lora_cfg)
    model.print_trainable_parameters()

    sampler = make_balanced_sampler(train_ds.records, power=0.5)
    collator = QwenVLCollator(processor)
    train_loader = DataLoader(
        train_ds,
        batch_size=1,
        sampler=sampler,
        collate_fn=collator,
        num_workers=2,
        pin_memory=True,
    )

    total_steps = math.ceil(len(train_loader) / args.grad_accum) * args.epochs
    warmup_steps = max(10, int(total_steps * 0.06))
    optimizer = torch.optim.AdamW(
        (p for p in model.parameters() if p.requires_grad),
        lr=args.lr,
        weight_decay=0.01,
    )
    scheduler = get_cosine_schedule_with_warmup(optimizer, warmup_steps, total_steps)
    print(f"Training for {args.epochs} epochs ({total_steps} optimizer steps, warmup={warmup_steps})...", flush=True)

    best_mae = float("inf")
    global_step = 0
    t_start = time.time()

    for epoch in range(1, args.epochs + 1):
        model.train()
        model.config.use_cache = False
        running_loss = 0.0
        micro_count = 0
        optimizer.zero_grad(set_to_none=True)

        for step, batch in enumerate(train_loader, 1):
            if epoch == 1 and step == 1:
                unmasked = batch["labels"][0][batch["labels"][0] != -100]
                print(
                    f"Step-1 sanity: seq_len={batch['input_ids'].shape[1]}, "
                    f"target_tokens={len(unmasked)} -> {processor.decode(unmasked)!r}",
                    flush=True,
                )
            batch = {k: v.to(device, non_blocking=True) for k, v in batch.items()}
            outputs = model(**batch)
            loss = outputs.loss / args.grad_accum
            loss.backward()
            running_loss += float(outputs.loss.detach().cpu())
            micro_count += 1

            if step % args.grad_accum == 0 or step == len(train_loader):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
                global_step += 1

                if global_step % 10 == 0 or global_step == total_steps:
                    avg_loss = running_loss / max(1, micro_count)
                    lr_now = scheduler.get_last_lr()[0]
                    elapsed_min = (time.time() - t_start) / 60.0
                    print(
                        f"Epoch {epoch}/{args.epochs} | step {global_step:4d}/{total_steps} | "
                        f"loss={avg_loss:.4f} | lr={lr_now:.2e} | elapsed={elapsed_min:.1f}m",
                        flush=True,
                    )
                    running_loss = 0.0
                    micro_count = 0

        # End-of-epoch validation
        model.config.use_cache = True
        val_metrics = evaluate_split(
            model, processor, val_ds, device, max_samples=args.val_max_samples, tag=f"epoch{epoch}_val"
        )
        summary[f"epoch{epoch}_val"] = val_metrics

        ckpt_dir = args.output_dir / f"checkpoint-epoch{epoch}"
        model.save_pretrained(ckpt_dir)
        processor.save_pretrained(ckpt_dir)

        if val_metrics["mae"] < best_mae:
            best_mae = val_metrics["mae"]
            best_dir = args.output_dir / "best_lora"
            model.save_pretrained(best_dir)
            processor.save_pretrained(best_dir)
            print(f"  -> New best LoRA saved to {best_dir} (val MAE={best_mae:.4f})", flush=True)

    # Final full held-out test evaluation using best checkpoint
    print("\nEvaluating best LoRA on full held-out test split...", flush=True)
    del model, optimizer, scheduler
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    best_model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        args.base_model,
        torch_dtype=torch.bfloat16,
        device_map={"": 0} if torch.cuda.is_available() else None,
    )
    from peft import PeftModel

    best_model = PeftModel.from_pretrained(best_model, args.output_dir / "best_lora")
    best_model.config.use_cache = True
    summary["final_test"] = evaluate_split(best_model, processor, test_ds, device, max_samples=0, tag="final_test")

    with (args.output_dir / "training_summary.json").open("w") as f:
        json.dump(summary, f, indent=2)
    print(f"\nALL DONE! Summary written to {args.output_dir / 'training_summary.json'}", flush=True)


if __name__ == "__main__":
    main()
