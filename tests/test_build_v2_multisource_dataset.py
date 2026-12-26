"""Unit and integration tests for scripts/build_v2_multisource_dataset.py."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_v2_multisource_dataset as mod  # noqa: E402

# ---------------------------------------------------------------------------
# Synthetic PSA slab image generators
# ---------------------------------------------------------------------------


def make_synthetic_portrait_slab(
    width: int = 700,
    height: int = 1200,
    *,
    card_color: tuple[int, int, int] = (35, 70, 130),
    slab_color: tuple[int, int, int] = (45, 45, 45),
    add_hs_watermark: bool = False,
) -> Image.Image:
    """Create a realistic synthetic portrait PSA slab scan (AR ~0.583, valid red header)."""
    arr = np.full((height, width, 3), slab_color, dtype=np.uint8)
    # Red PSA flip header across top ~3%..18%
    arr[int(height * 0.03) : int(height * 0.18), int(width * 0.10) : int(width * 0.90)] = (205, 30, 30)
    # Physical card inside the slab well (~25%..93.5% y, 9.5%..90.5% x)
    arr[int(height * 0.25) : int(height * 0.935), int(width * 0.095) : int(width * 0.905)] = card_color
    im = Image.fromarray(arr)

    if add_hs_watermark:
        # Stamp bright white "Huggins and Scott Auctions" watermark along bottom ~9.5%..bottom
        # (spanning both the bottom 4.5% of the scan and the 0.905..0.935 zone normal crop keeps)
        draw = ImageDraw.Draw(im)
        wm_top = int(height * 0.905)
        wm_bot = int(height * 0.990)
        draw.rectangle([int(width * 0.08), wm_top, int(width * 0.92), wm_bot], fill=(255, 255, 255))
        draw.text((int(width * 0.12), wm_top + 8), "Huggins and Scott Auctions", fill=(255, 255, 255))
    return im


def make_synthetic_landscape_slab(
    width: int = 1200,
    height: int = 700,
    *,
    card_color: tuple[int, int, int] = (40, 95, 60),
    slab_color: tuple[int, int, int] = (45, 45, 45),
    flip_on_right: bool = True,
    add_hs_watermark: bool = False,
) -> Image.Image:
    """Create a synthetic landscape PSA slab scan (AR ~0.583)."""
    arr = np.full((height, width, 3), slab_color, dtype=np.uint8)
    if flip_on_right:
        arr[int(height * 0.10) : int(height * 0.90), int(width * 0.80) : int(width * 0.96)] = (205, 30, 30)
        arr[int(height * 0.095) : int(height * 0.905), int(width * 0.065) : int(width * 0.750)] = card_color
    else:
        arr[int(height * 0.10) : int(height * 0.90), int(width * 0.04) : int(width * 0.20)] = (205, 30, 30)
        arr[int(height * 0.095) : int(height * 0.905), int(width * 0.250) : int(width * 0.935)] = card_color
    im = Image.fromarray(arr)

    if add_hs_watermark:
        # Stamp white watermark across the bottom of the cropped landscape region (0.875..0.985)
        draw = ImageDraw.Draw(im)
        wm_top = int(height * 0.875)
        wm_bot = int(height * 0.985)
        draw.rectangle([int(width * 0.05), wm_top, int(width * 0.95), wm_bot], fill=(255, 255, 255))
    return im


def save_slab_pair(
    front_path: Path,
    back_path: Path,
    *,
    width: int = 700,
    height: int = 1200,
    card_color: tuple[int, int, int] = (35, 70, 130),
    add_hs_watermark: bool = False,
    landscape: bool = False,
) -> None:
    front_path.parent.mkdir(parents=True, exist_ok=True)
    back_path.parent.mkdir(parents=True, exist_ok=True)
    if landscape:
        f_im = make_synthetic_landscape_slab(
            width=max(width, height),
            height=min(width, height),
            card_color=card_color,
            flip_on_right=True,
            add_hs_watermark=add_hs_watermark,
        )
        b_im = make_synthetic_landscape_slab(
            width=max(width, height),
            height=min(width, height),
            card_color=(60, 60, 90),
            flip_on_right=False,
            add_hs_watermark=False,
        )
    else:
        f_im = make_synthetic_portrait_slab(
            width=width,
            height=height,
            card_color=card_color,
            add_hs_watermark=add_hs_watermark,
        )
        b_im = make_synthetic_portrait_slab(
            width=width,
            height=height,
            card_color=(60, 60, 90),
            add_hs_watermark=False,
        )
    f_im.save(front_path, format="JPEG", quality=95)
    b_im.save(back_path, format="JPEG", quality=95)


def save_cc_precropped_views(
    base_dir: Path,
    rel_dir: str,
    *,
    color: tuple[int, int, int] = (20, 110, 150),
    size: tuple[int, int] = (400, 400),
) -> dict[str, str]:
    """Create 6 pre-cropped JPEGs (note: square 400x400 would fail raw slab AR if re-cropped!)."""
    target_dir = base_dir / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    for idx, view in enumerate(mod.VIEW_KEYS):
        c = (
            min(255, color[0] + idx * 10),
            min(255, color[1] + idx * 5),
            min(255, color[2]),
        )
        im = Image.new("RGB", size if view in ("front", "back") else (320, 320), c)
        p = target_dir / f"{view}.jpg"
        im.save(p, format="JPEG", quality=92)
        paths[view] = f"{rel_dir}/{view}.jpg"
    return paths


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


# ---------------------------------------------------------------------------
# 1. Qualifier / cleaning & grade parsing tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "1955 Topps #123 Sandy Koufax PSA 6 O/C",
        "1955 Topps #123 Sandy Koufax PSA 6 o/c",
        "1952 Topps #311 Mickey Mantle PSA 4 M/K",
        "1961 Fleer Wilt Chamberlain PSA 7 S/T",
        "1968 Topps Nolan Ryan PSA 8 P/D",
        "1971 Topps Roberto Clemente PSA 8 O/F",
        "1954 Topps Hank Aaron PSA 3 M/C",
        "1986 Fleer Michael Jordan #57 PSA 8 (OC)",
        "1986 Fleer Michael Jordan #57 PSA 8 (MK)",
        "1986 Fleer Michael Jordan #57 PSA 8 (ST)",
        "1986 Fleer Michael Jordan #57 PSA 8 (PD)",
        "1986 Fleer Michael Jordan #57 PSA 8 (OF)",
        "1986 Fleer Michael Jordan #57 PSA 8 (MC)",
        "1953 Bowman Mickey Mantle PSA 5 (Q)",
        "1986 Fleer Michael Jordan PSA 8 OC",
        "1986 Fleer Michael Jordan PSA 8 ST",
        "1986 Fleer Michael Jordan PSA 8 OF",
        "1952 Topps Mickey Mantle PSA AUTH",
        "1952 Topps Mickey Mantle PSA AUTHENTIC",
        "1952 Topps Mickey Mantle PSA 4 ALTERED",
        "1952 Topps Mickey Mantle PSA 4 TRIMMED",
        "2018 Bowman Chrome Shohei Ohtani Auto PSA 10",
        "2018 Bowman Chrome Shohei Ohtani Autograph PSA 10",
        "1952 Topps Mickey Mantle PSA/DNA 9",
        "2001 SP Authentic Tiger Woods #45 PSA Authentic",
        "2001 SP Authentic Tiger Woods #45 Auto PSA 10",
        "2001 SP Authentic Tiger Woods #45 PSA 9 (OC)",
    ],
)
def test_has_disqualifying_text_rejects_qualifiers_and_auth_auto(title: str) -> None:
    assert mod.has_disqualifying_text(title) is True


@pytest.mark.parametrize(
    "title",
    [
        "2001 SP Authentic Tiger Woods #45 PSA 10",
        "2003-04 Upper Deck SP Authentic LeBron James #148 PSA 9",
        "1956 Topps Stan Musial St. Louis Cardinals PSA 7",
        "1960 Topps Hall of Fame PSA 8",
        "1955 Topps #123 Sandy Koufax PSA 7",
        "1986 Fleer #57 Michael Jordan PSA 9",
        "2020 Upper Deck Young Guns Alexis Lafreniere PSA 10",
    ],
)
def test_has_disqualifying_text_preserves_clean_and_sp_authentic(title: str) -> None:
    assert mod.has_disqualifying_text(title) is False


def test_parse_whole_grade() -> None:
    for g in range(1, 11):
        assert mod.parse_whole_grade(g) == g
        assert mod.parse_whole_grade(str(g)) == g
    for bad in ("0", "11", "8.5", "8.0", "8 OC", "", None, True, False, 0, 11, 8.5):
        assert mod.parse_whole_grade(bad) is None


# ---------------------------------------------------------------------------
# 2. Sport inference tests
# ---------------------------------------------------------------------------


def test_infer_sport() -> None:
    assert mod.infer_sport("Basketball", "Some Generic Title", 2020) == "Basketball"
    assert mod.infer_sport("Boxing", "1965 Topps", 1965) == "Boxing & MMA"
    assert mod.infer_sport(None, "1986 Fleer #57 Michael Jordan PSA 9", 1986) == "Basketball"
    assert mod.infer_sport(None, "2000 Playoff Contenders Tom Brady Football PSA 9", 2000) == "Football"
    assert mod.infer_sport(None, "1979 O-Pee-Chee #18 Wayne Gretzky PSA 8", 1979) == "Hockey"
    assert mod.infer_sport(None, "1979 O-Pee-Chee Baseball #10 PSA 8", 1979) == "Baseball"
    assert mod.infer_sport(None, "2014 Panini Prizm World Cup Lionel Messi PSA 10", 2014) == "Soccer"
    assert mod.infer_sport(None, "2001 SP Authentic Tiger Woods Golf PSA 10", 2001) == "Golf"
    assert mod.infer_sport(None, "1965 Topps Muhammad Ali Boxing PSA 6", 1965) == "Boxing & MMA"
    assert mod.infer_sport(None, "2020 Topps Chrome Formula 1 Lewis Hamilton PSA 10", 2020) == "Racing"
    assert mod.infer_sport(None, "2003 NetPro Roger Federer Tennis PSA 10", 2003) == "Tennis"
    # Pre-1975 Topps/Bowman/Goudey/T206/Play Ball/Leaf fallback -> Baseball
    assert mod.infer_sport(None, "1954 Bowman #77 Unknown Rookie PSA 6", 1954) == "Baseball"
    assert mod.infer_sport(None, "1948 Leaf #10 Unknown Player PSA 5", 1948) == "Baseball"
    assert mod.infer_sport(None, "1939 Play Ball #15 Unknown Player PSA 4", 1939) == "Baseball"
    # Post-1975 generic fallback -> Sports
    assert mod.infer_sport(None, "2022 Topps Chrome #44 Unknown Athlete PSA 10", 2022) == "Sports"


# ---------------------------------------------------------------------------
# 3. All 4 source schemas + O/C rejection + missing-back skipping
# ---------------------------------------------------------------------------


def test_load_all_four_source_schemas_and_filtering(tmp_path: Path) -> None:
    ds_root = tmp_path / "datasets"

    # 1. fanatics_collect (fc)
    fc_root = ds_root / "fanatics_collect"
    save_slab_pair(fc_root / "images/psa8/fc1_f.jpg", fc_root / "images/psa8/fc1_b.jpg")
    save_slab_pair(fc_root / "images/psa8/fc_oc_f.jpg", fc_root / "images/psa8/fc_oc_b.jpg")
    save_slab_pair(fc_root / "images/psa8/fc_half_f.jpg", fc_root / "images/psa8/fc_half_b.jpg")
    save_slab_pair(fc_root / "images/psa8/fc_sp_f.jpg", fc_root / "images/psa8/fc_sp_b.jpg")
    write_jsonl(
        fc_root / "manifest.jsonl",
        [
            {
                "id": "fc-valid-1",
                "psa_cert": "11111111",
                "grade": "8",
                "title": "1986 Fleer Michael Jordan #57 PSA 8",
                "category": "Basketball",
                "year": 1986,
                "front": {"path": "images/psa8/fc1_f.jpg", "width": 700, "height": 1200},
                "back": {"path": "images/psa8/fc1_b.jpg", "width": 700, "height": 1200},
            },
            {
                "id": "fc-sp-authentic",
                "psa_cert": "11111112",
                "grade": "10",
                "title": "2001 SP Authentic Tiger Woods #45 PSA 10",
                "category": "Golf",
                "year": 2001,
                "front": {"path": "images/psa8/fc_sp_f.jpg", "width": 700, "height": 1200},
                "back": {"path": "images/psa8/fc_sp_b.jpg", "width": 700, "height": 1200},
            },
            {
                "id": "fc-oc-reject",
                "psa_cert": "11111113",
                "grade": "8",
                "title": "1955 Topps Sandy Koufax PSA 8 O/C",
                "category": "Baseball",
                "year": 1955,
                "front": {"path": "images/psa8/fc_oc_f.jpg", "width": 700, "height": 1200},
                "back": {"path": "images/psa8/fc_oc_b.jpg", "width": 700, "height": 1200},
            },
            {
                "id": "fc-half-reject",
                "psa_cert": "11111114",
                "grade": "8.5",
                "title": "1955 Topps Sandy Koufax PSA 8.5",
                "category": "Baseball",
                "year": 1955,
                "front": {"path": "images/psa8/fc_half_f.jpg", "width": 700, "height": 1200},
                "back": {"path": "images/psa8/fc_half_b.jpg", "width": 700, "height": 1200},
            },
            {
                "id": "fc-no-back",
                "psa_cert": "11111115",
                "grade": "8",
                "title": "1955 Topps Sandy Koufax PSA 8",
                "category": "Baseball",
                "year": 1955,
                "front": {"path": "images/psa8/fc1_f.jpg", "width": 700, "height": 1200},
                "back": None,
            },
        ],
    )

    # 2. all_sports_psa (cc, pre-cropped 6-view)
    cc_root = ds_root / "all_sports_psa"
    cc_paths = save_cc_precropped_views(cc_root, "cards/psa7/cc1")
    write_jsonl(
        cc_root / "manifest.jsonl",
        [
            {
                "id": "cc1",
                "psa_cert": "22222222",
                "grade": 7,
                "sport": "Baseball",
                "year": 1969,
                "item_name": "1969 Topps Reggie Jackson #260 PSA 7",
                "paths": cc_paths,
            },
            {
                "id": "cc-missing-corner",
                "psa_cert": "22222223",
                "grade": 7,
                "sport": "Baseball",
                "year": 1969,
                "item_name": "1969 Topps Missing Corner PSA 7",
                "paths": {**cc_paths, "br": "cards/psa7/cc1/does_not_exist.jpg"},
            },
        ],
    )

    # 3. external/rea (rea)
    rea_root = ds_root / "external" / "rea"
    save_slab_pair(rea_root / "raw/psa5/r1/front.jpg", rea_root / "raw/psa5/r1/back.jpg")
    write_jsonl(
        rea_root / "manifest.jsonl",
        [
            {
                "id": "rea-1",
                "grade": 5,
                "title": "1954 Bowman #42 Unknown Player PSA 5",
                "paths": {"front": "raw/psa5/r1/front.jpg", "back": "raw/psa5/r1/back.jpg"},
            },
            {
                "id": "rea-front-only",
                "grade": 5,
                "title": "1954 Bowman #43 Front Only PSA 5",
                "paths": {"front": "raw/psa5/r1/front.jpg"},
            },
        ],
    )

    # 4. external/huggins_and_scott (hs)
    hs_root = ds_root / "external" / "huggins_and_scott"
    save_slab_pair(
        hs_root / "raw/psa6/h1/front.jpg",
        hs_root / "raw/psa6/h1/back.jpg",
        add_hs_watermark=True,
    )
    write_jsonl(
        hs_root / "manifest.jsonl",
        [
            {
                "id": "hs-1",
                "grade": 6,
                "title": "1979 O-Pee-Chee #18 Wayne Gretzky PSA 6",
                "paths": {"front": "raw/psa6/h1/front.jpg", "back": "raw/psa6/h1/back.jpg"},
            },
            {
                "id": "hs-oc-reject",
                "grade": 6,
                "title": "1956 Topps Mickey Mantle PSA 6 (OC)",
                "paths": {"front": "raw/psa6/h1/front.jpg", "back": "raw/psa6/h1/back.jpg"},
            },
        ],
    )

    cands, _ = mod.load_all_candidates(ds_root)
    by_src = {c.source: [] for c in cands}
    for c in cands:
        by_src[c.source].append(c)

    assert len(cands) == 5
    assert sorted(c.cid for c in by_src["fc"]) == ["fc_fc-sp-authentic", "fc_fc-valid-1"]
    assert [c.cid for c in by_src["cc"]] == ["cc_cc1"]
    assert [c.cid for c in by_src["rea"]] == ["rea_rea-1"]
    assert [c.cid for c in by_src["hs"]] == ["hs_hs-1"]
    # Verify inferred sports and years
    rea_c = by_src["rea"][0]
    assert rea_c.sport == "Baseball"
    assert rea_c.year == 1954
    hs_c = by_src["hs"][0]
    assert hs_c.sport == "Hockey"
    assert hs_c.year == 1979


# ---------------------------------------------------------------------------
# 4. Exact psa_cert deduplication priority (fc > cc > rea > hs) + highest res
# ---------------------------------------------------------------------------


def test_dedup_psa_cert_priority_and_resolution(tmp_path: Path) -> None:
    p_low = tmp_path / "low.jpg"
    p_high = tmp_path / "high.jpg"
    Image.new("RGB", (600, 1000), (10, 20, 30)).save(p_low, format="JPEG")
    Image.new("RGB", (900, 1500), (10, 20, 30)).save(p_high, format="JPEG")

    def mk(cid: str, src: str, cert: str, front: Path, res: int = 0) -> mod.CardCandidate:
        return mod.CardCandidate(
            cid=cid,
            source=src,
            psa_cert=cert,
            grade=8,
            sport="Baseball",
            year=1980,
            item_name="Test Card",
            front_path=front,
            back_path=front,
            resolution_hint=res,
        )

    candidates = [
        # Same cert across all 4 sources: fc MUST win even if hs has higher res
        mk("hs_a", "hs", "CERT1", p_high, res=900 * 1500),
        mk("rea_a", "rea", "CERT1", p_high, res=900 * 1500),
        mk("cc_a", "cc", "CERT1", p_high, res=900 * 1500),
        mk("fc_a", "fc", "CERT1", p_low, res=600 * 1000),
        # cc vs rea vs hs -> cc wins
        mk("hs_b", "hs", "CERT2", p_high),
        mk("rea_b", "rea", "CERT2", p_high),
        mk("cc_b", "cc", "CERT2", p_low),
        # rea vs hs -> rea wins
        mk("hs_c", "hs", "CERT3", p_high),
        mk("rea_c", "rea", "CERT3", p_low),
        # Same source (fc) -> highest resolution wins (tested via on-disk size when res=0)
        mk("fc_d_low", "fc", "CERT4", p_low, res=0),
        mk("fc_d_high", "fc", "CERT4", p_high, res=0),
        # Empty certs never collide with each other
        mk("rea_nocert_1", "rea", "", p_low),
        mk("hs_nocert_2", "hs", "", p_low),
    ]

    deduped, dropped = mod.deduplicate_candidates(candidates)
    kept_cids = {c.cid for c in deduped}
    assert dropped == 7
    assert kept_cids == {"fc_a", "cc_b", "rea_c", "fc_d_high", "rea_nocert_1", "hs_nocert_2"}


# ---------------------------------------------------------------------------
# 5. Unwatermarked source prioritization over H&S + round-robin diversity
# ---------------------------------------------------------------------------


def test_select_balanced_prioritizes_unwatermarked_over_hs(tmp_path: Path) -> None:
    dummy = tmp_path / "x.jpg"
    Image.new("RGB", (600, 1000), (20, 20, 20)).save(dummy, format="JPEG")

    def mk(src: str, idx: int, grade: int) -> mod.CardCandidate:
        return mod.CardCandidate(
            cid=f"{src}_{grade}_{idx}",
            source=src,
            psa_cert=f"{src}{grade}{idx:04d}",
            grade=grade,
            sport="Baseball",
            year=1990,
            item_name="Card",
            front_path=dummy,
            back_path=dummy,
        )

    # Grade 8: abundant clean sources (4 fc, 4 cc, 4 rea = 12 clean) + 10 hs, max=6 (oversample 1.0 -> cap=6)
    # Grade 5: scarce clean sources (2 fc, 1 rea = 3 clean) + 10 hs, max=6 (oversample 1.0 -> cap=6)
    cands: list[mod.CardCandidate] = []
    for i in range(4):
        cands.extend([mk("fc", i, 8), mk("cc", i, 8), mk("rea", i, 8)])
    for i in range(10):
        cands.append(mk("hs", i, 8))

    cands.extend([mk("fc", 0, 5), mk("fc", 1, 5), mk("rea", 0, 5)])
    for i in range(10):
        cands.append(mk("hs", i, 5))

    selected = mod.select_balanced_candidates(cands, max_per_grade=6, oversample_factor=1.0, seed=42)
    g8 = [c for c in selected if c.grade == 8]
    g5 = [c for c in selected if c.grade == 5]

    assert len(g8) == 6
    # Round-robin across fc, cc, rea -> 2 each, ZERO hs
    assert Counter(c.source for c in g8) == {"fc": 2, "cc": 2, "rea": 2}
    assert [c.source for c in g8[:3]] == ["fc", "cc", "rea"]

    assert len(g5) == 6
    # First 3 are clean (fc, rea, fc), last 3 are hs filling the deficit
    assert all(c.source != "hs" for c in g5[:3])
    assert all(c.source == "hs" for c in g5[3:])
    assert Counter(c.source for c in g5) == {"fc": 2, "rea": 1, "hs": 3}


def test_build_dataset_fills_max_per_grade_without_hs_when_clean_suffices(tmp_path: Path) -> None:
    ds_root = tmp_path / "datasets"
    out_dir = tmp_path / "out"

    fc_root = ds_root / "fanatics_collect"
    fc_rows = []
    for i in range(4):
        save_slab_pair(fc_root / f"img/f{i}.jpg", fc_root / f"img/b{i}.jpg")
        fc_rows.append(
            {
                "id": f"fc{i}",
                "psa_cert": f"9000{i}",
                "grade": "8",
                "title": f"1989 Upper Deck Ken Griffey Jr #{i} PSA 8",
                "category": "Baseball",
                "year": 1989,
                "front": {"path": f"img/f{i}.jpg", "width": 700, "height": 1200},
                "back": {"path": f"img/b{i}.jpg", "width": 700, "height": 1200},
            }
        )
    write_jsonl(fc_root / "manifest.jsonl", fc_rows)

    hs_root = ds_root / "external" / "huggins_and_scott"
    hs_rows = []
    for i in range(4):
        save_slab_pair(hs_root / f"raw/f{i}.jpg", hs_root / f"raw/b{i}.jpg", add_hs_watermark=True)
        hs_rows.append(
            {
                "id": f"hs{i}",
                "grade": 8,
                "title": f"1956 Topps Mickey Mantle #{i} PSA 8",
                "paths": {"front": f"raw/f{i}.jpg", "back": f"raw/b{i}.jpg"},
            }
        )
    write_jsonl(hs_root / "manifest.jsonl", hs_rows)

    summary = mod.build_dataset(
        ds_root,
        out_dir,
        max_per_grade=3,
        oversample_factor=1.5,
        workers=4,
        max_side=1024,
        seed=42,
    )
    assert summary["grade_counts"] == {8: 3}
    assert summary["source_counts"] == {"fc": 3}  # Zero H&S used!


# ---------------------------------------------------------------------------
# 6. Card location, orientation and H&S bottom watermark trimming
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("right", [False, True])
def test_same_end_landscape_labels_never_enter_either_face(right: bool) -> None:
    front = make_synthetic_landscape_slab(flip_on_right=right)
    back = make_synthetic_landscape_slab(flip_on_right=right, card_color=(62, 79, 130))
    fc, bc, orient = mod.crop_psa_pair(front, back)
    assert orient == ("landscape(front=1,back=1)" if right else "landscape(front=-1,back=-1)")
    for face in (fc, bc):
        assert face is not None
        assert abs(face.width - 822) < 10 and abs(face.height - 567) < 10
        assert np.asarray(face)[:, :, 0].max() < 100


def test_bar_pattern_beats_red_art_and_dark_blue_reverse_label_is_recognized() -> None:
    front = make_synthetic_portrait_slab()
    # A thin red label frame has less red than the artwork at the opposite end.
    front.paste("white", (75, 42, 625, 208))
    for x in range(100, 390, 5):
        front.paste("black", (x, 158, x + 2, 195))
    front.paste((222, 17, 22), (75, 970, 625, 1110))
    back = make_synthetic_portrait_slab()
    back.paste((13, 36, 95), (70, 36, 630, 216))
    back = back.transpose(Image.Transpose.ROTATE_180)
    fc, bc, orient = mod.crop_psa_pair(front, back)
    assert orient == "portrait(front=0,back=2)"
    assert fc is not None and bc is not None
    assert fc.getpixel((280, fc.height - 50)) == (222, 17, 22)
    assert np.asarray(fc).max() < 230
    assert bc.getpixel((280, 100)) == (35, 70, 130)


def test_small_card_in_a_dark_insert_requires_matching_faces() -> None:
    slab = Image.new("RGB", (700, 1200), (52, 52, 52))
    slab.paste((205, 30, 30), (70, 36, 630, 216))
    # Thin retaining rails just outside the paper must not set the crop.
    for y in (391, 1025):
        slab.paste("white", (210, y, 490, y + 3))
    slab.paste((235, 228, 201), (180, 412, 520, 1005))
    slab.paste((63, 127, 44), (199, 432, 501, 985))
    fc, bc, _ = mod.crop_psa_pair(slab, slab)
    for face in (fc, bc):
        assert face is not None
        assert abs(face.width - 340) < 9 and abs(face.height - 593) < 9
        assert np.asarray(face).max() == 235
    assert mod.crop_psa_pair(slab, make_synthetic_portrait_slab()) == (None, None, "inconsistent_card_size")


def test_high_contrast_outer_rails_do_not_replace_the_vintage_card_edges() -> None:
    slab = Image.new("RGB", (700, 1200), (24, 24, 24))
    slab.paste((205, 30, 30), (70, 36, 630, 216))
    slab.paste((250, 250, 250), (35, 268, 665, 1156))
    slab.paste((50, 50, 50), (43, 274, 657, 1149))
    slab.paste((174, 124, 83), (84, 378, 616, 1050))
    front, back, _ = mod.crop_psa_pair(slab, slab)
    for face in (front, back):
        assert face is not None
        assert abs(face.width - 532) < 10 and abs(face.height - 672) < 10
        assert np.asarray(face).max() == 174


def test_unknown_or_conflicting_label_and_missing_edges_skip_the_pair() -> None:
    front = make_synthetic_portrait_slab()
    uncertain = make_synthetic_portrait_slab()
    uncertain.paste((45, 45, 45), (70, 36, 630, 216))
    assert mod.crop_psa_pair(front, uncertain) == (None, None, "uncertain_back_label")
    for y in (100, 1050):
        uncertain.paste("white", (100, y, 400, y + 42))
        for x in range(100, 400, 5):
            uncertain.paste("black", (x, y, x + 2, y + 42))
    assert mod.crop_psa_pair(uncertain, front) == (None, None, "uncertain_front_label")
    empty = make_synthetic_portrait_slab(card_color=(45, 45, 45))
    assert mod.crop_psa_pair(front, empty) == (None, None, "uncertain_back_edges")


def test_hs_portrait_watermark_removed_from_front_and_bottom_corners(tmp_path: Path) -> None:
    front_im = make_synthetic_portrait_slab(700, 1200, card_color=(30, 65, 125), add_hs_watermark=True)
    back_im = make_synthetic_portrait_slab(700, 1200, card_color=(55, 55, 85), add_hs_watermark=False)

    # Sanity check: without H&S guard, white watermark leaks into cropped front and bl/br corners!
    fc_unguarded, _, _ = mod.crop_psa_pair(front_im, back_im, hs_watermark_guard=False)
    assert fc_unguarded is not None
    unguarded_corners = mod.extract_corner_crops(fc_unguarded, frac=0.22, out_size=320)
    assert np.asarray(fc_unguarded).max() > 240
    assert np.asarray(unguarded_corners["bl"]).max() > 240
    assert np.asarray(unguarded_corners["br"]).max() > 240

    # With H&S guard via process_one_card(source="hs"), white watermark is completely removed!
    front_p = tmp_path / "hs_f.jpg"
    back_p = tmp_path / "hs_b.jpg"
    front_im.save(front_p, format="JPEG", quality=95)
    back_im.save(back_p, format="JPEG", quality=95)

    cand = mod.CardCandidate(
        cid="hs_wm_test",
        source="hs",
        psa_cert="",
        grade=7,
        sport="Baseball",
        year=1955,
        item_name="1955 Topps Sandy Koufax PSA 7",
        front_path=front_p,
        back_path=back_p,
    )
    cards_dir = tmp_path / "cards"
    status, rec, card_dir = mod.process_one_card(cand, cards_dir, max_side=1024)
    assert status == "saved"
    assert rec is not None and card_dir is not None

    for view in ("front", "bl", "br"):
        with Image.open(card_dir / f"{view}.jpg") as im:
            arr = np.asarray(im)
        # Card is dark blue (30, 65, 125) and slab is dark gray (45, 45, 45); no white watermark pixels!
        assert arr.max() < 160, f"White watermark leaked into hs {view}.jpg (max={arr.max()})"


def test_hs_landscape_watermark_removed_from_front_and_bottom_corners() -> None:
    front_im = make_synthetic_landscape_slab(1200, 700, card_color=(35, 90, 55), add_hs_watermark=True)
    back_im = make_synthetic_landscape_slab(1200, 700, card_color=(55, 55, 85), flip_on_right=False)

    fc_unguarded, _, _ = mod.crop_psa_pair(front_im, back_im, hs_watermark_guard=False)
    assert fc_unguarded is not None
    assert np.asarray(fc_unguarded).max() > 240

    fc_guarded, bc_guarded, orient = mod.crop_psa_pair(front_im, back_im, hs_watermark_guard=True)
    assert fc_guarded is not None and bc_guarded is not None
    assert orient.startswith("landscape")
    assert min(fc_guarded.size) >= 320
    assert np.asarray(fc_guarded).max() < 160
    corners = mod.extract_corner_crops(fc_guarded, frac=0.22, out_size=320)
    assert np.asarray(corners["bl"]).max() < 160
    assert np.asarray(corners["br"]).max() < 160


# ---------------------------------------------------------------------------
# 7. cc fast-path reuse (no re-cropping)
# ---------------------------------------------------------------------------


def test_cc_fast_path_reuses_six_views_without_recropping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cc_root = tmp_path / "all_sports_psa"
    rel_paths = save_cc_precropped_views(cc_root, "cards/psa9/orig1", color=(15, 120, 180), size=(420, 420))
    view_paths = {k: cc_root / v for k, v in rel_paths.items()}

    # Ensure crop_psa_pair is NEVER called for cc cards!
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("crop_psa_pair must NOT be called for source='cc'")

    monkeypatch.setattr(mod, "crop_psa_pair", boom)

    cand = mod.CardCandidate(
        cid="cc_orig1",
        source="cc",
        psa_cert="55555555",
        grade=9,
        sport="Basketball",
        year=1996,
        item_name="1996 Topps Chrome Kobe Bryant PSA 9",
        front_path=view_paths["front"],
        back_path=view_paths["back"],
        precropped_paths=view_paths,
    )
    cards_dir = tmp_path / "out" / "cards"
    status, rec, card_dir = mod.process_one_card(cand, cards_dir, max_side=1024)
    assert status == "saved"
    assert rec is not None and card_dir is not None

    for k in mod.VIEW_KEYS:
        src_bytes = view_paths[k].read_bytes()
        dst_bytes = (card_dir / f"{k}.jpg").read_bytes()
        assert dst_bytes == src_bytes


def test_a_card_as_narrow_as_a_slab_is_measured_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tobacco card of 1.44 x 2.63 inches. Its stored face was cut once more, down to the middle of the picture."""
    import extract_card_cv_features as measure

    make_synthetic_portrait_slab(432, 789).save(tmp_path / "card.png")
    monkeypatch.setattr(mod, "crop_psa_pair", lambda front, back, **_: (front, back, "cut out"))
    cand = mod.CardCandidate("t206", "rea", "1", 5, "Baseball", 1910, "", *[tmp_path / "card.png"] * 2)
    _, record, _ = mod.process_one_card(cand, tmp_path / "cards")
    assert record is not None
    row = measure._extract_row(record, tmp_path)
    assert row is not None and row["features"]["front_min_dim"] == 432


# ---------------------------------------------------------------------------
# 8. Stratified zero-leakage splits
# ---------------------------------------------------------------------------


def test_write_stratified_splits_zero_leakage_and_stratification(tmp_path: Path) -> None:
    rows: list[dict[str, Any]] = []
    # Create 2 grades x 2 sources x 20 cards = 80 unique cards + 2 duplicate psa_cert rows
    for grade in (4, 9):
        for source in ("fc", "hs"):
            for i in range(20):
                cid = f"{source}_g{grade}_{i:02d}"
                cert = f"CERT_{grade}_{source}_{i:02d}" if source == "fc" else ""
                rows.append(
                    {
                        "id": cid,
                        "source": source,
                        "psa_cert": cert,
                        "grade": grade,
                        "sport": "Baseball",
                        "year": 1980,
                        "item_name": f"Card {cid}",
                        "paths": {k: f"cards/psa{grade}/{cid}/{k}.jpg" for k in mod.VIEW_KEYS},
                    }
                )
    # Inject a duplicate psa_cert with a different id to verify split-level cert dedup
    rows.append({**rows[0], "id": "cc_dup_cert_row", "source": "cc"})

    manifest = tmp_path / "manifest.jsonl"
    write_jsonl(manifest, rows)

    counts = mod.write_stratified_splits(manifest, tmp_path, seed=42)
    assert sum(counts.values()) == 80
    assert counts["train"] == 64
    assert counts["val"] == 8
    assert counts["test"] == 8

    split_rows = {
        name: [json.loads(line) for line in (tmp_path / f"{name}.jsonl").open() if line.strip()]
        for name in ("train", "val", "test")
    }

    # Zero ID overlap and zero non-empty psa_cert overlap across splits
    all_ids = [set(r["id"] for r in split_rows[s]) for s in ("train", "val", "test")]
    assert all_ids[0].isdisjoint(all_ids[1])
    assert all_ids[0].isdisjoint(all_ids[2])
    assert all_ids[1].isdisjoint(all_ids[2])

    all_certs = [
        set(r["psa_cert"] for r in split_rows[s] if r["psa_cert"]) for s in ("train", "val", "test")
    ]
    assert all_certs[0].isdisjoint(all_certs[1])
    assert all_certs[0].isdisjoint(all_certs[2])
    assert all_certs[1].isdisjoint(all_certs[2])

    # Every (grade, source) stratum appears in train, val, AND test
    for split_name in ("train", "val", "test"):
        strata = {(r["grade"], r["source"]) for r in split_rows[split_name]}
        assert strata == {(4, "fc"), (4, "hs"), (9, "fc"), (9, "hs")}


# ---------------------------------------------------------------------------
# 9. Full end-to-end CLI run
# ---------------------------------------------------------------------------


def test_full_cli_end_to_end(tmp_path: Path) -> None:
    ds_root = tmp_path / "datasets"
    out_dir = tmp_path / "v2_out"

    # Populate all 4 sources across grades 5 and 8 (enough per stratum for train/val/test)
    fc_root = ds_root / "fanatics_collect"
    fc_rows = []
    for grade in (5, 8):
        for i in range(4):
            f_rel = f"images/psa{grade}/fc_{grade}_{i}_f.jpg"
            b_rel = f"images/psa{grade}/fc_{grade}_{i}_b.jpg"
            save_slab_pair(fc_root / f_rel, fc_root / b_rel, width=700, height=1200)
            fc_rows.append(
                {
                    "id": f"fc-{grade}-{i}",
                    "psa_cert": f"CERT-FC-{grade}-{i}",
                    "grade": str(grade),
                    "title": f"1990 Upper Deck Baseball #{i} PSA {grade}",
                    "category": "Baseball",
                    "year": 1990,
                    "front": {"path": f_rel, "width": 700, "height": 1200},
                    "back": {"path": b_rel, "width": 700, "height": 1200},
                }
            )
    write_jsonl(fc_root / "manifest.jsonl", fc_rows)

    cc_root = ds_root / "all_sports_psa"
    cc_rows = []
    for i in range(3):
        paths = save_cc_precropped_views(cc_root, f"cards/psa8/cc_{i}", size=(500, 700))
        cc_rows.append(
            {
                "id": f"cc-{i}",
                "psa_cert": f"CERT-CC-8-{i}",
                "grade": 8,
                "sport": "Basketball",
                "year": 1996,
                "item_name": f"1996 Topps Chrome Kobe Bryant #{i} PSA 8",
                "paths": paths,
            }
        )
    # Duplicate cert with fc-8-0 -> MUST be dropped in favor of fc
    dup_paths = save_cc_precropped_views(cc_root, "cards/psa8/cc_dup", size=(500, 700))
    cc_rows.append(
        {
            "id": "cc-dup",
            "psa_cert": "CERT-FC-8-0",
            "grade": 8,
            "sport": "Baseball",
            "year": 1990,
            "item_name": "1990 Upper Deck Baseball #0 PSA 8",
            "paths": dup_paths,
        }
    )
    write_jsonl(cc_root / "manifest.jsonl", cc_rows)

    rea_root = ds_root / "external" / "rea"
    rea_rows = []
    for i in range(3):
        f_rel = f"raw/psa5/rea_{i}/front.jpg"
        b_rel = f"raw/psa5/rea_{i}/back.jpg"
        save_slab_pair(rea_root / f_rel, rea_root / b_rel, width=700, height=1200)
        rea_rows.append(
            {
                "id": f"rea-{i}",
                "grade": 5,
                "title": f"1955 Topps Sandy Koufax #{i} PSA 5",
                "paths": {"front": f_rel, "back": b_rel},
            }
        )
    write_jsonl(rea_root / "manifest.jsonl", rea_rows)

    hs_root = ds_root / "external" / "huggins_and_scott"
    hs_rows = []
    for i in range(4):
        f_rel = f"raw/psa5/hs_{i}/front.jpg"
        b_rel = f"raw/psa5/hs_{i}/back.jpg"
        save_slab_pair(
            hs_root / f_rel,
            hs_root / b_rel,
            width=700,
            height=1200,
            card_color=(30, 70, 120),
            add_hs_watermark=True,
        )
        hs_rows.append(
            {
                "id": f"hs-{i}",
                "grade": 5,
                "title": f"1953 Bowman Mickey Mantle #{i} PSA 5",
                "paths": {"front": f_rel, "back": b_rel},
            }
        )
    write_jsonl(hs_root / "manifest.jsonl", hs_rows)

    cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "build_v2_multisource_dataset.py"),
        "--datasets-root",
        str(ds_root),
        "--out-dir",
        str(out_dir),
        "--max-per-grade",
        "10",
        "--workers",
        "4",
        "--max-side",
        "640",
        "--seed",
        "42",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"CLI failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    manifest_rows = [json.loads(line) for line in (out_dir / "manifest.jsonl").open() if line.strip()]
    # Grade 5: 4 fc + 3 rea + 3 hs (capped at 10); Grade 8: 4 fc + 3 cc (cc-dup dropped) = 7 -> total 17
    assert len(manifest_rows) == 17
    grade_counts = Counter(r["grade"] for r in manifest_rows)
    assert grade_counts == {5: 10, 8: 7}
    assert "cc_cc-dup" not in {r["id"] for r in manifest_rows}

    required_keys = {"id", "source", "psa_cert", "grade", "sport", "year", "item_name", "paths"}
    for r in manifest_rows:
        assert required_keys.issubset(r.keys())
        assert set(r["paths"].keys()) == set(mod.VIEW_KEYS)
        for view, rel_p in r["paths"].items():
            full_p = out_dir / rel_p
            assert full_p.is_file(), f"Missing view file {full_p}"
            with Image.open(full_p) as im:
                if view in ("tl", "tr", "bl", "br"):
                    assert im.size == (320, 320)
                elif r["source"] != "cc":
                    assert max(im.size) <= 640
                if r["source"] == "hs" and view in ("front", "bl", "br"):
                    assert np.asarray(im).max() < 160, f"Watermark leaked in CLI output {full_p}"

    # Verify splits exist, partition all 17 records, and have zero overlap
    split_ids: dict[str, set[str]] = {}
    for split_name in ("train", "val", "test"):
        sp = out_dir / f"{split_name}.jsonl"
        assert sp.is_file()
        s_rows = [json.loads(line) for line in sp.open() if line.strip()]
        split_ids[split_name] = {r["id"] for r in s_rows}

    assert sum(len(v) for v in split_ids.values()) == 17
    assert split_ids["train"].isdisjoint(split_ids["val"])
    assert split_ids["train"].isdisjoint(split_ids["test"])
    assert split_ids["val"].isdisjoint(split_ids["test"])
