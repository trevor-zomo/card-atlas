"""Unit and integration tests for scripts/export_training_pairs.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import export_training_pairs as etp  # noqa: E402

EXPECTED_PAIR_KEYS = {
    "low_id",
    "high_id",
    "grade_low",
    "grade_high",
    "grade_delta",
    "issue_key",
    "source_low",
    "source_high",
}


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(r) for r in rows)
    if text:
        text += "\n"
    path.write_text(text, encoding="utf-8")


def _make_split_row(
    cid: str,
    *,
    source: str,
    grade: int,
    item_name: str,
    psa_cert: str = "",
    sport: str = "Baseball",
) -> dict[str, Any]:
    return {
        "id": cid,
        "source": source,
        "psa_cert": psa_cert,
        "grade": grade,
        "sport": sport,
        "item_name": item_name,
        "paths": {
            "front": f"cards/psa{grade}/{cid}/front.jpg",
            "back": f"cards/psa{grade}/{cid}/back.jpg",
        },
    }


def _make_ladder_card(
    cid: str,
    *,
    source: str,
    grade: int,
    title: str,
    psa_cert: str = "",
    front_path: str = "",
) -> dict[str, Any]:
    return {
        "id": cid,
        "source": source,
        "grade": grade,
        "title": title,
        "psa_cert": psa_cert,
        "front_path": front_path or f"/data/{source}/raw/psa{grade}/{cid}/front.jpg",
        "back_path": None,
        "already_cropped": source == "cc",
    }


# ---------------------------------------------------------------------------
# ID normalization & multi-tier matching tests
# ---------------------------------------------------------------------------


def test_id_matching_handles_cc_fc_rea_hs_prefixes(tmp_path: Path) -> None:
    dataset_dir = tmp_path / "ds"
    _write_jsonl(
        dataset_dir / "train.jsonl",
        [
            _make_split_row(
                "cc_2026090217C240043",
                source="cc",
                grade=10,
                item_name="1986 Fleer #57 Michael Jordan PSA 10",
                psa_cert="169305121",
                sport="Basketball",
            ),
            _make_split_row(
                "rea_2022_may_2820",
                source="rea",
                grade=9,
                item_name="1986-87 Fleer Basketball #57 Michael Jordan PSA MINT 9",
                sport="Basketball",
            ),
            _make_split_row(
                "hs_2024_fall_1945",
                source="hs",
                grade=8,
                item_name="1986 Fleer #57 Michael Jordan PSA NM-MT 8",
                sport="Basketball",
            ),
            _make_split_row(
                "fc_WEEKLY5545967",
                source="fc",
                grade=7,
                item_name="1986 Fleer #57 Michael Jordan PSA 7",
                psa_cert="009876543",
                sport="Basketball",
            ),
        ],
    )
    _write_jsonl(dataset_dir / "val.jsonl", [])
    _write_jsonl(dataset_dir / "test.jsonl", [])

    splits = etp.load_split_records(dataset_dir)
    index = etp.SplitIndex(splits)

    # cc card in ladder_index.json lacks cc_ prefix
    hits, tier = index.match_card(
        _make_ladder_card(
            "2026090217C240043",
            source="cc",
            grade=10,
            title="1986 Fleer #57 Michael Jordan PSA 10",
            psa_cert="169305121",
        )
    )
    assert tier == "norm_source_id"
    assert [h.id for h in hits] == ["cc_2026090217C240043"]

    # rea & hs match by exact ID
    hits_rea, tier_rea = index.match_card(
        _make_ladder_card(
            "rea_2022_may_2820",
            source="rea",
            grade=9,
            title="1986-87 Fleer Basketball #57 Michael Jordan PSA MINT 9",
        )
    )
    assert tier_rea == "exact_id"
    assert [h.id for h in hits_rea] == ["rea_2022_may_2820"]

    # fc card in ladder_index.json lacks fc_ prefix
    hits_fc, tier_fc = index.match_card(
        _make_ladder_card(
            "WEEKLY5545967",
            source="fc",
            grade=7,
            title="1986 Fleer #57 Michael Jordan PSA 7",
            psa_cert="9876543",
        )
    )
    assert tier_fc == "norm_source_id"
    assert [h.id for h in hits_fc] == ["fc_WEEKLY5545967"]

    # Fallback by cert when ID differs
    hits_cert, tier_cert = index.match_card(
        _make_ladder_card(
            "totally_different_id",
            source="fc",
            grade=7,
            title="Unrelated Alias",
            psa_cert="9876543",
        )
    )
    assert tier_cert == "psa_cert"
    assert [h.id for h in hits_cert] == ["fc_WEEKLY5545967"]

    # Fallback by image path parent directory
    hits_path, tier_path = index.match_card(
        _make_ladder_card(
            "unknown_id_x",
            source="hs",
            grade=8,
            title="Different Title",
            front_path="/any/root/cards/psa8/hs_2024_fall_1945/front.jpg",
        )
    )
    assert tier_path == "image_path"
    assert [h.id for h in hits_path] == ["hs_2024_fall_1945"]

    # Fallback by unique (title, grade) when ID is opaque/missing
    hits_title, tier_title = index.match_card(
        _make_ladder_card(
            "unknown_id_y",
            source="rea",
            grade=9,
            title="1986-87 Fleer Basketball #57 Michael Jordan PSA MINT 9",
            front_path="/other/path/front.jpg",
        )
    )
    assert tier_title == "title_grade"
    assert [h.id for h in hits_title] == ["rea_2022_may_2820"]

    # Distinct structured lot ID from the same source must NOT falsely match by title+grade
    hits_diff_lot, tier_diff_lot = index.match_card(
        _make_ladder_card(
            "rea_2025_january_9999",
            source="rea",
            grade=9,
            title="1986-87 Fleer Basketball #57 Michael Jordan PSA MINT 9",
            front_path="/other/path/front.jpg",
        )
    )
    assert tier_diff_lot == "unmatched"
    assert hits_diff_lot == []

    # Different source with identical title+grade must NOT falsely match
    hits_diff_src, tier_diff_src = index.match_card(
        _make_ladder_card(
            "cs_other_lot",
            source="cs",
            grade=9,
            title="1986-87 Fleer Basketball #57 Michael Jordan PSA MINT 9",
            front_path="/other/path/front.jpg",
        )
    )
    assert tier_diff_src == "unmatched"
    assert hits_diff_src == []


# ---------------------------------------------------------------------------
# Cross-split leakage audit tests
# ---------------------------------------------------------------------------


def test_leakage_audit_detects_id_cert_and_issue_key_overlaps(tmp_path: Path) -> None:
    dataset_dir = tmp_path / "all_sports_psa_v3"
    _write_jsonl(
        dataset_dir / "train.jsonl",
        [
            # Clean train-only issue (Mantle 1956 #135)
            _make_split_row(
                "rea_m1",
                source="rea",
                grade=8,
                item_name="1956 Topps #135 Mickey Mantle PSA 8",
                psa_cert="11111111",
            ),
            _make_split_row(
                "rea_m2",
                source="rea",
                grade=9,
                item_name="1956 Topps #135 Mickey Mantle PSA 9",
                psa_cert="22222222",
            ),
            # Issue leaking into val (Jordan 1986 #57)
            _make_split_row(
                "rea_j1",
                source="rea",
                grade=8,
                item_name="1986 Fleer #57 Michael Jordan PSA 8",
                sport="Basketball",
            ),
            _make_split_row(
                "rea_j2",
                source="rea",
                grade=9,
                item_name="1986-87 Fleer #57 Michael Jordan PSA 9",
                sport="Basketball",
            ),
            # Issue leaking into test (Griffey 1989 #1) + cert leak
            _make_split_row(
                "cc_g1",
                source="cc",
                grade=9,
                item_name="1989 Upper Deck #1 Ken Griffey Jr. PSA 9",
                psa_cert="00555666",
            ),
            _make_split_row(
                "rea_g2",
                source="rea",
                grade=10,
                item_name="1989 Upper Deck #1 Ken Griffey Jr. PSA 10",
            ),
            # Exact ID leak between train and test
            _make_split_row(
                "hs_dup_id",
                source="hs",
                grade=6,
                item_name="1955 Topps #164 Roberto Clemente PSA 6",
            ),
        ],
    )
    _write_jsonl(
        dataset_dir / "val.jsonl",
        [
            _make_split_row(
                "hs_j3",
                source="hs",
                grade=10,
                item_name="1986 Fleer #57 Michael Jordan PSA 10",
                sport="Basketball",
            ),
        ],
    )
    _write_jsonl(
        dataset_dir / "test.jsonl",
        [
            _make_split_row(
                "rea_g3",
                source="rea",
                grade=8,
                item_name="1989 Upper Deck #01 Ken Griffey Jr. PSA 8",
                psa_cert="555666",
            ),
            _make_split_row(
                "hs_dup_id",
                source="hs",
                grade=6,
                item_name="1955 Topps #164 Roberto Clemente PSA 6",
            ),
        ],
    )

    ladders_file = tmp_path / "ladders" / "ladder_index.json"
    ladders_file.parent.mkdir(parents=True, exist_ok=True)
    ladders_payload = {
        "summary": {},
        "ladders": [
            {
                "card_key": "1956 topps #135",
                "year": "1956",
                "brand_subset": "topps",
                "card_num": "135",
                "subject_tokens": ["mickey", "mantle"],
                "by_grade": {
                    "8": [
                        _make_ladder_card(
                            "rea_m1",
                            source="rea",
                            grade=8,
                            title="1956 Topps #135 Mickey Mantle PSA 8",
                            psa_cert="11111111",
                        )
                    ],
                    "9": [
                        _make_ladder_card(
                            "rea_m2",
                            source="rea",
                            grade=9,
                            title="1956 Topps #135 Mickey Mantle PSA 9",
                            psa_cert="22222222",
                        )
                    ],
                },
            },
            {
                "card_key": "1986 fleer #57",
                "year": "1986",
                "brand_subset": "fleer",
                "card_num": "57",
                "subject_tokens": ["michael", "jordan"],
                "by_grade": {
                    "8": [
                        _make_ladder_card(
                            "rea_j1",
                            source="rea",
                            grade=8,
                            title="1986 Fleer #57 Michael Jordan PSA 8",
                        )
                    ],
                    "9": [
                        _make_ladder_card(
                            "rea_j2",
                            source="rea",
                            grade=9,
                            title="1986-87 Fleer #57 Michael Jordan PSA 9",
                        )
                    ],
                    "10": [
                        _make_ladder_card(
                            "hs_j3",
                            source="hs",
                            grade=10,
                            title="1986 Fleer #57 Michael Jordan PSA 10",
                        )
                    ],
                },
            },
            {
                "card_key": "1989 upper deck #1",
                "year": "1989",
                "brand_subset": "upper deck",
                "card_num": "1",
                "subject_tokens": ["ken", "griffey"],
                "by_grade": {
                    "8": [
                        _make_ladder_card(
                            "rea_g3",
                            source="rea",
                            grade=8,
                            title="1989 Upper Deck #01 Ken Griffey Jr. PSA 8",
                            psa_cert="555666",
                        )
                    ],
                    "9": [
                        _make_ladder_card(
                            "g1",
                            source="cc",
                            grade=9,
                            title="1989 Upper Deck #1 Ken Griffey Jr. PSA 9",
                            psa_cert="00555666",
                        )
                    ],
                    "10": [
                        _make_ladder_card(
                            "rea_g2",
                            source="rea",
                            grade=10,
                            title="1989 Upper Deck #1 Ken Griffey Jr. PSA 10",
                        )
                    ],
                },
            },
        ],
    }
    ladders_file.write_text(json.dumps(ladders_payload), encoding="utf-8")

    # Default mode: strict exclusion of val AND test issues
    report, pairs = etp.run_export(
        ladders_path=ladders_file.parent,  # directory auto-resolution
        dataset_dir=dataset_dir,
    )

    assert report["id_leakage"]["train_test_count"] == 1
    assert report["id_leakage"]["total_leaked_ids"] == 1
    assert report["cert_leakage"]["train_test_count"] == 1
    assert report["cert_leakage"]["total_leaked_certs"] == 1
    # Leaked issues: Jordan (train-val), Griffey (train-test), Clemente (train-test)
    assert report["issue_key_leakage"]["train_val_count"] == 1
    assert report["issue_key_leakage"]["train_test_count"] == 2
    assert report["issue_key_leakage"]["total_leaked_issue_keys"] == 3

    # Only the clean Mantle pair should be exported!
    assert len(pairs) == 1
    p = pairs[0]
    assert set(p.keys()) == EXPECTED_PAIR_KEYS
    assert p["issue_key"] == "1956 topps #135"
    assert p["low_id"] == "rea_m1"
    assert p["high_id"] == "rea_m2"
    assert p["grade_low"] == 8
    assert p["grade_high"] == 9
    assert p["grade_delta"] == 1
    assert p["source_low"] == "rea"
    assert p["source_high"] == "rea"

    # With allow_same_issue_val=True: Jordan train-only pair (rea_j1 vs rea_j2) is allowed,
    # but Griffey (leaks into test) is STILL strictly blocked!
    report_val, pairs_val = etp.run_export(
        ladders_path=ladders_file,
        dataset_dir=dataset_dir,
        allow_same_issue_val=True,
    )
    exported_issues = {x["issue_key"] for x in pairs_val}
    assert exported_issues == {"1956 topps #135", "1986 fleer #57"}
    assert all(x["low_id"] != "hs_j3" and x["high_id"] != "hs_j3" for x in pairs_val)
    assert report_val["allow_same_issue_val"] is True


def test_blocks_train_ladder_when_val_copy_missing_from_ladder_file(tmp_path: Path) -> None:
    """Even if a val.jsonl copy was NOT inside ladders.jsonl, parsed issue_key still blocks it."""
    dataset_dir = tmp_path / "ds"
    _write_jsonl(
        dataset_dir / "train.jsonl",
        [
            _make_split_row("rea_1", source="rea", grade=8, item_name="1969 Topps #260 Reggie Jackson PSA 8"),
            _make_split_row("rea_2", source="rea", grade=9, item_name="1969 Topps #260 Reggie Jackson PSA 9"),
        ],
    )
    _write_jsonl(
        dataset_dir / "val.jsonl",
        [
            _make_split_row("hs_val_unseen", source="hs", grade=7, item_name="1969 Topps #260 Reggie Jackson RC PSA 7"),
        ],
    )
    _write_jsonl(dataset_dir / "test.jsonl", [])

    # ladders.jsonl only lists the two train cards (as if val card was from another source)
    ladders_jsonl = tmp_path / "ladders.jsonl"
    _write_jsonl(
        ladders_jsonl,
        [
            {
                "issue_key": "1969 topps #260",
                "cards": [
                    _make_ladder_card("rea_1", source="rea", grade=8, title="1969 Topps #260 Reggie Jackson PSA 8"),
                    _make_ladder_card("rea_2", source="rea", grade=9, title="1969 Topps #260 Reggie Jackson PSA 9"),
                ],
            }
        ],
    )

    report, pairs = etp.run_export(ladders_path=ladders_jsonl, dataset_dir=dataset_dir)
    assert pairs == []
    assert report["ladder_audit"]["ladders_blocked_for_val_leakage"] == 1


# ---------------------------------------------------------------------------
# Prioritization, capping & JSONL flat index format tests
# ---------------------------------------------------------------------------


def test_pair_capping_and_high_grade_fine_grained_prioritization(tmp_path: Path) -> None:
    dataset_dir = tmp_path / "ds"
    train_rows: list[dict[str, Any]] = []
    index_rows: list[dict[str, Any]] = []

    # Build one rich issue spanning grades 1, 2, 5, 7, 8, 9, 10 with 3 cards per grade
    title_base = "1986 Fleer #57 Michael Jordan"
    for grade in (1, 2, 5, 7, 8, 9, 10):
        for k in range(3):
            cid = f"rea_g{grade}_{k}"
            title = f"{title_base} PSA {grade}"
            train_rows.append(_make_split_row(cid, source="rea", grade=grade, item_name=title, sport="Basketball"))
            index_rows.append(
                {
                    "card_key": "1986 fleer #57",
                    "id": cid,
                    "source": "rea",
                    "grade": grade,
                    "title": title,
                    "psa_cert": "",
                    "front_path": f"/data/rea/raw/psa{grade}/{cid}/front.jpg",
                }
            )

    _write_jsonl(dataset_dir / "train.jsonl", train_rows)
    _write_jsonl(dataset_dir / "val.jsonl", [])
    _write_jsonl(dataset_dir / "test.jsonl", [])

    index_jsonl = tmp_path / "index.jsonl"
    _write_jsonl(index_jsonl, index_rows)

    report, pairs = etp.run_export(
        ladders_path=index_jsonl,
        dataset_dir=dataset_dir,
        max_pairs_per_issue=10,
    )

    assert len(pairs) == 10
    assert report["pair_export_summary"]["total_pairs_exported"] == 10

    # Every single one of the top 10 pairs must be fine-grained (delta 1..4) AND both in PSA 7-10!
    # Because there are 6 grade-pair buckets in {7,8,9,10} (9v10, 8v9, 7v8, 8v10, 7v9, 7v10),
    # each with 9 card combinations (>10 total), the top 10 should come strictly from PSA 7-10!
    for p in pairs:
        assert 1 <= p["grade_delta"] <= 4
        assert p["grade_low"] >= 7
        assert p["grade_high"] >= 7

    # Round-robin must cover ALL 6 high-grade fine-grained grade pairs (9v10, 8v9, 7v8, 8v10, 7v9, 7v10)
    grade_buckets_covered = {(p["grade_low"], p["grade_high"]) for p in pairs}
    assert grade_buckets_covered == {(9, 10), (8, 9), (7, 8), (8, 10), (7, 9), (7, 10)}

    # No duplicate (low_id, high_id) pairs
    assert len({(p["low_id"], p["high_id"]) for p in pairs}) == 10


def test_cli_entrypoint_writes_expected_files(tmp_path: Path) -> None:
    dataset_dir = tmp_path / "v3"
    _write_jsonl(
        dataset_dir / "train.jsonl",
        [
            _make_split_row(
                "cc_100",
                source="cc",
                grade=10,
                item_name="2018 Panini Prizm #280 Luka Doncic PSA 10",
                sport="Basketball",
            ),
            _make_split_row(
                "rea_200",
                source="rea",
                grade=9,
                item_name="2018-19 Panini Prizm #280 Luka Doncic PSA 9",
                sport="Basketball",
            ),
        ],
    )
    _write_jsonl(dataset_dir / "val.jsonl", [])
    _write_jsonl(dataset_dir / "test.jsonl", [])

    ladders_path = tmp_path / "ladders.jsonl"
    _write_jsonl(
        ladders_path,
        [
            {
                "card_key": "2018 prizm #280",
                "by_grade": {
                    "9": [
                        _make_ladder_card(
                            "rea_200",
                            source="rea",
                            grade=9,
                            title="2018-19 Panini Prizm #280 Luka Doncic PSA 9",
                        )
                    ],
                    "10": [
                        _make_ladder_card(
                            "100",
                            source="cc",
                            grade=10,
                            title="2018 Panini Prizm #280 Luka Doncic PSA 10",
                        )
                    ],
                },
            }
        ],
    )

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "export_training_pairs.py"),
            "--ladders",
            str(ladders_path),
            "--dataset-dir",
            str(dataset_dir),
            "--max_pairs_per_issue",
            "15",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[export_training_pairs]" in proc.stdout

    report_path = dataset_dir / "leakage_report.json"
    pairs_path = dataset_dir / "same_card_pairs_train.jsonl"
    assert report_path.is_file()
    assert pairs_path.is_file()

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["pair_export_summary"]["total_pairs_exported"] == 1
    lines = [json.loads(line) for line in pairs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0] == {
        "low_id": "rea_200",
        "high_id": "cc_100",
        "grade_low": 9,
        "grade_high": 10,
        "grade_delta": 1,
        "issue_key": "2018 prizm #280",
        "source_low": "rea",
        "source_high": "cc",
    }
