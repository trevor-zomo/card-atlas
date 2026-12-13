"""Serve only a verified frozen v7 selection. No training, recalibration, or test access."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import cv2
import eval_vision_and_vlm as evaluation
import extract_card_cv_features as features
import numpy as np
import torch
import train_ensemble_fusion as fusion
from PIL import Image, ImageOps
from train_convnext_ordinal_grader import encode_six_views, normalize_portrait

from .training import digest

KEYS = ("tl", "tr", "bl", "br")
MEMBERS = {"convnext": "convnext", "dino_control": "multiview", "dino_pairs": "multiview"}


def verified(root: Path, checksum: Path, filename: str):
    checks = dict(line.split(maxsplit=1)[::-1] for line in checksum.read_text().splitlines())
    path = root / filename
    if filename not in checks or digest(path) != checks[filename]:
        raise ValueError(f"Frozen checksum mismatch for {filename}")
    return path


def live_corners(front):
    """Match v6_render's 22 percent, 320-pixel Lanczos corners and JPEG quality."""
    pixels = np.asarray(front.convert("RGB"))
    h, w = pixels.shape[:2]
    size = max(1, round(min(w, h) * 0.22))
    corners = {}
    for name in KEYS:
        x, y = (0 if name[1] == "l" else w - size), (0 if name[0] == "t" else h - size)
        patch = cv2.resize(pixels[y:y + size, x:x + size], (320, 320), interpolation=cv2.INTER_LANCZOS4)
        ok, jpg = cv2.imencode(".jpg", patch[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 93])
        if not ok:
            raise ValueError("Could not encode the corner")
        corners[name] = Image.fromarray(cv2.imdecode(jpg, cv2.IMREAD_COLOR)[:, :, ::-1])
    return corners


def orient(front, back, corners):
    front, rotated = normalize_portrait(front)
    back, back_rotated = normalize_portrait(back)
    if rotated:
        corners = {k: corners[old].rotate(90, expand=True)
                   for k, old in zip(KEYS, ("tr", "br", "tl", "bl"), strict=True)}
    return front, back, corners, rotated, back_rotated


class FrozenGrader:
    def __init__(self, run: Path, validation: Path, device="auto", name=None):
        final = run / "final"
        fit = final / "fit"
        checks = final / "decision.sha256"
        decision = json.loads(verified(fit, checks, "decision.json").read_text())
        self.choice = decision["selected"]
        self.config = json.loads(verified(fit, checks, "selected_model.json").read_text())
        if self.config != decision["models"][self.choice]:
            raise ValueError("Selected model differs from frozen decision")
        if decision["serving"] != {"tta": False, "member_temperature": 1.0, "views": "v7",
                                    "feature_method": features.V7_FEATURE_METHOD}:
            raise ValueError("Unsupported serving configuration")
        names = self.config["model_names"]
        if not names or len(names) != len(set(names)) or not set(names) <= MEMBERS.keys():
            raise ValueError("Invalid frozen member list")
        self.model_name = name or f"v7-{run.name}-{self.choice}"
        self.mae = decision["validation"][self.choice]["mae_cont"]
        self.device = torch.device(("cuda" if torch.cuda.is_available() else "cpu") if device == "auto" else device)
        self.lock = threading.Lock()
        self.members = {}
        for member in names:
            file = f"{member}/best_{MEMBERS[member]}_ordinal.pt"
            path = verified(run, final / "models.sha256", file)
            ckpt = torch.load(path, map_location="cpu", weights_only=True)
            arch = evaluation.detect_arch(ckpt)
            if (member == "convnext") != (arch == evaluation.ARCH_CONVNEXT) or ckpt["temperature"] != 1.0:
                raise ValueError(f"Unexpected architecture or temperature for {member}")
            model, _ = evaluation.build_model(ckpt, arch)
            sizes = ckpt.get("sizes", {})
            hw = ckpt.get("full_hw") or sizes["full"]
            corner = ckpt.get("corner_size") or sizes["corner"][0]
            self.members[member] = (model.to(self.device).eval(), (hw, corner, ckpt["mean"], ckpt["std"]))
            del ckpt
        self.verify_reference(validation, decision["validation_reference"])

    def verify_reference(self, dataset, reference):
        if not reference:
            raise ValueError("Missing validation reference")
        with (dataset / "val.jsonl").open() as stream:
            records = {r["id"]: r for r in map(json.loads, stream) if r["id"] in reference}
        if reference.keys() != records.keys():
            raise ValueError("Missing validation views")
        for key, expected in reference.items():
            row = records[key]
            if row["split"] != "val":
                raise ValueError("Only validation views are allowed during startup")
            views = {}
            for k in ("front", "back", *KEYS):
                with Image.open(dataset / row["paths"][k]) as im:
                    views[k] = im.convert("RGB")
            actual, *_ = self.predict(views.pop("front"), views.pop("back"), views)
            if not np.allclose(actual, expected, rtol=0, atol=0.0005):
                raise ValueError(f"Validation probability mismatch for {key}")

    @torch.inference_mode()
    def predict(self, front, back, corners):
        cv = None
        if self.config["use_cv_fusion"]:
            cv = [features.v7_features(front, back, corners)]
        if back is None:
            back = Image.new("RGB", (384, 512), (128, 128, 128))
        front, back, corners, rotated, back_rotated = orient(front, back, corners)
        by_name = {}
        with self.lock:
            for member, (model, args) in self.members.items():
                tensors = encode_six_views(front, back, corners, *args)
                f, b, c = (t.unsqueeze(0).to(self.device) for t in tensors)
                with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=self.device.type == "cuda"):
                    out = model(f, b, c) if member == "convnext" else model(torch.stack((f, b), dim=1), c)
                    logits, _ = evaluation.split_output(out)
                values = evaluation.logits_to_probs(logits[0].float().cpu().tolist(), 1.0)
                by_name[member] = np.asarray([values], dtype=np.float32)
        _, probs = fusion.predict_fusion(self.config, by_name, cv)
        return probs[0], rotated, back_rotated

    def grade(self, front_b64, back_b64=None, corners_b64=None):
        from serve_convnext_grader import _decode_b64_image, _format_grade_response

        start = time.perf_counter()
        front = ImageOps.exif_transpose(_decode_b64_image(front_b64)).convert("RGB")
        back = ImageOps.exif_transpose(_decode_b64_image(back_b64)).convert("RGB") if back_b64 else None
        if corners_b64 is None:
            corners = live_corners(front)
        else:
            if not isinstance(corners_b64, dict) or set(corners_b64) != set(KEYS):
                raise ValueError("Expected four v7 corners")
            corners = {k: _decode_b64_image(corners_b64[k]).convert("RGB") for k in KEYS}
            if any(im.size != (320, 320) for im in corners.values()):
                raise ValueError("Expected native 320-pixel v7 corner views")
        probs, rotated, back_rotated = self.predict(front, back, corners)
        return _format_grade_response(
            probs.tolist(), float(probs @ fusion.GRADES), model_name=self.model_name,
            backbone_name="+".join(self.members), temperature=self.config["vision"]["temperature"],
            front_rotated=rotated, back_rotated=back_rotated, has_back=back is not None,
            latency_ms=(time.perf_counter() - start) * 1000,
        )

    def health_payload(self):
        return {"ok": True, "model": self.model_name, "device": str(self.device), "members": list(self.members),
                "tta": False, "best_val_mae": self.mae, "temperature": self.config["vision"]["temperature"],
                "validation_parity": True}
