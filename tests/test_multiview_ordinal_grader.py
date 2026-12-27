"""Tests for scripts/train_multiview_ordinal_grader.py.

The script imports without torch, so the augmentation, view-slot, sampler, pair, metric and CLI tests always
run (including on a Mac whose .venv has no torch). Tests marked ``requires_torch`` cover the model, losses and
an end-to-end CPU training run (single process and 2-process gloo DDP) with the download-free ``mock_tiny``
backbone; they run wherever torch is installed, e.g. the Spark training container.
"""

from __future__ import annotations

import importlib.util
import json
import math
import random
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "train_multiview_ordinal_grader.py"
WATCHER = REPO_ROOT / "scripts" / "tb_v2_watcher.py"

HAS_TORCH = importlib.util.find_spec("torch") is not None
HAS_TRANSFORMERS = importlib.util.find_spec("transformers") is not None
requires_torch = pytest.mark.skipif(not HAS_TORCH, reason="torch not installed (run in the Spark container)")
requires_hf = pytest.mark.skipif(
    not (HAS_TORCH and HAS_TRANSFORMERS), reason="torch + transformers needed (run in the Spark container)"
)


def _load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, str(SCRIPT.parent))   # (it imports from v7 beside it, as when it is run)
mv = _load(SCRIPT, "train_multiview_ordinal_grader")


# --------------------------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------------------------


def _card_array(h: int, w: int, seed: int = 0) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 256, size=(h, w, 3), dtype=np.uint8)


def _crop_views(card: np.ndarray, corner: int, edge: int, *, edges: bool = True) -> dict[str, Image.Image]:
    """Crop the canonical views out of a whole-card array, the way the dataset builders do."""
    c, e = corner, edge
    crops = {
        "front": card,
        "back": card[::-1].copy(),
        "c_tl": card[:c, :c],
        "c_tr": card[:c, -c:],
        "c_bl": card[-c:, :c],
        "c_br": card[-c:, -c:],
    }
    if edges:
        crops.update({"e_top": card[:e, :], "e_bot": card[-e:, :], "e_left": card[:, :e], "e_right": card[:, -e:]})
    return {k: Image.fromarray(np.ascontiguousarray(v)) for k, v in crops.items()}


def _arr(im: Image.Image) -> np.ndarray:
    return np.asarray(im.convert("RGB"))


def _assert_views_equal(a: dict[str, Image.Image], b: dict[str, Image.Image], names: tuple[str, ...]) -> None:
    for name in names:
        np.testing.assert_array_equal(_arr(a[name]), _arr(b[name]), err_msg=name)


def _args(**overrides: Any) -> Any:
    argv = ["--dataset_dir", "d", "--output_dir", "o"]
    for k, v in overrides.items():
        argv += [f"--{k}", str(v)]
    return mv.build_arg_parser().parse_args(argv)


# --------------------------------------------------------------------------------------------------------------
# Import, CLI, sizes, manifests
# --------------------------------------------------------------------------------------------------------------


def test_module_imports_and_reports_torch_state() -> None:
    assert (mv.torch is None) == (not HAS_TORCH)
    if not HAS_TORCH:
        with pytest.raises(ImportError, match="needs torch"):
            mv.require_torch()


def test_cli_defaults_match_spec() -> None:
    a = _args()
    assert a.backbone == "facebook/dinov2-large"
    assert a.img_size == 384
    assert a.gradient_checkpointing is False
    assert a.l1_weight == pytest.approx(0.25)
    assert a.pair_ratio == pytest.approx(0.25)
    assert a.pair_weight == pytest.approx(0.30)
    assert a.pair_index is None and a.resume is None and a.start_epoch is None
    assert a.phone_aug is False and a.tta is False
    assert a.embed_dim == 512
    assert a.views == "auto"


def test_cli_flags_parse() -> None:
    argv = [
        "--dataset_dir",
        "/d",
        "--output_dir",
        "/o",
        "--backbone",
        "google/siglip-so400m-patch14-384",
        "--img_size",
        "518",
        "--gradient_checkpointing",
        "--phone_aug",
        "--tta",
        "--pair_index",
        "/d/pairs.jsonl",
        "--resume",
        "/o/last_multiview_ordinal.pt",
        "--start_epoch",
        "3",
        "--views",
        "all",
    ]
    a = mv.build_arg_parser().parse_args(argv)
    assert a.gradient_checkpointing and a.phone_aug and a.tta
    assert a.pair_index == Path("/d/pairs.jsonl")
    assert a.resume == Path("/o/last_multiview_ordinal.pt") and a.start_epoch == 3
    assert a.views == "all" and a.img_size == 518
    assert json.loads(json.dumps(mv.json_safe_args(a)))["pair_index"] == "/d/pairs.jsonl"


def test_resolve_sizes() -> None:
    s = mv.resolve_sizes(_args())
    assert s == {"full": (512, 384), "corner": (384, 384), "edge": (128, 576)}  # matches the ConvNeXt 512x384
    s518 = mv.resolve_sizes(_args(img_size=518))
    assert s518["full"] == (691, 518) and s518["corner"] == (518, 518)
    custom = mv.resolve_sizes(_args(full_h=400, full_w=300, corner_size=224, edge_h=64, edge_w=256))
    assert custom == {"full": (400, 300), "corner": (224, 224), "edge": (64, 256)}


def test_resolve_view_paths_accepts_legacy_paths_and_views() -> None:
    legacy = {"id": "a", "paths": {"front": "f.jpg", "back": "b.jpg", "tl": "1", "tr": "2", "bl": "3", "br": "4"}}
    assert mv.resolve_view_paths(legacy) == {
        "front": "f.jpg",
        "back": "b.jpg",
        "c_tl": "1",
        "c_tr": "2",
        "c_bl": "3",
        "c_br": "4",
    }
    assert mv.has_base_views(legacy) and not mv.has_any_edge_view(legacy)
    new = {
        "id": "b",
        "views": {
            "front": "f",
            "back": "b",
            "c_tl": "1",
            "c_tr": "2",
            "c_bl": "3",
            "c_br": "4",
            "e_top": "t",
            "bottom": "bo",
            "e_left": "",
        },
    }
    paths = mv.resolve_view_paths(new)
    assert paths["e_top"] == "t" and paths["e_bot"] == "bo" and "e_left" not in paths
    assert mv.has_any_edge_view(new)
    assert not mv.has_base_views({"id": "c", "paths": {"front": "f"}})
    assert mv.decide_use_edges("auto", [legacy]) is False
    assert mv.decide_use_edges("auto", [legacy, new]) is True
    assert mv.decide_use_edges("base", [new]) is False
    assert mv.decide_use_edges("all", [legacy]) is True
    with pytest.raises(ValueError):
        mv.decide_use_edges("bogus", [legacy])


def test_view_types_and_slots() -> None:
    assert mv.ALL_VIEWS == ("front", "back", "c_tl", "c_tr", "c_bl", "c_br", "e_top", "e_bot", "e_left", "e_right")
    assert [mv.view_type_of(v) for v in mv.ALL_VIEWS] == ["front", "back"] + ["corner"] * 4 + ["edge"] * 4
    with pytest.raises(KeyError):
        mv.view_type_of("sideways")


# --------------------------------------------------------------------------------------------------------------
# Corner / edge swap symmetry
# --------------------------------------------------------------------------------------------------------------


def test_slot_maps_are_consistent_groups() -> None:
    ident: dict[str, str] = {}
    assert mv.compose_view_maps(mv.HFLIP_MAP, mv.HFLIP_MAP) == ident
    assert mv.compose_view_maps(mv.ROT180_MAP, mv.ROT180_MAP) == ident
    assert mv.compose_view_maps(mv.HFLIP_MAP, mv.VFLIP_MAP) == mv.ROT180_MAP
    assert mv.compose_view_maps(mv.ROT90_CCW_MAP, mv.ROT90_CCW_MAP) == mv.ROT180_MAP
    assert mv.compose_view_maps(*[mv.ROT90_CCW_MAP] * 4) == ident
    assert mv.HFLIP_MAP["c_tl"] == "c_tr" and mv.HFLIP_MAP["c_bl"] == "c_br"
    assert mv.HFLIP_MAP["e_left"] == "e_right" and "e_top" not in mv.HFLIP_MAP


def test_hflip_views_matches_cropping_a_mirrored_card() -> None:
    card = _card_array(40, 28, seed=1)
    views = _crop_views(card, corner=9, edge=4)
    expected = _crop_views(card[:, ::-1], corner=9, edge=4)
    expected["back"] = Image.fromarray(np.ascontiguousarray(card[::-1, ::-1]))  # back is mirrored too
    _assert_views_equal(mv.hflip_views(views), expected, mv.ALL_VIEWS)


def test_rot180_views_matches_cropping_a_rotated_card() -> None:
    card = _card_array(40, 28, seed=2)
    views = _crop_views(card, corner=9, edge=4)
    rotated = card[::-1, ::-1]
    expected = _crop_views(rotated, corner=9, edge=4)
    expected["back"] = Image.fromarray(np.ascontiguousarray(card[::-1][::-1, ::-1]))
    _assert_views_equal(mv.rot180_views(views), expected, mv.ALL_VIEWS)


def test_landscape_card_is_normalized_with_corner_and_edge_remap() -> None:
    card = _card_array(28, 40, seed=3)  # landscape
    views = _crop_views(card, corner=9, edge=4)
    out = mv.normalize_card_orientation(views)
    upright = np.rot90(card)  # PIL rotate(90) == numpy rot90 (counter-clockwise)
    expected = _crop_views(upright, corner=9, edge=4)
    names = tuple(n for n in mv.ALL_VIEWS if n != "back")
    _assert_views_equal(out, expected, names)
    assert out["back"].height > out["back"].width
    portrait = _crop_views(_card_array(40, 28, seed=4), corner=9, edge=4)
    _assert_views_equal(mv.normalize_card_orientation(portrait), portrait, mv.ALL_VIEWS)


def test_hflip_keeps_missing_edges_missing_in_the_right_slot() -> None:
    views = _crop_views(_card_array(40, 28), corner=9, edge=4)
    del views["e_right"]
    flipped = mv.hflip_views(views)
    assert "e_left" not in flipped and "e_right" in flipped


def test_augment_hflip_swaps_corner_slots() -> None:
    colors = {"c_tl": (255, 0, 0), "c_tr": (0, 255, 0), "c_bl": (0, 0, 255), "c_br": (255, 255, 0)}
    views = {k: Image.new("RGB", (8, 8), c) for k, c in colors.items()}
    views["front"] = Image.new("RGB", (20, 28), (10, 10, 10))
    views["back"] = Image.new("RGB", (20, 28), (20, 20, 20))
    out = mv.augment_card_views(views, random.Random(0), hflip_p=1.0, rot180_p=0.0, scanner_jitter=False)
    assert out["c_tl"].getpixel((0, 0)) == colors["c_tr"]
    assert out["c_tr"].getpixel((0, 0)) == colors["c_tl"]
    assert out["c_bl"].getpixel((0, 0)) == colors["c_br"]
    assert out["c_br"].getpixel((0, 0)) == colors["c_bl"]
    out2 = mv.augment_card_views(views, random.Random(0), hflip_p=0.0, rot180_p=1.0, scanner_jitter=False)
    assert out2["c_tl"].getpixel((0, 0)) == colors["c_br"]
    assert out2["c_tr"].getpixel((0, 0)) == colors["c_bl"]


def test_tta_hflip_on_arrays_equals_flipping_the_card_first() -> None:
    card = _card_array(48, 48, seed=5)  # square so every edge strip has the same native size (no resampling)
    views = _crop_views(card, corner=12, edge=6)
    del views["e_bot"]  # one missing edge: its mask must move with it
    sizes = {"full": (48, 48), "corner": (12, 12), "edge": (6, 48)}
    a = mv.views_to_arrays(views, sizes, mv.IMAGENET_MEAN, mv.IMAGENET_STD, use_edges=True)
    b = mv.views_to_arrays(mv.hflip_views(views), sizes, mv.IMAGENET_MEAN, mv.IMAGENET_STD, use_edges=True)
    full, corners, edges, mask = mv.tta_hflip_views(
        a["full"][None], a["corners"][None], a["edges"][None], a["edge_mask"][None]
    )
    np.testing.assert_allclose(full[0], b["full"], atol=1e-6)
    np.testing.assert_allclose(corners[0], b["corners"], atol=1e-6)
    np.testing.assert_allclose(edges[0], b["edges"], atol=1e-6)
    np.testing.assert_array_equal(mask[0], b["edge_mask"])
    assert a["edge_mask"].tolist() == [True, False, True, True]


def test_tta_hflip_with_resampling_is_still_equivalent() -> None:
    card = _card_array(60, 44, seed=6)
    views = _crop_views(card, corner=15, edge=5)
    sizes = {"full": (32, 24), "corner": (16, 16), "edge": (8, 40)}
    a = mv.views_to_arrays(views, sizes, mv.IMAGENET_MEAN, mv.IMAGENET_STD, use_edges=True)
    b = mv.views_to_arrays(mv.hflip_views(views), sizes, mv.IMAGENET_MEAN, mv.IMAGENET_STD, use_edges=True)
    full, corners, edges, _ = mv.tta_hflip_views(a["full"][None], a["corners"][None], a["edges"][None])
    # LANCZOS is symmetric, so resize and mirror commute up to uint8 rounding (1/255 / std ~ 0.02).
    assert np.abs(full[0] - b["full"]).max() < 0.05
    assert np.abs(corners[0] - b["corners"]).max() < 0.05
    assert np.abs(edges[0] - b["edges"]).max() < 0.05


def test_views_to_arrays_shapes_and_missing_edge_mask() -> None:
    views = _crop_views(_card_array(60, 44), corner=15, edge=5, edges=False)
    sizes = {"full": (32, 24), "corner": (16, 16), "edge": (8, 40)}
    out = mv.views_to_arrays(views, sizes, mv.IMAGENET_MEAN, mv.IMAGENET_STD, use_edges=True)
    assert out["full"].shape == (2, 3, 32, 24) and out["corners"].shape == (4, 3, 16, 16)
    assert out["edges"].shape == (4, 3, 8, 40) and not out["edge_mask"].any()
    assert not np.any(out["edges"])
    base = mv.views_to_arrays(views, sizes, mv.IMAGENET_MEAN, mv.IMAGENET_STD, use_edges=False)
    assert "edges" not in base and out["full"].dtype == np.float32


# --------------------------------------------------------------------------------------------------------------
# Phone-capture augmentation
# --------------------------------------------------------------------------------------------------------------


def _red_bbox(im: Image.Image) -> tuple[int, int, int, int, int]:
    a = np.asarray(im).astype(int)
    red = (a[..., 0] > 200) & (a[..., 1] < 60) & (a[..., 2] < 60)
    ys, xs = np.nonzero(red)
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()), int(red.sum())


@pytest.mark.parametrize("seed", range(12))
def test_jitter_geometry_never_crops_the_card(seed: int) -> None:
    w, h = 60, 84
    im = Image.new("RGB", (w, h), (255, 0, 0))
    out = mv.jitter_geometry(im, random.Random(seed), max_rot_deg=2.0, max_persp=0.012, fill=(0, 0, 0))
    x0, y0, x1, y1, area = _red_bbox(out)
    assert x0 >= 1 and y0 >= 1 and x1 <= out.width - 2 and y1 <= out.height - 2  # card fully inside canvas
    assert area >= 0.93 * w * h  # nothing of the card lost (bicubic softens only the outline)
    assert out.width <= w + 0.06 * h + 4 and out.height <= h + 0.06 * w + 4


def test_jitter_geometry_clamps_rotation_to_two_degrees() -> None:
    w, h = 100, 140
    im = Image.new("RGB", (w, h), (255, 0, 0))
    worst = max(
        mv.jitter_geometry(im, random.Random(s), max_rot_deg=45.0, max_persp=0.0, fill=(0, 0, 0)).width
        for s in range(40)
    )
    limit = w * math.cos(math.radians(2)) + h * math.sin(math.radians(2)) + 3
    assert worst <= limit


def test_perspective_coeffs_identity() -> None:
    pts = [(0.0, 0.0), (10.0, 0.0), (10.0, 20.0), (0.0, 20.0)]
    np.testing.assert_allclose(mv.perspective_coeffs(pts, pts), [1, 0, 0, 0, 1, 0, 0, 0], atol=1e-9)


def test_border_fill_color_uses_outer_ring() -> None:
    a = np.zeros((20, 20, 3), dtype=np.uint8)
    a[:, :] = (200, 100, 50)
    a[5:15, 5:15] = (0, 0, 0)
    assert mv.border_fill_color(Image.fromarray(a)) == (200, 100, 50)


def test_phone_capture_is_photometric_and_size_preserving_without_geometry() -> None:
    im = Image.fromarray(_card_array(64, 48, seed=7))
    params = mv.sample_phone_params(random.Random(3))
    params["geom_p"] = 0.0
    params["jpeg_p"] = params["blur_p"] = params["glare_p"] = params["vignette_p"] = 1.0
    out = mv.apply_phone_capture(im, params, random.Random(4))
    assert out.size == im.size and out.mode == "RGB"
    assert np.abs(_arr(out).astype(int) - _arr(im).astype(int)).mean() > 1.0
    again = mv.apply_phone_capture(im, params, random.Random(4))
    np.testing.assert_array_equal(_arr(out), _arr(again))  # deterministic for a given generator


def test_phone_params_ranges() -> None:
    assert mv.PHONE_JPEG_QUALITY == (65, 95)
    assert mv.PHONE_MAX_ROT_DEG <= 2.0
    for s in range(50):
        p = mv.sample_phone_params(random.Random(s))
        assert 0.85 <= p["brightness"] <= 1.15 and 0.85 <= p["contrast"] <= 1.15
        assert abs(p["temp"]) <= 0.06 and 0.85 <= p["gamma"] <= 1.18


def test_augment_with_phone_aug_keeps_every_view() -> None:
    views = _crop_views(_card_array(60, 44, seed=8), corner=15, edge=5)
    out = mv.augment_card_views(views, random.Random(11), phone_aug=True, phone_aug_p=1.0)
    assert set(out) == set(views)
    for k in out:
        assert out[k].width >= views[k].width - 1 and out[k].height >= views[k].height - 1  # never smaller


# --------------------------------------------------------------------------------------------------------------
# Same-card pairs and the pair-aware sampler
# --------------------------------------------------------------------------------------------------------------


def _records(grades: list[int]) -> list[dict[str, Any]]:
    return [{"id": f"r{i}", "grade": g} for i, g in enumerate(grades)]


def test_load_pair_index_orders_filters_and_clusters() -> None:
    recs = _records([9, 7, 10, 8, 8, 3])
    lines = [
        {"low_id": "r1", "high_id": "r0", "grade_low": 7, "grade_high": 9, "issue_key": "k1"},
        {"low_id": "r0", "high_id": "r1", "grade_low": 5, "grade_high": 6},  # duplicate, file grades ignored
        {"low_id": "r3", "high_id": "r4", "issue_key": "k2"},  # same grade -> no pair, but clustered
        {"low_id": "r2", "high_id": "r_val_only", "issue_key": "k1"},  # other split -> dropped
        {"low_id": "r5", "high_id": "r2", "issue_key": "k1"},
    ]
    pairs, cluster = mv.load_pair_index(lines, recs)
    assert pairs == [(1, 0), (5, 2)]
    assert cluster[0] == cluster[1] == cluster[2] == cluster[5]  # k1 issue_key joins both edges
    assert cluster[3] == cluster[4] != cluster[0]
    assert "r_val_only" not in {r["id"] for r in recs}


def test_find_batch_pairs_finds_every_cross_grade_couple() -> None:
    grades_all = [9, 7, 10, 8, 8, 3]
    cluster = {0: 0, 1: 0, 2: 0, 5: 0, 3: 3, 4: 3}
    batch = [5, 3, 0, 4, 0, 1]
    g = [grades_all[i] for i in batch]
    pairs = mv.find_batch_pairs(batch, g, cluster)
    as_idx = {(batch[a], batch[b]) for a, b in pairs}
    assert as_idx == {(5, 0), (1, 0), (5, 1)}
    for lo, hi in pairs:
        assert g[lo] < g[hi]
    assert mv.find_batch_pairs([0, 0], [9, 9], cluster) == []


def test_sampler_is_deterministic_sharded_and_injects_pairs() -> None:
    grades = [10] * 60 + [9] * 30 + [8] * 15 + [3] * 5
    pairs = [(100, 0), (101, 1), (105, 60), (106, 61)]
    kw = {"batch_size": 8, "num_replicas": 2, "pairs": pairs, "pair_ratio": 0.5, "seed": 7}
    s0 = mv.PairAwareBatchSampler(grades, rank=0, **kw)
    s1 = mv.PairAwareBatchSampler(grades, rank=1, **kw)
    assert len(s0) == len(s1) == math.ceil(len(grades) / 2) // 8
    b0, b1 = list(s0), list(s1)
    assert len(b0) == len(s0) and all(len(b) == 8 for b in b0 + b1)
    assert b0 == list(mv.PairAwareBatchSampler(grades, rank=0, **kw))  # same seed+epoch -> same batches
    glob = s0.global_batches()
    assert glob[0::2] == b0 and glob[1::2] == b1
    s0.set_epoch(1)
    assert list(s0) != b0
    n_pairs = 0
    for batch in glob:
        assert all(0 <= i < len(grades) for i in batch)
        for lo, hi in pairs:
            n_pairs += min(batch.count(lo), batch.count(hi))
    assert n_pairs >= 0.6 * len(glob) * 8 * 0.5 / 2  # ~2 complete pairs per batch on average


def test_sampler_fractional_pairs_and_no_pairs() -> None:
    grades = [10] * 40 + [5] * 40
    s = mv.PairAwareBatchSampler(grades, batch_size=4, pairs=[(0, 40)], pair_ratio=0.25, seed=1)
    hits = sum(1 for b in s.global_batches() if 0 in b and 40 in b)
    assert 0 < hits < len(s)  # 0.5 pairs per batch -> roughly half the batches carry one
    plain = mv.PairAwareBatchSampler(grades, batch_size=4, pairs=[], pair_ratio=0.25)
    assert plain.pair_ratio == 0.0 and len(list(plain)) == len(plain) == 20


def test_sampler_balances_grades() -> None:
    grades = [10] * 900 + [1] * 100
    s = mv.PairAwareBatchSampler(grades, batch_size=10, pair_ratio=0.0, power=0.5, seed=3)
    drawn = [grades[i] for b in s for i in b]
    share = drawn.count(1) / len(drawn)
    assert 0.18 < share < 0.32  # power 0.5: 100*sqrt(1/100) vs 900*sqrt(1/900) -> 25%


def test_sampler_validates_arguments() -> None:
    with pytest.raises(ValueError):
        mv.PairAwareBatchSampler([1, 2], batch_size=2, num_replicas=2, rank=2)
    with pytest.raises(ValueError):
        mv.PairAwareBatchSampler([1, 2], batch_size=0)
    with pytest.raises(ValueError):
        mv.PairAwareBatchSampler([1, 2], batch_size=2, pair_ratio=1.5)
    assert len(mv.PairAwareBatchSampler([5], batch_size=8)) == 1


# --------------------------------------------------------------------------------------------------------------
# Ordinal maths, metrics, exports, telemetry
# --------------------------------------------------------------------------------------------------------------


def _logits_for(grades: np.ndarray, scale: float = 8.0) -> np.ndarray:
    k = np.arange(1, 10)[None, :]
    return scale * (grades[:, None] - k - 0.5)


def test_cumulative_logits_to_probs() -> None:
    grades = np.array([1, 4, 7, 10])
    probs, expected = mv.cumulative_logits_to_probs(_logits_for(grades))
    np.testing.assert_allclose(probs.sum(axis=1), 1.0, atol=1e-9)
    np.testing.assert_allclose(expected, grades, atol=0.05)
    assert probs.argmax(axis=1).tolist() == (grades - 1).tolist()
    bumpy = np.array([[3.0, -2.0, 1.0, -5, -5, -5, -5, -5, -5]])  # non-monotone survival gets clipped by cummin
    p, _ = mv.cumulative_logits_to_probs(bumpy)
    assert (p >= 0).all() and p.sum() == pytest.approx(1.0)


def test_ordinal_targets_semantics() -> None:
    t = mv.ordinal_targets(np.array([1, 5, 10]))
    assert t.shape == (3, 9)
    assert t[0].sum() == 0 and t[2].sum() == 9
    assert t[1].tolist() == [1, 1, 1, 1, 0, 0, 0, 0, 0]  # P(grade > k) for k = 1..9


def test_fit_temperature_recovers_overconfidence() -> None:
    rng = np.random.default_rng(0)
    grades = rng.integers(1, 11, size=400)
    noisy = np.clip(grades + rng.normal(0, 1.0, size=400), 1, 10)
    calibrated = 1.7 * (noisy[:, None] - np.arange(1, 10)[None, :] - 0.5)
    t_right = mv.fit_temperature(calibrated, grades)
    t_over = mv.fit_temperature(calibrated * 2.0, grades)
    assert t_over == pytest.approx(2.0 * t_right, rel=0.15)
    assert mv.fit_temperature(np.zeros((0, 9)), np.zeros(0)) == 1.0


def test_summarize_predictions_keys_and_values() -> None:
    grades = np.array([10, 9, 9, 8, 7, 3])
    m = mv.summarize_predictions(
        _logits_for(grades),
        grades,
        ["Baseball"] * 3 + ["Basketball"] * 3,
        ["psa", "psa", "fanatics", "", "psa", "fanatics"],
        tag="val",
    )
    for key in ("mae_cont", "mae_int", "rmse_cont", "exact_acc", "within1_acc", "brier_psa6_10"):
        assert key in m
    assert m["mae_int"] == 0.0 and m["exact_acc"] == 1.0 and m["brier_psa6_10"] < 0.01
    assert set(m["per_grade_mae"]) == {"3", "7", "8", "9", "10"} and m["per_grade_mae"]["9"]["n"] == 2
    assert set(m["per_source_mae"]) == {"psa", "fanatics"}
    assert m["per_sport_mae"]["Baseball"]["n"] == 3
    empty = mv.summarize_predictions(np.zeros((0, 9)), np.zeros(0), [], [])
    assert empty["n"] == 0 and empty["per_grade_mae"] == {}


def test_save_predictions_npz_roundtrip(tmp_path: Path) -> None:
    grades = np.array([10, 4, 7])
    logits = _logits_for(grades)
    emb = np.random.default_rng(1).normal(size=(3, 16))
    path = tmp_path / "out" / "val_preds.npz"
    mv.save_predictions_npz(
        path,
        ids=["a", "b", "c"],
        grades=grades,
        sources=["psa", "", "x"],
        sports=["Baseball"] * 3,
        logits=logits,
        embeddings=emb,
        temperature=1.3,
    )
    z = np.load(path)
    expected_keys = {"ids", "grades", "sources", "sports", "logits", "probs", "pred_cont", "embeddings", "temperature"}
    assert set(z.files) == expected_keys
    assert z["logits"].shape == (3, 9) and z["probs"].shape == (3, 10) and z["pred_cont"].shape == (3,)
    assert z["embeddings"].shape == (3, 16) and float(z["temperature"]) == pytest.approx(1.3)
    assert z["ids"].tolist() == ["a", "b", "c"]
    np.testing.assert_allclose(z["probs"].sum(axis=1), 1.0, atol=1e-5)


def test_prior_threshold_logits_monotone() -> None:
    z = mv.prior_threshold_logits([10] * 50 + [9] * 30 + [8] * 10 + [2] * 2, power=0.5)
    assert z.shape == (9,) and np.all(np.diff(z) < 0)
    assert mv.inv_softplus(0.5) == pytest.approx(math.log(math.expm1(0.5)))


def test_infer_hidden_dim() -> None:
    from types import SimpleNamespace as NS

    assert mv.infer_hidden_dim(NS(hidden_size=1024)) == 1024  # DINOv2-L
    assert mv.infer_hidden_dim(NS(hidden_sizes=[192, 384, 768, 1536], hidden_size=None)) == 1536  # ConvNeXt-V2-L
    assert mv.infer_hidden_dim(NS(vision_config=NS(hidden_size=1152))) == 1152  # SigLIP so400m (full config)
    with pytest.raises(ValueError):
        mv.infer_hidden_dim(NS())


def test_lr_schedule_and_resume_helpers() -> None:
    f = mv.make_lr_lambda(total_steps=100, warmup_steps=10)
    assert f(0) == pytest.approx(0.1) and f(9) == pytest.approx(1.0)
    assert f(100) == pytest.approx(0.05)
    assert mv.compute_resume_step(1, 50) == 0 and mv.compute_resume_step(4, 50) == 150
    assert mv.strip_module_prefix({"module.a": 1, "b": 2}) == {"a": 1, "b": 2}


def test_get_dist_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORLD_SIZE", raising=False)
    assert mv.get_dist_env() == (False, 0, 0, 1)
    monkeypatch.setenv("WORLD_SIZE", "2")
    monkeypatch.setenv("RANK", "1")
    monkeypatch.setenv("LOCAL_RANK", "0")
    assert mv.get_dist_env() == (True, 1, 0, 2)


def test_metric_events_are_readable_by_tb_v2_watcher(tmp_path: Path) -> None:
    watcher = _load(WATCHER, "tb_v2_watcher_for_mv_test")
    grades = np.array([10, 9, 8, 6])
    val_m = mv.summarize_predictions(_logits_for(grades), grades, ["Baseball"] * 4, ["psa"] * 4, tag="epoch1_val")
    stream = tmp_path / "metrics_stream.jsonl"
    mv.append_metric_event(
        stream,
        {"type": "step", "step": 5, "epoch": 1, "train_loss": 0.7, "lr_backbone": 1e-5, "lr_head": 1e-4, "ts": 1.0},
    )
    mv.append_metric_event(
        stream, {"type": "epoch", "epoch": 1, "step": 5, "train_loss": 0.6, "val": val_m, "temp": 1.1, "ts": 2.0}
    )
    events = [json.loads(line) for line in stream.read_text().splitlines()]
    tags = {t for ev in events for t, *_ in watcher.extract_event_scalars(ev)}
    assert {"train/loss", "train/lr_backbone", "train/loss_epoch", "val/mae", "val/brier_psa6_10"} <= tags
    assert any(t.startswith("val_grade_mae/") for t in tags) and any(t.startswith("val_source_mae/") for t in tags)


def test_script_compiles_and_never_touches_the_live_trainer() -> None:
    import py_compile

    py_compile.compile(str(SCRIPT), doraise=True)
    src = SCRIPT.read_text(encoding="utf-8")
    assert "best_multiview_ordinal.pt" in src and "last_multiview_ordinal.pt" in src
    assert "best_convnext_ordinal.pt" not in src  # never overwrite the running v3 run's checkpoints


# --------------------------------------------------------------------------------------------------------------
# Torch: model, losses, end-to-end CPU training (mock_tiny backbone, no downloads)
# --------------------------------------------------------------------------------------------------------------


@requires_torch
def test_aggregator_outputs_monotone_logits_and_respects_masks() -> None:
    import torch

    torch.manual_seed(0)
    agg = mv.WeakestLinkViewAggregator(24, hidden_dim=32, embed_dim=16, fusion_layers=1, num_heads=4, dropout=0.0)
    agg.eval()
    b, v = 5, len(mv.ALL_VIEWS)
    feats = torch.randn(b, v, 24)
    slot_ids = torch.arange(v)
    type_ids = torch.tensor([mv.VIEW_TYPE_IDS[mv.view_type_of(n)] for n in mv.ALL_VIEWS])
    mask = torch.ones(b, v, dtype=torch.bool)
    mask[:, 8:] = False
    out = agg(feats, slot_ids, type_ids, mask)
    assert out["logits"].shape == (b, 9) and out["embedding"].shape == (b, 16)
    assert torch.all(out["logits"][:, 1:] <= out["logits"][:, :-1] + 1e-5)  # rank-consistent CORAL
    assert torch.all(out["attention"][:, 8:] < 1e-6) and torch.all(out["severity_weights"][:, 8:] < 1e-6)
    valid_max = out["severity"].masked_fill(~mask, -1e9).max(dim=1).values
    assert torch.all(out["weakest_link"] >= valid_max - 1e-5)
    feats2 = feats.clone()
    feats2[:, 8:] = 100.0  # masked views cannot change the answer
    torch.testing.assert_close(agg(feats2, slot_ids, type_ids, mask)["logits"], out["logits"])


@requires_torch
def test_one_dinged_corner_drags_the_grade_like_four() -> None:
    import torch

    agg = mv.WeakestLinkViewAggregator(8, hidden_dim=16, embed_dim=16, fusion_layers=0, num_heads=4, dropout=0.0)
    agg.eval()
    agg.init_biases_from_prior(mv.prior_threshold_logits(list(range(1, 11)) * 3))

    class FixedSeverity(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.value = torch.zeros(1, 6)

        def forward(self, h: torch.Tensor) -> torch.Tensor:
            return self.value.expand(h.shape[0], -1).unsqueeze(-1)

    sev = FixedSeverity()
    agg.severity = sev
    with torch.no_grad():
        agg.coral_fc.weight.zero_()  # isolate the weakest-link path
        agg.raw_tau.fill_(mv.inv_softplus(0.05))
        agg.raw_gain.fill_(mv.inv_softplus(1.0))
    args = (torch.randn(1, 6, 8), torch.arange(6), torch.tensor([0, 1, 2, 2, 2, 2]), torch.ones(1, 6, dtype=torch.bool))

    def grade(values: list[float]) -> float:
        sev.value = torch.tensor([values])
        with torch.no_grad():
            return float(mv.expected_grade_from_logits(agg(*args)["logits"])[0])

    mint = grade([0, 0, 0, 0, 0, 0])
    one = grade([0, 0, 4, 0, 0, 0])
    four = grade([0, 0, 4, 4, 4, 4])
    mean_equiv = grade([0, 0, 1, 1, 1, 1])  # what averaging one bad corner over four would look like
    assert one < mint - 1.0
    assert abs(one - four) < 0.25
    assert one < mean_equiv - 0.5


@requires_torch
def test_coral_biases_init_from_prior_are_ordered() -> None:
    import torch

    agg = mv.WeakestLinkViewAggregator(8, hidden_dim=16, embed_dim=16, fusion_layers=0, num_heads=4)
    prior = mv.prior_threshold_logits([10] * 40 + [9] * 20 + [5] * 5)
    agg.init_biases_from_prior(prior)
    b = agg.coral_biases().detach()
    assert torch.all(b[1:] < b[:-1])
    torch.testing.assert_close(b, torch.tensor(prior, dtype=b.dtype), atol=0.02, rtol=0)


@requires_torch
def test_composite_loss_components() -> None:
    import torch

    grades = torch.tensor([6, 9, 9, 3])
    logits = torch.tensor(_logits_for(grades.numpy(), scale=6.0), dtype=torch.float32, requires_grad=True)
    total, parts = mv.composite_ordinal_loss(logits, grades, l1_weight=0.25)
    assert parts["pair_rank"] == 0.0 and parts["n_pairs"] == 0
    assert float(total.detach()) == pytest.approx(parts["coral"] + 0.25 * parts["exp_l1"], rel=1e-5)
    lo, hi = torch.tensor([0, 3]), torch.tensor([1, 2])
    total_p, parts_p = mv.composite_ordinal_loss(
        logits, grades, l1_weight=0.25, pair_lo=lo, pair_hi=hi, pair_weight=0.3, pair_margin=0.5
    )
    assert parts_p["pair_rank"] == pytest.approx(0.0, abs=1e-4)  # predicted gaps already exceed the margins
    swapped = torch.tensor(_logits_for(np.array([9, 6, 3, 9]), scale=6.0), dtype=torch.float32, requires_grad=True)
    total_s, parts_s = mv.composite_ordinal_loss(swapped, grades, pair_lo=lo, pair_hi=hi, pair_weight=0.3)
    assert parts_s["pair_rank"] > 2.0 and parts_s["n_pairs"] == 2
    total_s.backward()
    assert swapped.grad is not None and torch.isfinite(swapped.grad).all()
    exp = mv.expected_grade_from_logits(logits)
    manual = torch.relu(0.5 * (grades[hi] - grades[lo]).float() - (exp[hi] - exp[lo])).mean()
    assert float(mv.pair_margin_ranking_loss(exp, grades, lo, hi, 0.5).detach()) == pytest.approx(
        float(manual.detach())
    )


@requires_torch
@pytest.mark.parametrize("edge_case", ["some_edges", "no_edges_in_batch", "base_views"])
def test_mock_model_forward_backward_every_param_gets_grad(edge_case: str) -> None:
    import torch

    torch.manual_seed(0)
    use_edges = edge_case != "base_views"
    model = mv.MultiViewOrdinalGrader(mv.MOCK_BACKBONE, use_edges=use_edges, embed_dim=32, fusion_layers=1)
    b = 3
    full = torch.randn(b, 2, 3, 40, 32)
    corners = torch.randn(b, 4, 3, 32, 32)
    edges = torch.randn(b, 4, 3, 16, 48) if use_edges else None
    edge_mask = None
    if use_edges:
        edge_mask = torch.zeros(b, 4, dtype=torch.bool)
        if edge_case == "some_edges":
            edge_mask[0] = True
            edge_mask[2, :2] = True
    out = model(full, corners, edges, edge_mask)
    assert out["logits"].shape == (b, 9) and out["embedding"].shape == (b, 32)
    assert out["severity"].shape == (b, 10 if use_edges else 6)
    loss, _ = mv.composite_ordinal_loss(out["logits"], torch.tensor([3, 9, 10]))
    loss.backward()
    missing = [n for n, p in model.named_parameters() if p.requires_grad and p.grad is None]
    assert missing == []  # DDP with find_unused_parameters=False needs every param in the graph


@requires_torch
def test_tta_hflip_torch_matches_numpy_and_brightness_is_bounded() -> None:
    import torch

    rng = np.random.default_rng(0)
    full, corners = rng.normal(size=(2, 2, 3, 8, 6)), rng.normal(size=(2, 4, 3, 5, 5))
    edges, mask = rng.normal(size=(2, 4, 3, 3, 9)), rng.random((2, 4)) > 0.5
    np_out = mv.tta_hflip_views(full, corners, edges, mask)
    t_out = mv.tta_hflip_views(*(torch.from_numpy(np.ascontiguousarray(x)) for x in (full, corners, edges, mask)))
    for a, b in zip(np_out, t_out, strict=True):
        np.testing.assert_allclose(a, b.numpy())
    x = torch.from_numpy(full).float()
    bright = mv.tta_brightness(x, 1.06, mv.IMAGENET_MEAN, mv.IMAGENET_STD)
    mean_t = torch.tensor(mv.IMAGENET_MEAN).view(3, 1, 1)
    std_t = torch.tensor(mv.IMAGENET_STD).view(3, 1, 1)
    raw = bright * std_t + mean_t
    assert float(raw.min()) >= -1e-6 and float(raw.max()) <= 1 + 1e-6


def _write_synthetic_dataset(root: Path, *, n_train: int = 16, n_val: int = 6, n_test: int = 6) -> Path:
    rng = np.random.default_rng(0)
    split_rows: dict[str, list[dict[str, Any]]] = {"train": [], "val": [], "test": []}
    counts = {"train": n_train, "val": n_val, "test": n_test}
    k = 0
    for split, n in counts.items():
        for i in range(n):
            grade = int(1 + (k * 7) % 10)
            landscape = k % 5 == 0
            h, w = (44, 60) if landscape else (60, 44)
            card = rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)
            # Worse grades get a "dinged" dark top-left corner so the toy task is learnable at all.
            card[:8, :8] = int(25 * grade)
            cid = f"{split}{i}"
            rel = Path("cards") / cid
            (root / rel).mkdir(parents=True, exist_ok=True)
            views = _crop_views(card, corner=16, edge=5, edges=(k % 2 == 0))
            paths = {}
            for name, im in views.items():
                im.save(root / rel / f"{name}.jpg", quality=95)
                paths[name] = str(rel / f"{name}.jpg")
            rec: dict[str, Any] = {
                "id": cid,
                "grade": grade,
                "sport": "Baseball" if k % 3 else "Basketball",
                "source": "psa" if k % 2 else "fanatics",
            }
            if k % 3 == 0:  # legacy `paths` with tl/tr/bl/br keys, as the live v2 builders write
                legacy = {"tl": "c_tl", "tr": "c_tr", "bl": "c_bl", "br": "c_br"}
                rec["paths"] = {alias: paths[canon] for alias, canon in legacy.items()}
                rec["paths"].update({kk: vv for kk, vv in paths.items() if not kk.startswith("c_")})
            else:
                rec["views"] = paths
            split_rows[split].append(rec)
            k += 1
    for split, rows in split_rows.items():
        (root / f"{split}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    train = split_rows["train"]
    pair_lines = []
    for a in range(0, len(train) - 1, 2):
        lo, hi = sorted((train[a], train[a + 1]), key=lambda r: r["grade"])
        pair_lines.append(
            {
                "low_id": lo["id"],
                "high_id": hi["id"],
                "grade_low": lo["grade"],
                "grade_high": hi["grade"],
                "issue_key": f"k{a}",
            }
        )
    pair_lines.append({"low_id": "train0", "high_id": "val0", "grade_low": 1, "grade_high": 2})  # must be dropped
    (root / "same_card_pairs.jsonl").write_text("".join(json.dumps(p) + "\n" for p in pair_lines))
    return root


def _cli(data: Path, out: Path, *extra: str) -> list[str]:
    return [
        "--dataset_dir",
        str(data),
        "--output_dir",
        str(out),
        "--backbone",
        mv.MOCK_BACKBONE,
        "--img_size",
        "32",
        "--embed_dim",
        "32",
        "--batch_size",
        "4",
        "--grad_accum",
        "2",
        "--workers",
        "0",
        "--log_every",
        "1",
        "--pair_index",
        str(data / "same_card_pairs.jsonl"),
        "--phone_aug",
        "--tta",
        *extra,
    ]


def _check_run_outputs(out: Path, *, n_val: int, n_test: int, embed_dim: int = 32) -> dict[str, Any]:
    for name in ("best_multiview_ordinal.pt", "last_multiview_ordinal.pt", "metrics.json", "metrics_stream.jsonl"):
        assert (out / name).is_file(), name
    for name, n in (("val_preds.npz", n_val), ("test_preds.npz", n_test)):
        z = np.load(out / name)
        assert z["logits"].shape == (n, 9) and z["probs"].shape == (n, 10)
        assert z["pred_cont"].shape == (n,) and z["embeddings"].shape == (n, embed_dim)
        assert len(z["ids"]) == len(z["grades"]) == len(z["sources"]) == len(z["sports"]) == n
        assert np.isfinite(z["logits"]).all() and float(z["temperature"]) > 0
    metrics = json.loads((out / "metrics.json").read_text())
    for key in ("per_grade_mae", "per_source_mae", "per_sport_mae", "brier_psa6_10", "final_test", "history"):
        assert key in metrics, key
    assert metrics["view_names"][-4:] == list(mv.EDGE_VIEWS)
    return metrics


@requires_torch
def test_end_to_end_cpu_training_then_resume(tmp_path: Path) -> None:
    import torch

    data = _write_synthetic_dataset(tmp_path / "data")
    out = tmp_path / "run"
    summary = mv.main(_cli(data, out, "--epochs", "2"))
    assert summary is not None and summary["same_card_pairs"] == 8
    _check_run_outputs(out, n_val=6, n_test=6)
    events = [json.loads(line) for line in (out / "metrics_stream.jsonl").read_text().splitlines()]
    kinds = [e["type"] for e in events]
    assert kinds.count("epoch") == 2 and kinds[-1] == "test" and "step" in kinds
    step_ev = next(e for e in events if e["type"] == "step")
    assert {"train_loss", "lr_backbone", "lr_head", "loss_pair_rank", "pairs_per_batch"} <= set(step_ev)
    assert any(e["type"] == "step" and e["pairs_per_batch"] > 0 for e in events)

    ckpt = torch.load(out / "last_multiview_ordinal.pt", map_location="cpu", weights_only=True)
    assert ckpt["epoch"] == 2 and "optimizer_state_dict" in ckpt and ckpt["backbone"] == mv.MOCK_BACKBONE
    resumed = mv.main(_cli(data, out, "--epochs", "3", "--resume", str(out / "last_multiview_ordinal.pt")))
    assert resumed is not None
    events = [json.loads(line) for line in (out / "metrics_stream.jsonl").read_text().splitlines()]
    assert [e["epoch"] for e in events if e["type"] == "epoch"] == [1, 2, 3]
    last = torch.load(out / "last_multiview_ordinal.pt", map_location="cpu", weights_only=True)
    assert last["epoch"] == 3 and last["opt_step"] > ckpt["opt_step"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@requires_torch
def test_two_process_gloo_ddp_run(tmp_path: Path) -> None:
    data = _write_synthetic_dataset(tmp_path / "data")
    out = tmp_path / "ddp"
    cmd = [
        sys.executable,
        "-m",
        "torch.distributed.run",
        "--nproc_per_node",
        "2",
        "--master_addr",
        "127.0.0.1",
        "--master_port",
        str(_free_port()),
        str(SCRIPT),
        *_cli(data, out, "--epochs", "1"),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    assert "world_size=2" in proc.stdout
    _check_run_outputs(out, n_val=6, n_test=6)


def _save_tiny_hf_backbone(kind: str, path: Path) -> None:
    """Randomly initialized, tiny versions of the real backbone families, saved locally (no download)."""
    import transformers as tf

    if kind == "dinov2":
        cfg = tf.Dinov2Config(
            hidden_size=32,
            num_hidden_layers=2,
            num_attention_heads=4,
            intermediate_size=64,
            patch_size=8,
            image_size=32,
        )
        model = tf.Dinov2Model(cfg)
    elif kind == "convnextv2":
        cfg = tf.ConvNextV2Config(hidden_sizes=[8, 16, 24, 32], depths=[1, 1, 1, 1], image_size=32)
        model = tf.ConvNextV2Model(cfg)
    else:
        vision = {
            "hidden_size": 32,
            "num_hidden_layers": 2,
            "num_attention_heads": 4,
            "intermediate_size": 64,
            "patch_size": 8,
            "image_size": 32,
        }
        text = {"hidden_size": 32, "num_hidden_layers": 1, "num_attention_heads": 4, "intermediate_size": 64}
        model = tf.SiglipModel(tf.SiglipConfig(vision_config=vision, text_config=text))
    model.save_pretrained(path)


@requires_hf
@pytest.mark.parametrize("kind", ["dinov2", "convnextv2", "siglip"])
def test_hf_backbone_families_build_pool_and_train(kind: str, tmp_path: Path) -> None:
    import torch

    path = tmp_path / kind
    _save_tiny_hf_backbone(kind, path)
    model = mv.MultiViewOrdinalGrader(str(path), use_edges=True, embed_dim=32, gradient_checkpointing=True)
    assert model.backbone.feat_dim == 64  # [global, local] of a 32-wide backbone, read from its config
    if kind == "siglip":
        assert model.backbone.accepts_interp  # 40x32 full views != the 32x32 pretraining size
        assert not any("text" in n for n, _ in model.named_parameters())  # image tower only
    model.train()
    edge_mask = torch.tensor([[True, True, False, True], [False, False, False, False]])
    assert model.backbone.checkpointing == ("stages" if kind == "convnextv2" else "hf")
    edges = torch.randn(2, 4, 3, 32, 64)  # ConvNeXt downsamples 32x, so strips need >= 32 px
    out = model(torch.randn(2, 2, 3, 40, 32), torch.randn(2, 4, 3, 32, 32), edges, edge_mask)
    assert out["logits"].shape == (2, 9) and out["embedding"].shape == (2, 32)
    loss, _ = mv.composite_ordinal_loss(out["logits"], torch.tensor([4, 10]))
    loss.backward()
    missing = [n for n, p in model.named_parameters() if p.requires_grad and p.grad is None]
    assert missing == []  # e.g. DINOv2's mask_token is frozen so DDP never waits on it
