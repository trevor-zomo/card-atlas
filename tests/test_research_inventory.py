import csv
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_inventory as inventory  # noqa: E402


def test_extended_history_resolves_both_pair_members_and_certificates(tmp_path):
    def save(path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    root = tmp_path / "private"
    catalog = root / inventory.CATALOG
    save(
        catalog,
        [
            dict(
                id="a",
                type="Card",
                gradingCompany="PSA",
                gradingID="001",
                wallet="never-copy",
                createdAt="2025-12-02",
                blockchain="Robinhood",
                vaultId="never-copy",
            ),
            dict(
                id="old",
                type="Card",
                gradingCompany="PSA",
                gradingID="1",
                createdAt="2025-12-01",
                blockchain="Solana",
                vaultId="never-copy",
            ),
        ],
    )
    checksum = hashlib.sha256(catalog.read_bytes()).hexdigest()
    manifest = tmp_path / "originals.json"
    manifest.write_text(
        json.dumps(
            {
                "files": {
                    inventory.CATALOG: {"sha256": checksum},
                    **{f"build/v7/cc_originals/a_{s}.jpg": {"sha256": s} for s in ("front", "back")},
                    "build/v6/cc_originals/old_front.jpg": {"sha256": "front"},
                }
            }
        )
    )
    data = root / "datasets"
    for v in (1, 2, 3, 5, 6, 7):
        release = data / ("all_sports_psa" if v == 1 else f"all_sports_psa_v{v}")
        for split in inventory.PARTS:
            save(release / f"{split}.jsonl", [dict(id="old", psa_cert="001")] if (v, split) == (1, "train") else [])
    for split in ("train", "val"):
        save(data / "vlm_distill_v4" / f"distill_{split}.jsonl", [dict(card_id="rea_b|hs_c")] if split == "val" else [])
    save(root / "build/v6/audit/card_groups.csv", [])
    (release / "provenance.json").write_text(json.dumps({"catalog_sha256": checksum}))
    ids = ["cc_a", "rea_b", "hs_c", "fc_d"]
    rows = [
        dict(
            id=i,
            source=i.split("_")[0],
            psa_cert=str(n),
            split="test",
            grade=9,
            physical_card_id="copy_" + i,
            prior_fit_overlap=False,
            original_image_hashes={s: ("" if n == 1 else i) + s for s in ("front", "back")},
            image_hashes={str(k): f"{i}_{k}" for k in range(6)},
        )
        for n, i in enumerate(ids, 1)
    ]
    save(release / "test.jsonl", rows)
    (release / "copy_resolution.csv").write_text(
        "id,source,outcome,split,cert_candidate,reason\n"
        + "".join(f"{r['id']},{r['source']},included,test,{r['psa_cert']},\n" for r in rows)
        + "cc_old,cc,quarantined,,1,repeat\n"
    )
    (release / "test_no_prior_fit.csv").write_text(
        "id,physical_card_id,test_cohort,source,grade\n"
        + "".join(f"{i},copy_{i},unknown,{i.split('_')[0]},9\n" for i in ids)
    )
    out = tmp_path / "result"
    report = inventory.build(root, manifest, out)
    assert report["additional_by_split"] == {"v1_train": 1, "v4-distill_val": 2}
    assert report["repeated_certificates"] == report["quarantined"] == report["extended_cohort"] == 1
    assert report["certificate_pairs"] == dict(pairs=1, both_photographed=0, both_faces_identical=0, both_admitted=0)
    with (out / "test_no_prior_fit_extended.csv").open() as f:
        assert [r["id"] for r in csv.DictReader(f)] == ["fc_d"]
    assert b"never-copy" not in (out / "research.sqlite").read_bytes()
    with sqlite3.connect(out / "research.sqlite") as db:
        assert db.execute("SELECT evidence FROM exposure WHERE version='v1'").fetchone() == ("cert",)
        assert db.execute(
            "SELECT first_chain,second_chain,same_vault_id,same_title,same_front,same_back,"
            "first_decision,second_split FROM certificate_review"
        ).fetchone() == ("Solana", "Robinhood", 1, None, 1, None, "quarantined", "test")
    rows[-1]["image_hashes"] = rows[0]["image_hashes"]
    save(release / "test.jsonl", rows)
    with pytest.raises(ValueError, match="Repeated image"):
        inventory.build(root, manifest, tmp_path / "reject")
    assert not (tmp_path / "reject").exists()
