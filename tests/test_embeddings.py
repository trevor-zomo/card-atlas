from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2")

from card_grading import embeddings  # noqa: E402

WHITE_BORDER = (245, 245, 238)
GOLD_BORDER = (224, 178, 38)
RED_BORDER = (205, 36, 36)


def make_synthetic_card(
    seed: int,
    *,
    border: tuple[int, int, int] = WHITE_BORDER,
    shift: tuple[int, int] = (0, 0),
    corner_wear: bool = False,
    brightness: float = 0.0,
    noise_sigma: float = 0.0,
    size: tuple[int, int] = (750, 1050),
) -> Image.Image:
    """Create a deterministic detailed card image suitable for embedding & ORB micro-matching."""
    rng = np.random.default_rng(seed)
    w, h = size
    margin_x, margin_y = round(w * 0.055), round(h * 0.04)
    art_w, art_h = w - 2 * margin_x, h - 2 * margin_y

    bg = tuple(int(c) for c in rng.integers(35, 215, 3))
    art = Image.new("RGB", (art_w, art_h), bg)
    draw = ImageDraw.Draw(art)
    for _ in range(48):
        x0 = int(rng.integers(8, max(16, art_w - 130)))
        y0 = int(rng.integers(8, max(16, art_h - 130)))
        x1 = x0 + int(rng.integers(28, 125))
        y1 = y0 + int(rng.integers(28, 125))
        color = tuple(int(c) for c in rng.integers(0, 255, 3))
        if rng.random() > 0.5:
            draw.rectangle([x0, y0, x1, y1], fill=color, outline=(18, 18, 18), width=3)
        else:
            draw.ellipse([x0, y0, x1, y1], fill=color, outline=(242, 242, 242), width=3)

    card = Image.new("RGB", (w, h), border)
    card.paste(art, (margin_x + shift[0], margin_y + shift[1]))

    if corner_wear:
        d = ImageDraw.Draw(card)
        # Simulated worn/chipped top-left and bottom-right corners
        d.polygon([(0, 0), (36, 0), (0, 36)], fill=(112, 92, 68))
        d.ellipse([w - 38, h - 38, w + 4, h + 4], fill=(104, 84, 62))

    if brightness != 0.0 or noise_sigma > 0.0:
        arr = np.asarray(card, dtype=np.float32) + brightness
        if noise_sigma > 0.0:
            arr += np.random.default_rng(seed + 10_000).normal(0.0, noise_sigma, arr.shape)
        card = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    return card


def make_smooth_card(seed: int, *, shift: tuple[int, int] = (0, 0)) -> Image.Image:
    """Low-keypoint smooth gradient card that triggers the resized_fallback path."""
    blocks = np.random.default_rng(seed).integers(0, 256, (7, 5, 3), dtype=np.uint8)
    picture = Image.fromarray(blocks).resize((670, 970), Image.Resampling.BICUBIC)
    card = Image.new("RGB", (750, 1050), WHITE_BORDER)
    card.paste(picture, (40 + shift[0], 40 + shift[1]))
    return card


def test_compute_embedding_shape_dtype_norm_and_modes():
    card = make_synthetic_card(1)
    vec, backend = embeddings.compute_embedding(card, backend="auto")
    assert backend == embeddings.DESCRIPTOR_BACKEND
    assert vec.shape == (embeddings.DESCRIPTOR_DIM,)
    assert vec.dtype == np.float32
    assert np.isfinite(vec).all()
    assert np.isclose(np.linalg.norm(vec), 1.0, atol=1e-5)

    # Handles RGBA, grayscale, landscape, tiny, and solid-color images cleanly
    for variant in (
        card.convert("RGBA"),
        card.convert("L"),
        card.rotate(90, expand=True),
        card.resize((12, 16)),
        Image.new("RGB", (100, 140), (128, 128, 128)),
    ):
        v, b = embeddings.compute_embedding(variant, backend="descriptor")
        assert b == "descriptor"
        assert v.shape == (512,)
        assert v.dtype == np.float32
        assert np.isfinite(v).all()
        assert np.isclose(np.linalg.norm(v), 1.0, atol=1e-5)


def test_embedding_backends_validation_and_offline_fallback(monkeypatch):
    assert "descriptor" in embeddings.available_backends()
    with pytest.raises(ValueError):
        embeddings.compute_embedding(make_synthetic_card(1), backend="not_a_backend")

    # Simulate absent neural packages: explicit request raises EmbeddingError, auto stays offline
    monkeypatch.setattr(embeddings, "_package_available", lambda name: False)
    with pytest.raises(embeddings.EmbeddingError):
        embeddings.compute_embedding(make_synthetic_card(1), backend="open_clip")
    with pytest.raises(embeddings.EmbeddingError):
        embeddings.compute_embedding(make_synthetic_card(1), backend="onnxruntime")
    vec, backend = embeddings.compute_embedding(make_synthetic_card(1), backend="auto")
    assert backend == "descriptor"
    assert vec.shape == (512,)


def test_embedding_similarity_rotation_parallels_and_unrelated():
    base = make_synthetic_card(10, border=WHITE_BORDER)
    noisy = make_synthetic_card(10, border=WHITE_BORDER, brightness=10.0, noise_sigma=4.0)
    rot180 = base.rotate(180)
    gold_parallel = make_synthetic_card(10, border=GOLD_BORDER)
    red_parallel = make_synthetic_card(10, border=RED_BORDER)
    unrelated = make_synthetic_card(99, border=WHITE_BORDER)

    v_base, _ = embeddings.compute_embedding(base)
    v_noisy, _ = embeddings.compute_embedding(noisy)
    v_rot180, _ = embeddings.compute_embedding(rot180)
    v_gold, _ = embeddings.compute_embedding(gold_parallel)
    v_red, _ = embeddings.compute_embedding(red_parallel)
    v_unrelated, _ = embeddings.compute_embedding(unrelated)

    sim_same = embeddings.cosine_similarity(v_base, v_noisy)
    sim_rot = embeddings.cosine_similarity(v_rot180, embeddings.rotate_descriptor_180(v_base))
    sim_gold = embeddings.cosine_similarity(v_base, v_gold)
    sim_red = embeddings.cosine_similarity(v_base, v_red)
    sim_unrelated = embeddings.cosine_similarity(v_base, v_unrelated)

    assert sim_same >= 0.96
    assert sim_rot >= 0.995
    # Different border parallels must score distinctly lower than identical card
    assert sim_gold < sim_same - 0.12
    assert sim_red < sim_same - 0.15
    # Unrelated card scores low and below parallels of the same player
    assert sim_unrelated < 0.65
    assert sim_unrelated < sim_gold


def test_rotate_descriptor_180_invalid_dimension():
    with pytest.raises(ValueError):
        embeddings.rotate_descriptor_180(np.zeros(64, dtype=np.float32))


def test_embedding_index_incremental_search_roundtrip_and_stats(tmp_path: Path):
    library = tmp_path / "lib"
    img_dir = library / "images" / "box01"
    img_dir.mkdir(parents=True)

    cards = {
        "box01-0001": make_synthetic_card(1, border=WHITE_BORDER),
        "box01-0002": make_synthetic_card(2, border=WHITE_BORDER),
        "box01-0003": make_synthetic_card(3, border=GOLD_BORDER),
        # Card 4 is card 1 stored upside down with minor brightness shift
        "box01-0004": make_synthetic_card(1, border=WHITE_BORDER, brightness=6.0).rotate(180),
    }
    rows: list[dict] = []
    for cid, img in cards.items():
        rel = f"images/box01/{cid}_front.jpg"
        img.save(library / rel, quality=92)
        rows.append({
            "card_id": cid,
            "batch": "box01",
            "front_file": rel,
            "player": f"PLAYER {cid[-1]}",
            "year": "1981",
            "brand": "FLEER",
        })
    # Add a row with a missing image file to verify graceful skipping
    rows.append({"card_id": "box01-0099", "batch": "box01", "front_file": "images/box01/missing.jpg"})

    idx = embeddings.EmbeddingIndex(library)
    assert idx.db_path == library / embeddings.INDEX_FILE

    # Verify WAL journal mode
    with sqlite3.connect(idx.db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    progress_calls: list[tuple[int, int]] = []
    first = idx.index_library(
        library,
        rows,
        backend="descriptor",
        progress=lambda done, total: progress_calls.append((done, total)),
    )
    assert first["indexed"] == 4
    assert first["unchanged"] == 0
    assert first["skipped"] == 1
    assert first["errors"] == 0
    assert first["backend"] == "descriptor"
    assert len(progress_calls) == len(rows)

    # Incremental second run should skip all 4 unchanged cards
    second = idx.index_library(library, rows, backend="descriptor")
    assert second["indexed"] == 0
    assert second["unchanged"] == 4

    # Touching one file triggers re-indexing of only that single card
    p2 = library / "images/box01/box01-0002_front.jpg"
    st = p2.stat()
    os.utime(p2, (st.st_atime + 10, st.st_mtime + 10))
    third = idx.index_library(library, rows, backend="descriptor")
    assert third["indexed"] == 1
    assert third["unchanged"] == 3

    # Force re-index re-embeds all 4
    forced = idx.index_library(library, rows, backend="descriptor", force=True)
    assert forced["indexed"] == 4

    # Reopen from SQLite on disk to verify persistence round-trip
    reopened = embeddings.EmbeddingIndex(library)
    stats = reopened.stats()
    assert stats["total_cards"] == 4
    assert stats["backends"] == {"descriptor": 4}
    assert stats["dim"] == 512
    assert stats["db_size_bytes"] > 0

    rows_by_id = {r["card_id"]: r for r in rows}

    # Upright query ranks exact card #1 with rotated_180=False and attaches card summary
    hits_0 = reopened.search_image(cards["box01-0002"], top_k=3, rows_by_id=rows_by_id)
    assert len(hits_0) == 3
    assert hits_0[0]["card_id"] == "box01-0002"
    assert hits_0[0]["similarity"] >= 0.99
    assert hits_0[0]["rotated_180"] is False
    assert hits_0[0]["player"] == "PLAYER 2"
    assert hits_0[0]["backend"] == "descriptor"

    # 180°-rotated query still matches card 2 #1 with rotated_180=True
    hits_180 = reopened.search_image(cards["box01-0002"].rotate(180), top_k=2)
    assert hits_180[0]["card_id"] == "box01-0002"
    assert hits_180[0]["similarity"] >= 0.99
    assert hits_180[0]["rotated_180"] is True

    # exclude_card_id omits self
    hits_excl = reopened.search_image(cards["box01-0001"], top_k=3, exclude_card_id="box01-0001")
    assert all(h["card_id"] != "box01-0001" for h in hits_excl)
    # Upside-down rescan box01-0004 should be top remaining match
    assert hits_excl[0]["card_id"] == "box01-0004"
    assert hits_excl[0]["rotated_180"] is True
    assert hits_excl[0]["similarity"] >= 0.95

    # search_by_card finds the upside-down match directly from SQLite vectors
    by_card = reopened.search_by_card("box01-0001", top_k=3, rows_by_id=rows_by_id)
    assert all(h["card_id"] != "box01-0001" for h in by_card)
    assert by_card[0]["card_id"] == "box01-0004"
    assert by_card[0]["rotated_180"] is True
    assert by_card[0]["similarity"] >= 0.95
    assert reopened.search_by_card("does-not-exist") == []

    # Delete & prune
    assert reopened.delete("box01-0003") is True
    assert reopened.delete("box01-0003") is False
    assert reopened.prune({"box01-0001", "box01-0002"}) == 1
    assert reopened.stats()["total_cards"] == 2


def test_compare_physical_cards_verdicts():
    card_a = make_synthetic_card(42, border=WHITE_BORDER)
    rescan = make_synthetic_card(42, border=WHITE_BORDER, brightness=10.0, noise_sigma=3.5)
    rescan_180 = rescan.rotate(180)
    shifted_copy = make_synthetic_card(42, border=WHITE_BORDER, shift=(18, -12))
    worn_copy = make_synthetic_card(42, border=WHITE_BORDER, corner_wear=True)
    gold_parallel = make_synthetic_card(42, border=GOLD_BORDER)
    other_card = make_synthetic_card(77, border=WHITE_BORDER)

    r_same = embeddings.compare_physical_cards(card_a, rescan)
    assert r_same["verdict"] == "same_physical_card"
    assert r_same["confidence"] >= 0.75
    assert r_same["visual_similarity"] >= 0.95
    assert r_same["micro_match_score"] >= 0.85
    assert r_same["inlier_matches"] > 50
    assert r_same["rotated_180"] is False
    assert isinstance(r_same["reason"], str) and r_same["reason"]

    r_same_180 = embeddings.compare_physical_cards(card_a, rescan_180)
    assert r_same_180["verdict"] == "same_physical_card"
    assert r_same_180["rotated_180"] is True

    r_shift = embeddings.compare_physical_cards(card_a, shifted_copy)
    assert r_shift["verdict"] == "different_copy"
    assert r_shift["visual_similarity"] >= 0.85
    assert r_shift["border_alignment_diff"] >= 0.015

    r_wear = embeddings.compare_physical_cards(card_a, worn_copy)
    assert r_wear["verdict"] == "different_copy"
    assert r_wear["visual_similarity"] >= 0.95
    assert r_wear["corner_micro_similarity"] < 0.72

    r_parallel = embeddings.compare_physical_cards(card_a, gold_parallel)
    assert r_parallel["verdict"] == "different_card"

    r_diff = embeddings.compare_physical_cards(card_a, other_card)
    assert r_diff["verdict"] == "different_card"
    assert r_diff["visual_similarity"] < 0.72


def test_compare_physical_cards_low_keypoint_fallback():
    smooth_a = make_smooth_card(5)
    smooth_shift = make_smooth_card(5, shift=(20, -14))
    r_same = embeddings.compare_physical_cards(smooth_a, smooth_a)
    assert r_same["verdict"] == "same_physical_card"
    assert r_same["alignment_method"] in ("orb_homography", "resized_fallback")

    r_shift = embeddings.compare_physical_cards(smooth_a, smooth_shift)
    assert r_shift["verdict"] == "different_copy"
    assert r_shift["border_alignment_diff"] >= 0.015
