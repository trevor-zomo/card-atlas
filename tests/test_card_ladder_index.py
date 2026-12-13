"""Unit and integration tests for scripts/card_ladder_index.py."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import card_ladder_index as cli  # noqa: E402

EXPECTED_PAIR_KEYS = {
    "pair_id",
    "card_key",
    "split",
    "pair_type",
    "grade_delta",
    "ref",
    "target",
}
EXPECTED_SIDE_KEYS = {
    "id",
    "source",
    "grade",
    "title",
    "psa_cert",
    "front_path",
    "back_path",
    "already_cropped",
}


def _write_jsonl(path: Path, rows: list[dict[str, Any] | str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff\xd9")
    return path


# ---------------------------------------------------------------------------
# Identity normalization & brand separation tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected_year", "expected_brand", "expected_num"),
    [
        ("1986 Fleer #57 Michael Jordan PSA 10", "1986", "fleer", "57"),
        ("1986-87 Fleer Basketball #57 Michael Jordan RC PSA 9 MINT", "1986", "fleer", "57"),
        ("1986 Fleer Sticker #8 Michael Jordan PSA 8", "1986", "fleer sticker", "8"),
        ("1996 Topps #138 Kobe Bryant RC PSA 10", "1996", "topps", "138"),
        ("1996-97 Topps Chrome #138 Kobe Bryant RC PSA 9", "1996", "topps chrome", "138"),
        (
            "1996-97 Topps Chrome #138 Kobe Bryant Refractor PSA 9",
            "1996",
            "topps chrome refractor",
            "138",
        ),
        ("1982 Topps Traded #98T Cal Ripken Jr. PSA 10", "1982", "topps traded", "98t"),
        ("1951 Bowman #253 Mickey Mantle PSA 4", "1951", "bowman", "253"),
        ("1933 Goudey #53 Babe Ruth PSA 3 VG", "1933", "goudey", "53"),
        ("1933 Goudey Sport Kings #2 Babe Ruth PSA 5", "1933", "sport kings", "2"),
        ("1933 Sport Kings #2 Babe Ruth PSA 2", "1933", "sport kings", "2"),
        ("1939 Play Ball #92 Ted Williams PSA 4", "1939", "play ball", "92"),
        ("1948-49 Leaf #79 Jackie Robinson PSA 3", "1948", "leaf", "79"),
        ("1989 Upper Deck #1 Ken Griffey Jr. RC PSA 10", "1989", "upper deck", "1"),
        ("1989 Upper Deck #01 Ken Griffey Jr. PSA EX 5", "1989", "upper deck", "1"),
        ("1984 Donruss #248 Don Mattingly PSA 9", "1984", "donruss", "248"),
        ("1989 Score #257 Barry Sanders RC PSA 10", "1989", "score", "257"),
        ("1951 Parkhurst #66 Gordie Howe PSA 6", "1951", "parkhurst", "66"),
        ("1979-80 O-Pee-Chee #18 Wayne Gretzky RC PSA 8", "1979", "o-pee-chee", "18"),
        ("1979 Topps #18 Wayne Gretzky PSA 8", "1979", "topps", "18"),
        ("1964 Philadelphia #30 Jim Brown PSA 7", "1964", "philadelphia", "30"),
        ("1954 Red Heart Stan Musial PSA 6", "1954", "red heart", ""),
        ("1909-11 T206 White Border Ty Cobb Piedmont PSA 4", "1909-11", "t206", ""),
        ("1911 T205 Gold Border Ty Cobb PSA 3", "1911", "t205", ""),
        ("1921 E121 American Caramel Babe Ruth PSA 2", "1921", "e121", ""),
        ("1914 Cracker Jack #30 Ty Cobb PSA 2", "1914", "cracker jack", "30"),
        ("1935 Diamond Stars #1 Lefty Grove PSA 5", "1935", "diamond stars", "1"),
        ("2018-19 Panini Prizm #280 Luka Doncic PSA 10", "2018", "prizm", "280"),
        ("2018 Prizm #280 Luka Doncic Silver Prizm PSA 9", "2018", "prizm silver", "280"),
        ("2018 Panini Select #1 Luka Doncic PSA 10", "2018", "select", "1"),
        ("2018-19 Panini Donruss Optic #177 Luka Doncic PSA 10", "2018", "optic", "177"),
        ("2018 Optic #177 Luka Doncic Holo PSA 9", "2018", "optic holo", "177"),
        ("1993 Topps Finest #199 Nolan Ryan PSA 10", "1993", "finest", "199"),
        ("1989-90 NBA Hoops #21 Michael Jordan PSA 9", "1989", "hoops", "21"),
        ("1990-91 SkyBox #41 Michael Jordan PSA 10", "1990", "skybox", "41"),
        ("2020 Panini #10 Justin Herbert PSA 10", "2020", "panini", "10"),
    ],
)
def test_parse_card_identity_brands_and_numbers(
    title: str,
    expected_year: str,
    expected_brand: str,
    expected_num: str,
) -> None:
    parsed = cli.parse_card_identity(title)
    assert parsed is not None
    year, brand, num, tokens, _ = parsed
    assert year == expected_year
    assert brand == expected_brand
    assert num == expected_num
    assert len(tokens) >= 1


def test_parse_tricky_titles_no_false_brand_or_card_num() -> None:
    # "PSA EX 5" must NOT trigger Skybox E-X
    p1 = cli.parse_card_identity("1980 Topps #482 Rickey Henderson PSA EX 5")
    assert p1 is not None
    assert p1[:3] == ("1980", "topps", "482")

    # "Finest Known" must NOT misclassify 1952 Topps as Topps Finest
    p2 = cli.parse_card_identity("1952 Topps #311 Mickey Mantle Finest Known PSA 8")
    assert p2 is not None
    assert p2[:3] == ("1952", "topps", "311")

    # "Philadelphia Phillies" team name must NOT override Topps brand
    p3 = cli.parse_card_identity("1980 Topps #270 Mike Schmidt Philadelphia Phillies PSA 9")
    assert p3 is not None
    assert p3[:3] == ("1980", "topps", "270")

    # "#1 Draft Pick" and serial "#12/99" must NOT hijack real card number
    p4 = cli.parse_card_identity("2003 Topps #1 Draft Pick #221 LeBron James #12/99 PSA 10")
    assert p4 is not None
    assert p4[:3] == ("2003", "topps", "221")

    # Player surnames that look like card words must be preserved in tokens
    for title, expected_token in [
        ("1909-11 T206 Cy Young Portrait Piedmont PSA 4", "young"),
        ("1998 Topps Chrome #35 Ryan Leaf RC PSA 9", "leaf"),
        ("2008 Topps Allen & Ginter #100 Ray Allen PSA 9", "allen"),
        ("1976 Topps #220 Jack Lambert RC PSA 8", "jack"),
        ("1986 Topps #275 Reggie White RC PSA 9", "white"),
        ("1992 Upper Deck #1 Shaquille O'Neal PSA 10", "oneal"),
    ]:
        parsed = cli.parse_card_identity(title)
        assert parsed is not None
        assert expected_token in parsed[3], f"{expected_token!r} missing from {parsed[3]} ({title})"


def test_grade_normalization_whole_and_half() -> None:
    assert cli.normalize_grade(1) == 1
    assert cli.normalize_grade("10") == 10
    assert cli.normalize_grade("8.0") == 8
    assert isinstance(cli.normalize_grade("8.0"), int)
    assert cli.normalize_grade("1.5", include_half=False) is None
    assert cli.normalize_grade("1.5", include_half=True) == 1.5
    assert cli.normalize_grade("8.5", include_half=True) == 8.5
    assert cli.normalize_grade("0") is None
    assert cli.normalize_grade("11") is None
    assert cli.normalize_grade("Authentic") is None
    assert cli.normalize_grade(None) is None


# ---------------------------------------------------------------------------
# Player / subject collision prevention tests
# ---------------------------------------------------------------------------


def test_same_year_brand_num_different_players_never_collide() -> None:
    records = [
        cli.CardRecord(
            id="mj_10",
            source="cc",
            grade=10,
            title="1986 Fleer #57 Michael Jordan Chicago Bulls PSA 10",
            psa_cert="1001",
            front_path="/abs/mj10.jpg",
            back_path="/abs/mj10_b.jpg",
            already_cropped=True,
            front_pixels=2000 * 3000,
        ),
        cli.CardRecord(
            id="mj_2",
            source="rea",
            grade=2,
            title="1986-87 Fleer #57 Michael Jordan PSA 2",
            psa_cert="",
            front_path="/abs/mj2.jpg",
            back_path="/abs/mj2_b.jpg",
            already_cropped=False,
            front_pixels=1500 * 2200,
        ),
        # Different sport / player sharing (1986, fleer, #57) AND even sharing city "Chicago"
        cli.CardRecord(
            id="rs_9",
            source="cc",
            grade=9,
            title="1986 Fleer #57 Ryne Sandberg Chicago Cubs PSA 9",
            psa_cert="2001",
            front_path="/abs/rs9.jpg",
            back_path="/abs/rs9_b.jpg",
            already_cropped=True,
            front_pixels=2000 * 3000,
        ),
        cli.CardRecord(
            id="rs_4",
            source="hs",
            grade=4,
            title="1986 Fleer #57 Ryne Sandberg PSA 4",
            psa_cert="",
            front_path="/abs/rs4.jpg",
            back_path="/abs/rs4_b.jpg",
            already_cropped=False,
            front_pixels=1200 * 1800,
        ),
    ]

    ladders, pairs, _ = cli.build_ladders_and_pairs(records)
    assert len(ladders) == 2
    assert len({ld["card_key"] for ld in ladders}) == 2
    assert len(pairs) == 2

    for pair in pairs:
        ref_t = pair["ref"]["title"].lower()
        tgt_t = pair["target"]["title"].lower()
        assert ("jordan" in ref_t and "jordan" in tgt_t) or (
            "sandberg" in ref_t and "sandberg" in tgt_t
        )


def test_distinct_subsets_never_collide() -> None:
    records = [
        cli.CardRecord("a10", "cc", 10, "1996 Topps #138 Kobe Bryant PSA 10", "1", "/a10.jpg", None, True, 1000),
        cli.CardRecord("a5", "rea", 5, "1996 Topps #138 Kobe Bryant PSA 5", "", "/a5.jpg", None, False, 1000),
        cli.CardRecord("c10", "cc", 10, "1996 Topps Chrome #138 Kobe Bryant PSA 10", "2", "/c10.jpg", None, True, 1000),
        cli.CardRecord("c6", "fc", 6, "1996-97 Topps Chrome #138 Kobe Bryant PSA 6", "3", "/c6.jpg", None, False, 1000),
        cli.CardRecord(
            "r9", "cc", 9, "1996 Topps Chrome #138 Kobe Bryant Refractor PSA 9", "4", "/r9.jpg", None, True, 1000
        ),
    ]
    ladders, pairs, _ = cli.build_ladders_and_pairs(records)
    keys = {ld["card_key"] for ld in ladders}
    assert keys == {"1996 topps #138", "1996 topps chrome #138"}
    assert len(pairs) == 2
    for p in pairs:
        if p["card_key"] == "1996 topps #138":
            assert "chrome" not in p["ref"]["title"].lower()
            assert "chrome" not in p["target"]["title"].lower()
        else:
            assert "chrome" in p["ref"]["title"].lower()
            assert "refractor" not in p["ref"]["title"].lower()


def test_player_name_variants_still_match() -> None:
    records = [
        cli.CardRecord("h9", "cc", 9, "1972 Topps #299 Hank Aaron PSA 9", "10", "/h9.jpg", None, True, 2000),
        cli.CardRecord("h3", "rea", 3, "1972 Topps #299 Henry Aaron PSA 3", "", "/h3.jpg", None, False, 1500),
    ]
    ladders, pairs, _ = cli.build_ladders_and_pairs(records)
    assert len(ladders) == 1
    assert ladders[0]["card_key"] == "1972 topps #299"
    assert len(pairs) == 1
    assert pairs[0]["grade_delta"] == 6


def test_unnumbered_vintage_sets_group_by_player_without_collision() -> None:
    records = [
        cli.CardRecord("cobb6", "rea", 6, "1909-11 T206 Ty Cobb Piedmont PSA 6", "", "/c6.jpg", None, False, 1500),
        cli.CardRecord("cobb1", "hs", 1, "1909-11 T206 Ty Cobb Sweet Caporal PSA 1", "", "/c1.jpg", None, False, 1500),
        cli.CardRecord("wag4", "rea", 4, "1909-11 T206 Honus Wagner Piedmont PSA 4", "", "/w4.jpg", None, False, 1500),
        cli.CardRecord("wag1", "hs", 1, "1909-11 T206 Honus Wagner PSA 1", "", "/w1.jpg", None, False, 1500),
    ]
    ladders, pairs, _ = cli.build_ladders_and_pairs(records)
    assert len(ladders) == 2
    assert len(pairs) == 2
    for p in pairs:
        rt = p["ref"]["title"].lower()
        tt = p["target"]["title"].lower()
        assert ("cobb" in rt and "cobb" in tt) or ("wagner" in rt and "wagner" in tt)


def test_missing_back_file_sets_back_path_none(tmp_path: Path) -> None:
    root = tmp_path / "datasets"
    rea_dir = root / "external/rea"
    _touch(rea_dir / "raw/psa9/a/front.jpg")
    _touch(rea_dir / "raw/psa2/b/front.jpg")
    # Deliberately omit raw/psa9/a/back.jpg on disk
    _write_jsonl(
        rea_dir / "manifest.jsonl",
        [
            {
                "id": "a",
                "grade": 9,
                "title": "1952 Topps #311 Mickey Mantle PSA 9",
                "front_size": [1500, 2200],
                "paths": {"front": "raw/psa9/a/front.jpg", "back": "raw/psa9/a/back.jpg"},
            },
            {
                "id": "b",
                "grade": 2,
                "title": "1952 Topps #311 Mickey Mantle PSA 2",
                "front_size": [1500, 2200],
                "paths": {"front": "raw/psa2/b/front.jpg"},
            },
        ],
    )
    out_dir = tmp_path / "out"
    cli.run_pipeline(datasets_root=root, out_dir=out_dir, allow_missing_files=False)
    pairs = [
        json.loads(line)
        for line in (out_dir / "comparison_pairs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(pairs) == 1
    assert pairs[0]["ref"]["back_path"] is None
    assert pairs[0]["target"]["back_path"] is None


# ---------------------------------------------------------------------------
# Deduplication tests
# ---------------------------------------------------------------------------


def test_deduplicate_by_psa_cert_prefers_resolution_then_back() -> None:
    # Same cert across cc & fc: higher resolution wins
    c_low = cli.CardRecord(
        "c1", "cc", 9, "1986 Fleer #57 Michael Jordan", "01234567", "/a.jpg", "/ab.jpg", True, 1000 * 1500
    )
    c_high = cli.CardRecord(
        "f1", "fc", 9, "1986 Fleer #57 Michael Jordan", "1234567", "/b.jpg", None, False, 2000 * 3000
    )

    # Same cert & same resolution: front+back wins over front-only
    c_noback = cli.CardRecord(
        "f2", "fc", 7, "1986 Fleer #57 Michael Jordan", "9999999", "/c.jpg", None, False, 1500 * 2000
    )
    c_withback = cli.CardRecord(
        "c2", "cc", 7, "1986 Fleer #57 Michael Jordan", "9999999", "/d.jpg", "/db.jpg", True, 1500 * 2000
    )

    # Certless cards from auction houses must NOT be deduped against each other
    c_nocert1 = cli.CardRecord("r1", "rea", 4, "1986 Fleer #57 Michael Jordan", "", "/e.jpg", None, False, 1200 * 1600)
    c_nocert2 = cli.CardRecord("r2", "hs", 4, "1986 Fleer #57 Michael Jordan", "", "/f.jpg", None, False, 1200 * 1600)

    deduped, stats = cli.deduplicate_records([c_low, c_high, c_noback, c_withback, c_nocert1, c_nocert2])
    assert stats["duplicate_certs_removed"] == 2
    assert stats["records_after_dedup"] == 4
    kept_ids = {c.id for c in deduped}
    assert kept_ids == {"f1", "c2", "r1", "r2"}


# ---------------------------------------------------------------------------
# Anchor selection, vs_anchor + step pairs, caps, and splits
# ---------------------------------------------------------------------------


def test_anchor_selection_and_pair_generation_with_steps_and_caps() -> None:
    records: list[cli.CardRecord] = []
    # Build a rich ladder for 1952 Topps #311 Mickey Mantle across grades 1..10
    # Two grade-10 candidates to verify anchor selection prefers higher res then back
    records.append(
        cli.CardRecord("m10_low", "cs", 10, "1952 Topps #311 Mickey Mantle", "", "/m10l.jpg", None, False, 800 * 1200)
    )
    records.append(
        cli.CardRecord(
            "m10_best",
            "cc",
            10,
            "1952 Topps #311 Mickey Mantle",
            "50001",
            "/m10b.jpg",
            "/m10b_back.jpg",
            True,
            2400 * 3600,
        )
    )
    records.append(
        cli.CardRecord(
            "m10_noback", "fc", 10, "1952 Topps #311 Mickey Mantle", "50002", "/m10n.jpg", None, False, 2400 * 3600
        )
    )
    for g in range(1, 10):
        for k in range(4):
            records.append(
                cli.CardRecord(
                    id=f"m{g}_{k}",
                    source="rea",
                    grade=g,
                    title="1952 Topps #311 Mickey Mantle",
                    psa_cert="",
                    front_path=f"/m{g}_{k}.jpg",
                    back_path=f"/m{g}_{k}_b.jpg" if k == 0 else None,
                    already_cropped=False,
                    front_pixels=(1000 + k * 200) * 1500,
                )
            )

    ladders, pairs, _ = cli.build_ladders_and_pairs(
        records,
        min_grades=2,
        min_span=1,
        max_per_grade=3,
        max_pairs_per_card=24,
    )
    assert len(ladders) == 1
    ld = ladders[0]
    assert ld["card_key"] == "1952 topps #311"
    assert ld["anchor"]["id"] == "m10_best"
    assert ld["grade_span"] == 9
    assert ld["num_grades"] == 10
    assert len(pairs) == 24

    vs_anchor = [p for p in pairs if p["pair_type"] == "vs_anchor"]
    step = [p for p in pairs if p["pair_type"] == "step"]
    assert len(vs_anchor) > 0
    assert len(step) > 0

    # Every lower grade 1..9 must be covered by at least one vs_anchor pair
    covered_lower = {p["target"]["grade"] for p in vs_anchor}
    assert covered_lower == set(range(1, 10))
    assert all(p["ref"]["id"] == "m10_best" for p in vs_anchor)

    # Every step pair must be non-anchor with delta in [2, 4]
    for p in step:
        assert p["ref"]["id"] != "m10_best"
        assert p["target"]["id"] != "m10_best"
        assert 2 <= p["grade_delta"] <= 4
        assert p["ref"]["grade"] - p["target"]["grade"] == p["grade_delta"]

    # Every pair has unique sanitized pair_id and exact required keys
    pair_ids = [p["pair_id"] for p in pairs]
    assert len(pair_ids) == len(set(pair_ids))
    for p in pairs:
        assert set(p.keys()) == EXPECTED_PAIR_KEYS
        assert set(p["ref"].keys()) == EXPECTED_SIDE_KEYS
        assert set(p["target"].keys()) == EXPECTED_SIDE_KEYS
        assert re.fullmatch(r"[a-z0-9_-]+", p["pair_id"])


def test_deterministic_leak_free_splits() -> None:
    keys = [f"1986 fleer #{i}" for i in range(1, 1001)]
    first = [cli.assign_split(k) for k in keys]
    second = [cli.assign_split(k) for k in keys]
    assert first == second

    counts = Counter(first)
    assert set(counts.keys()) == {"train", "val", "test"}
    # With 1000 keys, expected counts are ~800 / ~100 / ~100
    assert 750 <= counts["train"] <= 850
    assert 65 <= counts["val"] <= 135
    assert 65 <= counts["test"] <= 135


# ---------------------------------------------------------------------------
# Multi-source manifest loading & end-to-end CLI tests
# ---------------------------------------------------------------------------


def _build_synthetic_datasets(root: Path, *, create_files: bool = True) -> None:
    # 1. all_sports_psa (source="cc", already_cropped=True)
    cc_dir = root / "all_sports_psa"
    if create_files:
        _touch(cc_dir / "cards/psa10/cc_mj10/front.jpg")
        _touch(cc_dir / "cards/psa10/cc_mj10/back.jpg")
        _touch(cc_dir / "cards/psa9/cc_kb9/front.jpg")
        _touch(cc_dir / "cards/psa9/cc_kb9/back.jpg")
    _write_jsonl(
        cc_dir / "manifest.jsonl",
        [
            {
                "id": "cc_mj10",
                "psa_cert": "88001122",
                "grade": 10,
                "item_name": "1986 Fleer #57 Michael Jordan RC PSA 10",
                "orig_front_size": [2000, 3000],
                "paths": {
                    "front": "cards/psa10/cc_mj10/front.jpg",
                    "back": "cards/psa10/cc_mj10/back.jpg",
                },
            },
            # Exact duplicate psa_cert with lower resolution than fc row below -> fc should win
            {
                "id": "cc_kb9",
                "psa_cert": "77001122",
                "grade": 9,
                "item_name": "1996 Topps Chrome #138 Kobe Bryant RC PSA 9",
                "orig_front_size": [600, 900],
                "paths": {
                    "front": "cards/psa9/cc_kb9/front.jpg",
                    "back": "cards/psa9/cc_kb9/back.jpg",
                },
            },
            # Missing front file on disk (even when create_files=True)
            {
                "id": "cc_missing",
                "psa_cert": "66001122",
                "grade": 8,
                "item_name": "1986 Fleer #57 Michael Jordan PSA 8",
                "orig_front_size": [1500, 2200],
                "paths": {
                    "front": "cards/psa8/cc_missing/front.jpg",
                    "back": "cards/psa8/cc_missing/back.jpg",
                },
            },
            # Malformed JSON line (must be gracefully skipped)
            "{not valid json",
        ],
    )

    # 2. external/rea (source="rea", already_cropped=False)
    rea_dir = root / "external/rea"
    if create_files:
        _touch(rea_dir / "raw/psa1/rea_mj1/front.jpg")
        _touch(rea_dir / "raw/psa1/rea_mj1/back.jpg")
        _touch(rea_dir / "raw/psa5/rea_mj5/front.jpg")
        _touch(rea_dir / "raw/psa5/rea_mj5/back.jpg")
    _write_jsonl(
        rea_dir / "manifest.jsonl",
        [
            {
                "id": "rea_mj1",
                "grade": 1,
                "title": "1986-87 Fleer Basketball #57 Michael Jordan PSA POOR 1",
                "front_size": [1800, 2600],
                "paths": {
                    "front": "raw/psa1/rea_mj1/front.jpg",
                    "back": "raw/psa1/rea_mj1/back.jpg",
                },
            },
            {
                "id": "rea_mj5",
                "grade": 5,
                "title": "1986 Fleer #57 Michael Jordan PSA EX 5",
                "front_size": [1700, 2500],
                "paths": {
                    "front": "raw/psa5/rea_mj5/front.jpg",
                    "back": "raw/psa5/rea_mj5/back.jpg",
                },
            },
        ],
    )

    # 3. external/huggins_and_scott (source="hs", already_cropped=False)
    hs_dir = root / "external/huggins_and_scott"
    if create_files:
        _touch(hs_dir / "raw/psa3/hs_mj3/front.jpg")
        _touch(hs_dir / "raw/psa3/hs_mj3/back.jpg")
    _write_jsonl(
        hs_dir / "manifest.jsonl",
        [
            {
                "id": "hs_mj3",
                "grade": 3,
                "title": "1986 Fleer #57 Michael Jordan PSA VG 3",
                "front_size": [1600, 2400],
                "paths": {
                    "front": "raw/psa3/hs_mj3/front.jpg",
                    "back": "raw/psa3/hs_mj3/back.jpg",
                },
            },
        ],
    )

    # 4. external/clean_sweep (source="cs", already_cropped=False, no back)
    cs_dir = root / "external/clean_sweep"
    if create_files:
        _touch(cs_dir / "raw/psa7/cs_mj7/front.jpg")
    _write_jsonl(
        cs_dir / "manifest.jsonl",
        [
            {
                "id": "cs_mj7",
                "grade": 7,
                "title": "1986 Fleer #57 Michael Jordan PSA NM 7",
                "front_size": [1400, 2100],
                "paths": {
                    "front": "raw/psa7/cs_mj7/front.jpg",
                },
            },
        ],
    )

    # 5. fanatics_collect (source="fc", already_cropped=False, string grades incl. half)
    fc_dir = root / "fanatics_collect"
    if create_files:
        _touch(fc_dir / "images/psa9/77001122_front.jpg")
        _touch(fc_dir / "images/psa9/77001122_back.jpg")
        _touch(fc_dir / "images/psa5/77005555_front.jpg")
        _touch(fc_dir / "images/psa1_5/77001555_front.jpg")
    _write_jsonl(
        fc_dir / "manifest.jsonl",
        [
            {
                "id": "fc_kb9",
                "psa_cert": "77001122",
                "grade": "9",
                "title": "1996-97 Topps Chrome Kobe Bryant #138 RC PSA 9",
                "front": {"path": "images/psa9/77001122_front.jpg", "width": 2200, "height": 3200},
                "back": {"path": "images/psa9/77001122_back.jpg", "width": 2200, "height": 3200},
            },
            {
                "id": "fc_kb5",
                "psa_cert": "77005555",
                "grade": "5",
                "title": "1996 Topps Chrome #138 Kobe Bryant PSA 5",
                "front": {"path": "images/psa5/77005555_front.jpg", "width": 2000, "height": 3000},
                "back": None,
            },
            {
                "id": "fc_kb1_5",
                "psa_cert": "77001555",
                "grade": "1.5",
                "title": "1996 Topps Chrome #138 Kobe Bryant PSA 1.5",
                "front": {"path": "images/psa1_5/77001555_front.jpg", "width": 2000, "height": 3000},
                "back": None,
            },
        ],
    )


def test_end_to_end_all_five_sources_and_schema(tmp_path: Path) -> None:
    datasets_root = tmp_path / "datasets"
    out_dir = tmp_path / "out"
    _build_synthetic_datasets(datasets_root, create_files=True)

    rc = cli.main(
        [
            "--datasets-root",
            str(datasets_root),
            "--out-dir",
            str(out_dir),
            "--min-grades",
            "2",
            "--min-span",
            "1",
        ]
    )
    assert rc == 0

    index_path = out_dir / "ladder_index.json"
    pairs_path = out_dir / "comparison_pairs.jsonl"
    assert index_path.is_file()
    assert pairs_path.is_file()

    index = json.loads(index_path.read_text(encoding="utf-8"))
    summary = index["summary"]
    ladders = index["ladders"]

    assert summary["sources_scanned"] == ["cc", "rea", "hs", "cs", "fc"]
    assert summary["duplicate_certs_removed"] == 1
    assert summary["load_skips"]["missing_front_file"] == 1
    assert summary["load_skips"]["invalid_or_half_grade"] == 1
    assert summary["load_skips"]["malformed_json"] == 1

    # Widest ladder first: 1986 fleer #57 (span 9: 1,3,5,7,10) before 1996 topps chrome #138 (span 4: 5,9)
    assert [ld["card_key"] for ld in ladders] == ["1986 fleer #57", "1996 topps chrome #138"]

    mj_ladder, kb_ladder = ladders
    assert mj_ladder["grades"] == [1, 3, 5, 7, 10]
    assert mj_ladder["anchor"]["source"] == "cc"
    assert mj_ladder["anchor"]["already_cropped"] is True

    # For Kobe #138, fc_kb9 beat cc_kb9 on resolution during psa_cert dedup
    assert kb_ladder["grades"] == [5, 9]
    assert kb_ladder["anchor"]["id"] == "fc_kb9"
    assert kb_ladder["anchor"]["source"] == "fc"
    assert kb_ladder["anchor"]["already_cropped"] is False

    pairs = [json.loads(line) for line in pairs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(pairs) > 0

    for p in pairs:
        assert set(p.keys()) == EXPECTED_PAIR_KEYS
        assert set(p["ref"].keys()) == EXPECTED_SIDE_KEYS
        assert set(p["target"].keys()) == EXPECTED_SIDE_KEYS
        assert Path(p["ref"]["front_path"]).is_absolute()
        assert Path(p["target"]["front_path"]).is_absolute()
        assert Path(p["ref"]["front_path"]).is_file()
        assert Path(p["target"]["front_path"]).is_file()
        if p["target"]["source"] == "cs":
            assert p["target"]["back_path"] is None
            assert p["target"]["already_cropped"] is False
        if p["ref"]["source"] == "cc":
            assert p["ref"]["already_cropped"] is True
        else:
            assert p["ref"]["already_cropped"] is False

    # Check that MJ ladder emitted both vs_anchor (10 vs 1,3,5,7) and step pairs (7v5, 7v3, 5v3, 5v1, 3v1)
    mj_pairs = [p for p in pairs if p["card_key"] == "1986 fleer #57"]
    mj_vs = [p for p in mj_pairs if p["pair_type"] == "vs_anchor"]
    mj_step = [p for p in mj_pairs if p["pair_type"] == "step"]
    assert {p["target"]["grade"] for p in mj_vs} == {1, 3, 5, 7}
    assert len(mj_step) == 5
    assert all(2 <= p["grade_delta"] <= 4 for p in mj_step)

    # All pairs for the same card_key share the exact same split
    for key in {"1986 fleer #57", "1996 topps chrome #138"}:
        splits = {p["split"] for p in pairs if p["card_key"] == key}
        assert len(splits) == 1
        assert next(iter(splits)) == cli.assign_split(key)


def test_include_half_allow_missing_files_and_top_ladders(tmp_path: Path) -> None:
    datasets_root = tmp_path / "datasets"
    out_dir = tmp_path / "out"
    # Do NOT create image files on disk
    _build_synthetic_datasets(datasets_root, create_files=False)

    # Without --allow-missing-files, 0 records load
    summary_empty = cli.run_pipeline(
        datasets_root=datasets_root,
        out_dir=out_dir / "strict",
        allow_missing_files=False,
    )
    assert summary_empty["total_records_loaded"] == 0
    assert summary_empty["total_ladders"] == 0
    assert (out_dir / "strict/comparison_pairs.jsonl").read_text(encoding="utf-8") == ""

    # With --allow-missing-files and --include-half
    rc = cli.main(
        [
            "--datasets-root",
            str(datasets_root),
            "--out-dir",
            str(out_dir / "half"),
            "--include-half",
            "--allow-missing-files",
        ]
    )
    assert rc == 0
    index_half = json.loads((out_dir / "half/ladder_index.json").read_text(encoding="utf-8"))
    by_key = {ld["card_key"]: ld for ld in index_half["ladders"]}
    assert 1.5 in by_key["1996 topps chrome #138"]["grades"]
    assert by_key["1996 topps chrome #138"]["grade_span"] == 7.5
    # cc_missing (grade 8) is now included in MJ ladder
    assert 8 in by_key["1986 fleer #57"]["grades"]

    # With --top-ladders 1, only the widest ladder (1986 fleer #57, span 9) is kept
    rc2 = cli.main(
        [
            "--datasets-root",
            str(datasets_root),
            "--out-dir",
            str(out_dir / "top1"),
            "--include-half",
            "--allow-missing-files",
            "--top-ladders",
            "1",
        ]
    )
    assert rc2 == 0
    index_top1 = json.loads((out_dir / "top1/ladder_index.json").read_text(encoding="utf-8"))
    assert [ld["card_key"] for ld in index_top1["ladders"]] == ["1986 fleer #57"]


def test_min_grades_and_min_span_filters(tmp_path: Path) -> None:
    datasets_root = tmp_path / "datasets"
    out_dir = tmp_path / "out"
    _build_synthetic_datasets(datasets_root, create_files=True)

    # Require >= 3 distinct grades and span >= 6 -> only MJ ladder qualifies (5 grades, span 9)
    summary = cli.run_pipeline(
        datasets_root=datasets_root,
        out_dir=out_dir,
        min_grades=3,
        min_span=6,
    )
    assert summary["total_ladders"] == 1
    index = json.loads((out_dir / "ladder_index.json").read_text(encoding="utf-8"))
    assert index["ladders"][0]["card_key"] == "1986 fleer #57"


def test_cli_subprocess_pure_stdlib(tmp_path: Path) -> None:
    datasets_root = tmp_path / "datasets"
    out_dir = tmp_path / "out"
    _build_synthetic_datasets(datasets_root, create_files=True)

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "card_ladder_index.py"),
            "--datasets-root",
            str(datasets_root),
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[card_ladder_index]" in proc.stdout
    assert (out_dir / "ladder_index.json").is_file()
    assert (out_dir / "comparison_pairs.jsonl").is_file()


# ---------------------------------------------------------------------------
# PSA qualifier rejection & unwatermarked anchor selection tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        # Slashed qualifiers (including exact live-pilot regression)
        "1955 Topps #164 Roberto Clemente RC PSA 9 O/C",
        "1955 Topps #164 Roberto Clemente RC PSA 9 (O/C)",
        "1955 Topps #164 Roberto Clemente RC PSA 9 o/c",
        "1955 Topps #164 Roberto Clemente PSA 8 M/K",
        "1955 Topps #164 Roberto Clemente PSA 7 S/T",
        "1955 Topps #164 Roberto Clemente PSA 8 P/D",
        "1955 Topps #164 Roberto Clemente PSA 8 O/F",
        "1955 Topps #164 Roberto Clemente PSA 8 M/C",
        # Standard parenthesized qualifiers
        "1955 Topps #164 Roberto Clemente PSA 9 (OC)",
        "1955 Topps #164 Roberto Clemente PSA 8 (MK)",
        "1955 Topps #164 Roberto Clemente PSA 7 (ST)",
        "1955 Topps #164 Roberto Clemente PSA 8 (PD)",
        "1955 Topps #164 Roberto Clemente PSA 8 (OF)",
        "1955 Topps #164 Roberto Clemente PSA 8 (MC)",
        "1955 Topps #164 Roberto Clemente PSA 8 (Q)",
        # Plain qualifiers attached to PSA grades
        "1955 Topps #164 Roberto Clemente PSA 9 OC",
        "1955 Topps #164 Roberto Clemente PSA 9OC",
        "1955 Topps #164 Roberto Clemente PSA 8 MK",
        "1955 Topps #164 Roberto Clemente PSA 7 ST",
        "1955 Topps #164 Roberto Clemente PSA 9 PD",
        "1955 Topps #164 Roberto Clemente PSA 8 OF",
        "1955 Topps #164 Roberto Clemente PSA 8 MC",
        "1955 Topps #164 Roberto Clemente PSA NM-MT 8 OC",
        "1955 Topps #164 Roberto Clemente PSA 9 MINT OC",
        "1955 Topps #164 Roberto Clemente PSA 8.5 OC",
        # Authentic / altered / trimmed
        "1952 Topps #311 Mickey Mantle PSA AUTH",
        "1952 Topps #311 Mickey Mantle PSA AUTHENTIC",
        "1952 Topps #311 Mickey Mantle PSA Authentic Altered",
        "1952 Topps #311 Mickey Mantle ALTERED",
        "1952 Topps #311 Mickey Mantle TRIMMED",
        "2003-04 Upper Deck SP Authentic #148 LeBron James PSA Authentic",
    ],
)
def test_has_psa_qualifier_rejects_slashed_and_standard_forms(title: str) -> None:
    assert cli.has_psa_qualifier(title) is True


@pytest.mark.parametrize(
    "title",
    [
        "1955 Topps #164 Roberto Clemente RC PSA 9",
        "2003-04 Upper Deck SP Authentic #148 LeBron James PSA 10",
        "1986-87 Fleer Basketball #57 Michael Jordan RC PSA 9 MINT",
        "1933 Goudey #53 Babe Ruth Hall of Fame PSA 5",
        "1986 Topps #161 Jerry Rice QB PSA 9",
        "1980 Topps #482 Rickey Henderson PSA EX 5",
    ],
)
def test_has_psa_qualifier_allows_clean_titles(title: str) -> None:
    assert cli.has_psa_qualifier(title) is False


def test_ingestion_rejects_psa_qualifiers_and_tracks_skips(tmp_path: Path) -> None:
    root = tmp_path / "datasets"
    cc_dir = root / "all_sports_psa"
    rea_dir = root / "external/rea"

    _touch(cc_dir / "cards/psa9/clemente_oc/front.jpg")
    _touch(cc_dir / "cards/psa8/clemente_8/front.jpg")
    _touch(rea_dir / "raw/psa9/clemente_mk/front.jpg")
    _touch(rea_dir / "raw/psa9/clemente_trimmed/front.jpg")
    _touch(rea_dir / "raw/psa4/clemente_4/front.jpg")

    _write_jsonl(
        cc_dir / "manifest.jsonl",
        [
            {
                "id": "clemente_oc",
                "psa_cert": "11111111",
                "grade": 9,
                "item_name": "1955 Topps #164 Roberto Clemente RC PSA 9 O/C",
                "orig_front_size": [2000, 3000],
                "paths": {"front": "cards/psa9/clemente_oc/front.jpg"},
            },
            {
                "id": "clemente_8",
                "psa_cert": "22222222",
                "grade": 8,
                "item_name": "1955 Topps #164 Roberto Clemente RC PSA 8",
                "orig_front_size": [2000, 3000],
                "paths": {"front": "cards/psa8/clemente_8/front.jpg"},
            },
        ],
    )
    _write_jsonl(
        rea_dir / "manifest.jsonl",
        [
            {
                "id": "clemente_mk",
                "grade": 9,
                "title": "1955 Topps #164 Roberto Clemente RC PSA 9 (MK)",
                "front_size": [1800, 2600],
                "paths": {"front": "raw/psa9/clemente_mk/front.jpg"},
            },
            {
                "id": "clemente_trimmed",
                "grade": 9,
                "title": "1955 Topps #164 Roberto Clemente RC TRIMMED PSA 9",
                "front_size": [1800, 2600],
                "paths": {"front": "raw/psa9/clemente_trimmed/front.jpg"},
            },
            {
                "id": "clemente_4",
                "grade": 4,
                "title": "1955 Topps #164 Roberto Clemente RC PSA 4",
                "front_size": [1800, 2600],
                "paths": {"front": "raw/psa4/clemente_4/front.jpg"},
            },
        ],
    )

    out_dir = tmp_path / "out"
    summary = cli.run_pipeline(datasets_root=root, out_dir=out_dir, allow_missing_files=False)
    assert summary["load_skips"]["psa_qualifier"] == 3
    assert summary["total_records_loaded"] == 2
    assert summary["total_ladders"] == 1

    index = json.loads((out_dir / "ladder_index.json").read_text(encoding="utf-8"))
    ld = index["ladders"][0]
    assert ld["card_key"] == "1955 topps #164"
    assert ld["grades"] == [4, 8]
    assert ld["anchor"]["id"] == "clemente_8"


def test_anchor_prefers_unwatermarked_over_hs_at_same_grade() -> None:
    # hs has much higher resolution and a back scan, yet unwatermarked cs at same grade must win
    hs9 = cli.CardRecord(
        "hs_9", "hs", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/hs9.jpg", "/hs9_b.jpg", False, 4000 * 6000
    )
    cs9 = cli.CardRecord(
        "cs_9", "cs", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/cs9.jpg", None, False, 1000 * 1500
    )
    rea4 = cli.CardRecord(
        "rea_4", "rea", 4, "1955 Topps #164 Roberto Clemente PSA 4", "", "/rea4.jpg", None, False, 1500 * 2200
    )

    ladders, pairs, _ = cli.build_ladders_and_pairs([hs9, cs9, rea4])
    assert len(ladders) == 1
    assert ladders[0]["anchor"]["id"] == "cs_9"
    assert ladders[0]["anchor"]["source"] == "cs"
    assert all(p["ref"]["id"] == "cs_9" for p in pairs if p["pair_type"] == "vs_anchor")


def test_anchor_source_priority_tiebreak_order() -> None:
    # Identical grade, resolution, and back availability -> fc > cc > rea > cs > hs
    candidates = [
        cli.CardRecord(
            "id_hs", "hs", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/hs.jpg", "/b.jpg", False, 2000 * 3000
        ),
        cli.CardRecord(
            "id_cs", "cs", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/cs.jpg", "/b.jpg", False, 2000 * 3000
        ),
        cli.CardRecord(
            "id_rea", "rea", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/rea.jpg", "/b.jpg", False, 2000 * 3000
        ),
        cli.CardRecord(
            "id_cc", "cc", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/cc.jpg", "/b.jpg", True, 2000 * 3000
        ),
        cli.CardRecord(
            "id_fc", "fc", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/fc.jpg", "/b.jpg", False, 2000 * 3000
        ),
    ]
    ordered = sorted(candidates, key=cli.anchor_rank_key)
    assert [c.source for c in ordered] == ["fc", "cc", "rea", "cs", "hs"]


def test_anchor_prefers_unwatermarked_within_one_grade_when_top_is_hs_only() -> None:
    # Top grade is hs-only PSA 10; unwatermarked PSA 9 (>= 8, within 1 grade) should be chosen
    records_10_9 = [
        cli.CardRecord(
            "hs_10",
            "hs",
            10,
            "1955 Topps #164 Roberto Clemente PSA 10",
            "",
            "/hs10.jpg",
            "/hs10_b.jpg",
            False,
            3000 * 4500,
        ),
        cli.CardRecord(
            "rea_9", "rea", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/rea9.jpg", None, False, 1500 * 2200
        ),
        cli.CardRecord(
            "rea_4", "rea", 4, "1955 Topps #164 Roberto Clemente PSA 4", "", "/rea4.jpg", None, False, 1500 * 2200
        ),
    ]
    ladders, pairs, _ = cli.build_ladders_and_pairs(records_10_9)
    assert len(ladders) == 1
    assert ladders[0]["anchor"]["id"] == "rea_9"
    assert all(p["ref"]["id"] == "rea_9" for p in pairs if p["pair_type"] == "vs_anchor")
    assert all(p["grade_delta"] > 0 for p in pairs)

    # Top grade is hs-only PSA 9; unwatermarked PSA 8 (>= 8, within 1 grade) should be chosen
    records_9_8 = [
        cli.CardRecord(
            "hs_9", "hs", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/hs9.jpg", None, False, 3000 * 4500
        ),
        cli.CardRecord(
            "cc_8", "cc", 8, "1955 Topps #164 Roberto Clemente PSA 8", "", "/cc8.jpg", None, True, 1800 * 2600
        ),
        cli.CardRecord(
            "rea_3", "rea", 3, "1955 Topps #164 Roberto Clemente PSA 3", "", "/rea3.jpg", None, False, 1500 * 2200
        ),
    ]
    ladders2, _, _ = cli.build_ladders_and_pairs(records_9_8)
    assert len(ladders2) == 1
    assert ladders2[0]["anchor"]["id"] == "cc_8"


def test_anchor_falls_back_to_hs_when_no_eligible_unwatermarked_copy() -> None:
    # hs PSA 10 vs unwatermarked PSA 8 (2 grades away, not within 1 grade) -> keep hs PSA 10
    records_gap2 = [
        cli.CardRecord(
            "hs_10", "hs", 10, "1955 Topps #164 Roberto Clemente PSA 10", "", "/hs10.jpg", None, False, 2000 * 3000
        ),
        cli.CardRecord(
            "fc_8", "fc", 8, "1955 Topps #164 Roberto Clemente PSA 8", "", "/fc8.jpg", None, False, 2000 * 3000
        ),
        cli.CardRecord(
            "rea_4", "rea", 4, "1955 Topps #164 Roberto Clemente PSA 4", "", "/rea4.jpg", None, False, 1500 * 2200
        ),
    ]
    ladders_gap2, _, _ = cli.build_ladders_and_pairs(records_gap2)
    assert ladders_gap2[0]["anchor"]["id"] == "hs_10"

    # hs PSA 8 vs unwatermarked PSA 7 (< 8) -> keep hs PSA 8
    records_below8 = [
        cli.CardRecord(
            "hs_8", "hs", 8, "1955 Topps #164 Roberto Clemente PSA 8", "", "/hs8.jpg", None, False, 2000 * 3000
        ),
        cli.CardRecord(
            "fc_7", "fc", 7, "1955 Topps #164 Roberto Clemente PSA 7", "", "/fc7.jpg", None, False, 2000 * 3000
        ),
        cli.CardRecord(
            "rea_3", "rea", 3, "1955 Topps #164 Roberto Clemente PSA 3", "", "/rea3.jpg", None, False, 1500 * 2200
        ),
    ]
    ladders_below8, _, _ = cli.build_ladders_and_pairs(records_below8)
    assert ladders_below8[0]["anchor"]["id"] == "hs_8"

    # hs-only top & lower grades -> keep hs PSA 9
    records_hs_only = [
        cli.CardRecord(
            "hs_9", "hs", 9, "1955 Topps #164 Roberto Clemente PSA 9", "", "/hs9.jpg", None, False, 2000 * 3000
        ),
        cli.CardRecord(
            "hs_4", "hs", 4, "1955 Topps #164 Roberto Clemente PSA 4", "", "/hs4.jpg", None, False, 2000 * 3000
        ),
    ]
    ladders_hs_only, _, _ = cli.build_ladders_and_pairs(records_hs_only)
    assert ladders_hs_only[0]["anchor"]["id"] == "hs_9"
