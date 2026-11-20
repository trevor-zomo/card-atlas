from __future__ import annotations

import io
import json
import sqlite3
import urllib.error
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2")

from card_grading import ai_inspect  # noqa: E402

# ---- Synthetic card image helpers ----


def _make_clean_card(
    path: Path,
    *,
    width: int = 500,
    height: int = 700,
    distinct_corners: bool = False,
) -> Path:
    """Create a realistic clean synthetic trading card image (cream border + portrait interior)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.full((height, width, 3), (236, 232, 222), dtype=np.uint8)

    # Interior photo area with smooth sky-to-field gradient
    x0, y0, x1, y1 = int(width * 0.10), int(height * 0.10), int(width * 0.90), int(height * 0.86)
    ys = np.linspace(0.0, 1.0, y1 - y0)[:, None]
    r = (90 + 30 * ys).astype(np.uint8)
    g = (145 + 25 * ys).astype(np.uint8)
    b = (205 - 70 * ys).astype(np.uint8)
    arr[y0:y1, x0:x1, 0] = r
    arr[y0:y1, x0:x1, 1] = g
    arr[y0:y1, x0:x1, 2] = b

    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)
    # Crisp printed border frame line around photo
    draw.rectangle((x0, y0, x1, y1), outline=(35, 35, 35), width=2)

    if distinct_corners:
        c = 80
        draw.rectangle((0, 0, c, c), fill=(220, 40, 40))  # tl = red
        draw.rectangle((width - c, 0, width, c), fill=(40, 200, 40))  # tr = green
        draw.rectangle((0, height - c, c, height), fill=(40, 80, 220))  # bl = blue
        draw.rectangle((width - c, height - c, width, height), fill=(230, 200, 30))  # br = yellow

    img.save(path, "JPEG", quality=95)
    return path


def _make_creased_card(path: Path) -> Path:
    """Create a synthetic card with a prominent diagonal white paper-break crease across the interior."""
    _make_clean_card(path)
    with Image.open(path) as img:
        rgb = img.convert("RGB")
        draw = ImageDraw.Draw(rgb)
        # Long crisp diagonal crease spanning >45% of card width
        draw.line((80, 160, 420, 470), fill=(252, 250, 246), width=3)
        rgb.save(path, "JPEG", quality=95)
    return path


def _make_stained_card(path: Path) -> Path:
    """Create a synthetic card with a warm yellow-brown wax stain patch on its front surface."""
    _make_clean_card(path)
    with Image.open(path) as img:
        rgb = img.convert("RGB")
        draw = ImageDraw.Draw(rgb)
        # Translucent-looking warm yellow-brown wax stain blob (~6% of image)
        draw.ellipse((150, 210, 340, 370), fill=(175, 138, 62))
        rgb.save(path, "JPEG", quality=95)
    return path


def _make_card_back(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (500, 700), (222, 214, 198))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 40, 460, 660), outline=(60, 55, 50), width=2)
    img.save(path, "JPEG", quality=95)
    return path


class _MockHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _MockHTTPResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


# ---- 1. Grade Distribution & EV Math Tests ----


def test_grade_distribution_handles_empty_and_malformed_inputs():
    for weird in ({}, {"year": "??", "dpi": "bad", "centering_worst": "nan", "own_grade": "99", "corner_wear": ""}):
        probs = ai_inspect.estimate_grade_distribution(weird)
        assert set(probs.keys()) == {"6", "7", "8", "9", "10"}
        assert all(isinstance(v, float) and 0.0 <= v <= 1.0 for v in probs.values())
        assert abs(sum(probs.values()) - 1.0) < 1e-9

        ev = ai_inspect.compute_grading_ev(weird, grading_fee=20.0)
        assert ev["expected_graded_value"] is None
        assert ev["expected_net_ev"] is None
        assert ev["interpolated_grades"] == []
        assert ev["recommended_action"] in ai_inspect.RECOMMENDED_ACTIONS


def test_grade_distribution_high_grade_vs_300dpi_cap():
    sharp_600 = {
        "year": "1981",
        "centering_worst": "52",
        "condition_grade": "10",
        "corner_wear": "0.04",
        "border_marks": "0.00",
        "dpi": "600",
    }
    sharp_300 = dict(sharp_600, dpi="300")

    p600 = ai_inspect.estimate_grade_distribution(sharp_600)
    p300 = ai_inspect.estimate_grade_distribution(sharp_300)

    assert abs(sum(p600.values()) - 1.0) < 1e-9
    assert abs(sum(p300.values()) - 1.0) < 1e-9
    assert p600["9"] + p600["10"] >= 0.55
    assert p600["10"] > 0.15
    # 300 dpi must conservatively cap PSA 10 probability
    assert p300["10"] <= 0.05
    assert p300["10"] < p600["10"]

    # Vintage pre-1980 at 300 dpi is capped even tighter
    vintage_300 = dict(sharp_300, year="1975")
    pv300 = ai_inspect.estimate_grade_distribution(vintage_300)
    assert pv300["10"] <= 0.03


def test_grade_distribution_creased_and_scratched_ai_reports():
    card = {
        "year": "1981",
        "centering_worst": "53",
        "condition_grade": "9",
        "corner_wear": "0.08",
        "border_marks": "0.01",
        "dpi": "600",
    }
    base = ai_inspect.estimate_grade_distribution(card)
    base_mean = sum(int(k) * v for k, v in base.items())

    # Major crease caps probability above PSA 6
    creased = ai_inspect.estimate_grade_distribution(
        card,
        ai_report={
            "mode": "vlm",
            "grade_probs": {"6": 0.1, "7": 0.2, "8": 0.5, "9": 0.2, "10": 0.0},
            "defects": [
                {
                    "type": "crease",
                    "side": "front",
                    "region": "center",
                    "severity": "major",
                    "summary": "Deep crease",
                }
            ],
        },
    )
    assert creased["6"] == 1.0
    assert sum(creased[k] for k in ("7", "8", "9", "10")) == 0.0

    # Moderate surface scratch shifts mass down ~1-2 grades and eliminates PSA 10
    scratched = ai_inspect.estimate_grade_distribution(
        card,
        ai_report={
            "mode": "vlm",
            "defects": [
                {
                    "type": "surface_scratch",
                    "side": "front",
                    "region": "center",
                    "severity": "moderate",
                    "summary": "Surface scratch",
                }
            ],
        },
    )
    scratched_mean = sum(int(k) * v for k, v in scratched.items())
    assert scratched["10"] == 0.0
    assert 1.0 <= (base_mean - scratched_mean) <= 2.2


def test_ev_interpolated_mid_grades_conservative():
    card = {
        "year": "1975",
        "brand": "TOPPS MINI",
        "card_number": "21",
        "player": "ROLLIE FINGERS",
        "centering_worst": "56",
        "condition_grade": "9",
        "dpi": "300",
        "price_ungraded": "5.32",
        "price_psa9": "486.70",
        "price_psa10": "788.99",
    }
    ev = ai_inspect.compute_grading_ev(card, grading_fee=20.0)
    assert ev["interpolated_grades"] == ["6", "7", "8"]
    gp = ev["grade_prices"]
    # Conservative convex curve: PSA 8 must be far below linear midpoint (~$246)
    assert 5.32 <= gp["6"] <= gp["7"] <= gp["8"] < 150.0 < gp["9"] == 486.70
    assert ev["expected_graded_value"] is not None
    assert ev["raw_value"] == 5.32
    assert ev["expected_net_ev"] == round(ev["expected_graded_value"] - 20.0 - 5.32, 2)
    assert ev["recommended_action"] == "rescan_600"

    # Explicit mid-grade gap between observed PSA 7 and PSA 9
    mid_gap = {
        "year": "1981",
        "price_ungraded": "5.00",
        "price_psa7": "30.00",
        "price_psa9": "300.00",
    }
    prices_map, interp = ai_inspect.interpolate_grade_prices(mid_gap)
    assert interp == ["6", "8", "10"]
    assert 30.0 < prices_map["8"] < 165.0  # strictly more conservative than linear average


def test_ev_actions_positive_submit_and_negative_sell_raw():
    # Slam-dunk positive EV at 600 dpi -> submit_now
    winner = {
        "year": "1981",
        "brand": "FLEER",
        "card_number": "140",
        "player": "FERNANDO VALENZUELA",
        "centering_worst": "53",
        "condition_grade": "9",
        "corner_wear": "0.08",
        "border_marks": "0.02",
        "dpi": "600",
        "price_ungraded": "5.00",
        "price_psa6": "18.00",
        "price_psa7": "35.00",
        "price_psa8": "75.00",
        "price_psa9": "220.00",
        "price_psa10": "900.00",
    }
    ev_win = ai_inspect.compute_grading_ev(winner, grading_fee=20.0)
    assert ev_win["expected_net_ev"] is not None and ev_win["expected_net_ev"] > 50.0
    assert ev_win["prob_profitable"] >= 0.90
    assert ev_win["downside_risk"] <= 0.10
    assert ev_win["recommended_action"] == "submit_now"

    # Clearly negative EV -> sell_raw
    loser = {
        "year": "1981",
        "brand": "FLEER",
        "card_number": "275",
        "player": "DAVE FROST",
        "centering_worst": "72",
        "condition_grade": "7",
        "dpi": "600",
        "price_ungraded": "2.00",
        "price_psa6": "4.00",
        "price_psa7": "6.00",
        "price_psa8": "10.00",
        "price_psa9": "16.00",
        "price_psa10": "40.00",
    }
    ev_lose = ai_inspect.compute_grading_ev(loser, grading_fee=20.0)
    assert ev_lose["expected_net_ev"] is not None and ev_lose["expected_net_ev"] < -10.0
    assert ev_lose["downside_risk"] > 0.95
    assert ev_lose["recommended_action"] == "sell_raw"

    # Moderate positive EV without VLM -> ai_inspect_first
    moderate = {
        "year": "1981",
        "brand": "FLEER",
        "card_number": "583",
        "player": "MIKE HEATH",
        "centering_worst": "54",
        "condition_grade": "10",
        "dpi": "600",
        "price_ungraded": "1.19",
        "price_psa9": "14.99",
        "price_psa10": "96.42",
    }
    ev_mod = ai_inspect.compute_grading_ev(moderate, grading_fee=20.0)
    assert ev_mod["recommended_action"] == "ai_inspect_first"

    # Borderline EV after VLM already ran -> inspect_in_hand
    ev_mod_vlm = ai_inspect.compute_grading_ev(
        moderate,
        grading_fee=20.0,
        ai_report={"mode": "vlm", "grade_probs": {"6": 0.0, "7": 0.05, "8": 0.25, "9": 0.45, "10": 0.25}},
    )
    assert ev_mod_vlm["recommended_action"] == "inspect_in_hand"

    # HOF card with no graded comps and no raw value -> hold_pc
    pc_card = {"year": "1975", "brand": "TOPPS", "card_number": "660", "player": "HANK AARON"}
    ev_pc = ai_inspect.compute_grading_ev(pc_card, grading_fee=20.0)
    assert ev_pc["recommended_action"] == "hold_pc"


# ---- 2. Multi-Crop Inspection Packet Builder Tests ----


def test_build_corner_crops_and_inspection_images(tmp_path: Path):
    front = _make_clean_card(
        tmp_path / "images" / "b1" / "c1_front.jpg",
        width=1600,
        height=2240,
        distinct_corners=True,
    )
    back = _make_card_back(tmp_path / "images" / "b1" / "c1_back.jpg")
    raking = _make_clean_card(tmp_path / "surface_raking.jpg", width=600, height=840)

    crops = ai_inspect.build_corner_crops(front, crop_fraction=0.22, out_size=320)
    assert set(crops.keys()) == {"tl", "tr", "bl", "br"}
    # Check resized dimensions and distinct corner colors
    means = {}
    for corner, jpg in crops.items():
        with Image.open(io.BytesIO(jpg)) as img:
            assert img.size == (320, 320)
            arr = np.asarray(img.convert("RGB"))
            means[corner] = arr[:40, :40].mean(axis=(0, 1)) if corner == "tl" else arr.mean(axis=(0, 1))
    assert means["tl"][0] > 170  # red top-left corner preserved

    card = {
        "card_id": "b1-0001",
        "front_file": "images/b1/c1_front.jpg",
        "back_file": str(back.relative_to(tmp_path)),
    }
    packet = ai_inspect.build_inspection_images(tmp_path, card, max_side=1200, extra_surface_images=[raking])
    labels = [lbl for lbl, _ in packet]
    assert labels == ["front", "back", "front_tl", "front_tr", "front_bl", "front_br", "surface_1"]

    with Image.open(io.BytesIO(packet[0][1])) as resized_front:
        assert max(resized_front.size) == 1200


# ---- 3. Mocked OpenAI-compat / Anthropic / Gemini VLM & Variation Verification Tests ----


def test_vlm_openai_compat_json_schema_fallback_and_variation_nettles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _make_clean_card(tmp_path / "images" / "b1" / "nettles_front.jpg")
    _make_card_back(tmp_path / "images" / "b1" / "nettles_back.jpg")

    nettles = {
        "card_id": "b1-0087",
        "year": "1981",
        "brand": "FLEER",
        "card_number": "87",
        "player": "GRAIG NETTLES",
        "front_file": "images/b1/nettles_front.jpg",
        "back_file": "images/b1/nettles_back.jpg",
        "dpi": "600",
        "centering_worst": "56",
        "condition_grade": "9",
        "price_ungraded": "2.73",
        "price_dearest": "11.42",
        "price_psa8": "22.00",
        "price_psa9": "85.00",
        "price_psa10": "420.00",
    }

    vlm_json = {
        "surface_score": 9.0,
        "corners_score": 8.5,
        "edges_score": 9.0,
        "centering_eye_appeal": 9.0,
        "defects": [
            {
                "type": "corner_wear",
                "side": "front",
                "region": "bottom-right corner",
                "severity": "minor",
                "summary": "Tiny micro-touch on bottom-right tip.",
                "bbox": [0.90, 0.92, 0.08, 0.07],
            }
        ],
        "grade_probs": {"6": 0.01, "7": 0.04, "8": 0.25, "9": 0.55, "10": 0.15},
        "overall_summary": "Sharp 1981 Fleer Nettles with clean gloss and confirmed 'Craig' back spelling error.",
        "variation_status": "confirmed_error",
        "variation_label": "Craig on Back Error",
        "variation_confidence": 0.96,
        "variation_evidence": "Back header prints 'CRAIG NETTLES' with a C instead of corrected 'GRAIG'.",
    }

    calls: list[dict] = []

    def fake_urlopen(req, timeout=0):
        body = json.loads(req.data.decode("utf-8"))
        calls.append({"url": req.full_url, "headers": dict(req.header_items()), "body": body})
        # Simulate server rejecting json_schema on first attempt -> should retry without response_format
        if "response_format" in body:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"error":"json_schema response_format not supported"}'),
            )
        # Return markdown-fenced JSON to verify robust extraction
        fenced = f"Here is the PSA inspection:\n```json\n{json.dumps(vlm_json)}\n```"
        return _MockHTTPResponse({"choices": [{"message": {"content": fenced}}]})

    monkeypatch.setattr(ai_inspect.urllib.request, "urlopen", fake_urlopen)

    report = ai_inspect.deep_inspect_card(
        tmp_path,
        nettles,
        url="http://localhost:8001",
        model="qwen2.5-vl",
        provider="openai_compat",
        grading_fee=20.0,
    )

    assert len(calls) == 2
    assert calls[0]["url"] == "http://localhost:8001/v1/chat/completions"
    assert "response_format" in calls[0]["body"]
    assert "response_format" not in calls[1]["body"]
    # Verify variation prompt was injected for 1981 Fleer #87
    prompt_text = calls[0]["body"]["messages"][0]["content"][-1]["text"]
    assert "Craig" in prompt_text and "Graig" in prompt_text

    assert report["mode"] == "vlm"
    assert report["provider"] == "openai_compat"
    assert report["cached"] is False
    assert report["variation_status"] == "confirmed_error"
    assert report["variation_label"] == "Craig on Back Error"
    assert report["variation_confidence"] == 0.96
    assert "CRAIG" in report["variation_evidence"]
    assert len(report["defects"]) == 1
    assert abs(sum(report["grade_probs"].values()) - 1.0) < 1e-9

    # Cache hit on second call (no HTTP request made!)
    cached_report = ai_inspect.deep_inspect_card(
        tmp_path,
        nettles,
        url="http://localhost:8001",
        model="qwen2.5-vl",
        provider="openai_compat",
        grading_fee=20.0,
    )
    assert len(calls) == 2
    assert cached_report["cached"] is True
    assert cached_report["grade_probs"] == report["grade_probs"]

    # Summary fields must stay idempotent with report
    sf = ai_inspect.summary_fields(cached_report, nettles, grading_fee=20.0)
    assert sf["ai_inspected"] is True
    assert sf["ai_mode"] == "vlm"
    assert sf["ai_defects_count"] == 1
    assert sf["ai_variation_status"] == "confirmed_error"
    assert sf["grade_probs"] == report["grade_probs"]


def test_vlm_anthropic_and_gemini_providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _make_clean_card(tmp_path / "images" / "b1" / "card_front.jpg")
    card = {
        "card_id": "b1-0010",
        "year": "1981",
        "brand": "FLEER",
        "card_number": "10",
        "player": "GREG LUZINSKI",
        "front_file": "images/b1/card_front.jpg",
        "dpi": "600",
        "price_ungraded": "1.79",
        "price_psa9": "15.00",
        "price_psa10": "39.60",
    }
    base_json = {
        "surface_score": 8.5,
        "corners_score": 8.0,
        "edges_score": 8.5,
        "centering_eye_appeal": 9.0,
        "defects": [],
        "grade_probs": {"6": 0.02, "7": 0.08, "8": 0.35, "9": 0.45, "10": 0.10},
        "overall_summary": "Clean card with strong centering and sharp edges.",
    }

    # Anthropic mock
    seen_anthropic: list[dict] = []

    def fake_anthropic(req, timeout=0):
        seen_anthropic.append({
            "url": req.full_url,
            "headers": {k.lower(): v for k, v in req.header_items()},
            "body": json.loads(req.data.decode("utf-8")),
        })
        return _MockHTTPResponse({"content": [{"type": "text", "text": f"```json\n{json.dumps(base_json)}\n```"}]})

    monkeypatch.setattr(ai_inspect.urllib.request, "urlopen", fake_anthropic)
    anth_report = ai_inspect.deep_inspect_card(
        tmp_path,
        card,
        provider="anthropic",
        api_key="sk-ant-test",
        force=True,
    )
    assert len(seen_anthropic) == 1
    assert seen_anthropic[0]["headers"]["x-api-key"] == "sk-ant-test"
    assert seen_anthropic[0]["headers"]["anthropic-version"] == "2023-06-01"
    assert anth_report["mode"] == "vlm"
    assert anth_report["provider"] == "anthropic"
    assert anth_report["variation_status"] == "not_applicable"

    # Gemini mock
    seen_gemini: list[dict] = []

    def fake_gemini(req, timeout=0):
        seen_gemini.append({
            "url": req.full_url,
            "headers": {k.lower(): v for k, v in req.header_items()},
            "body": json.loads(req.data.decode("utf-8")),
        })
        return _MockHTTPResponse({
            "candidates": [{"content": {"parts": [{"text": json.dumps(base_json)}]}}]
        })

    monkeypatch.setattr(ai_inspect.urllib.request, "urlopen", fake_gemini)
    gem_report = ai_inspect.deep_inspect_card(
        tmp_path,
        card,
        provider="gemini",
        api_key="gem-test-key",
        model="gemini-2.5-flash",
        force=True,
    )
    assert len(seen_gemini) == 1
    assert "gemini-2.5-flash:generateContent" in seen_gemini[0]["url"]
    assert seen_gemini[0]["headers"]["x-goog-api-key"] == "gem-test-key"
    assert gem_report["mode"] == "vlm"
    assert gem_report["provider"] == "gemini"
    assert gem_report["surface_score"] == 8.5


# ---- 4. Offline CV Fallback Tests (Synthetic Clean vs Creased vs Stained) ----


def test_offline_cv_prescan_clean_vs_creased_vs_stained(tmp_path: Path):
    _make_clean_card(tmp_path / "images" / "clean_front.jpg")
    _make_creased_card(tmp_path / "images" / "creased_front.jpg")
    _make_stained_card(tmp_path / "images" / "stained_front.jpg")

    base_card = {
        "year": "1981",
        "brand": "FLEER",
        "centering_worst": "54",
        "condition_grade": "9",
        "corner_wear": "0.08",
        "border_marks": "0.02",
        "dpi": "600",
        "price_ungraded": "5.00",
        "price_psa8": "45.00",
        "price_psa9": "150.00",
        "price_psa10": "500.00",
    }

    clean = ai_inspect.deep_inspect_card(
        tmp_path,
        dict(base_card, card_id="syn-clean", front_file="images/clean_front.jpg"),
    )
    creased = ai_inspect.deep_inspect_card(
        tmp_path,
        dict(base_card, card_id="syn-creased", front_file="images/creased_front.jpg"),
    )
    stained = ai_inspect.deep_inspect_card(
        tmp_path,
        dict(base_card, card_id="syn-stained", front_file="images/stained_front.jpg"),
    )

    assert clean["mode"] == "offline_cv"
    assert creased["mode"] == "offline_cv"
    assert stained["mode"] == "offline_cv"

    # Clean card should have no creases or stains and strong surface score
    assert clean["surface_score"] >= 8.5
    assert not any(d["type"] in ("crease", "wax_stain") for d in clean["defects"])

    # Creased card must detect a crease and push probability mass strongly down to PSA 6
    assert any(d["type"] == "crease" for d in creased["defects"])
    assert creased["surface_score"] < clean["surface_score"]
    assert creased["grade_probs"]["6"] > clean["grade_probs"]["6"] + 0.5

    # Stained card must detect a wax stain and drop surface score + expected value
    assert any(d["type"] == "wax_stain" for d in stained["defects"])
    assert stained["surface_score"] < clean["surface_score"]
    assert stained["ev"]["expected_graded_value"] < clean["ev"]["expected_graded_value"]


def test_unreachable_vlm_fallback_and_strict_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _make_clean_card(tmp_path / "images" / "c1_front.jpg")
    card = {"card_id": "c1", "front_file": "images/c1_front.jpg", "year": "1981", "dpi": "600"}

    def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(ai_inspect.urllib.request, "urlopen", boom)

    # offline_fallback=True returns deterministic CV report cleanly
    fallback = ai_inspect.deep_inspect_card(tmp_path, card, url="http://localhost:9999", offline_fallback=True)
    assert fallback["mode"] == "offline_cv"
    assert fallback["fallback_reason"]

    # offline_fallback=False raises AiInspectError
    with pytest.raises(ai_inspect.AiInspectError):
        ai_inspect.deep_inspect_card(
            tmp_path, card, url="http://localhost:9999", force=True, offline_fallback=False
        )


# ---- 5. SQLite InspectionStore, Cache Invalidation & Batch Runner Tests ----


def test_inspection_store_roundtrip_wal_and_invalidation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = ai_inspect.InspectionStore(tmp_path)
    # Read on empty library does NOT create the sqlite file
    assert store.get("missing") is None
    assert store.get_all() == {}
    assert not (tmp_path / ai_inspect.DB_FILE).exists()

    sample = {"card_id": "c1", "mode": "vlm", "image_fingerprint": "abc123", "inspected_at": "2026-11-20T00:00:00Z"}
    store.save("c1", sample)
    assert (tmp_path / ai_inspect.DB_FILE).is_file()

    # Verify WAL mode is active
    with sqlite3.connect(str(tmp_path / ai_inspect.DB_FILE)) as conn:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(journal).lower() == "wal"

    assert store.get("c1") == sample
    assert store.get_all() == {"c1": sample}
    assert store.delete("c1") is True
    assert store.delete("c1") is False
    assert store.get("c1") is None

    # Cache invalidation when front image changes on disk
    img_path = _make_clean_card(tmp_path / "images" / "inv_front.jpg")
    card = {"card_id": "inv-1", "front_file": "images/inv_front.jpg", "year": "1981", "dpi": "600"}
    vlm_calls = 0

    def fake_vlm(*args, **kwargs):
        nonlocal vlm_calls
        vlm_calls += 1
        return _MockHTTPResponse({
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "surface_score": 9.0,
                        "corners_score": 9.0,
                        "edges_score": 9.0,
                        "centering_eye_appeal": 9.0,
                        "defects": [],
                        "grade_probs": {"6": 0.01, "7": 0.04, "8": 0.25, "9": 0.50, "10": 0.20},
                        "overall_summary": "Clean.",
                    })
                }
            }]
        })

    monkeypatch.setattr(ai_inspect.urllib.request, "urlopen", fake_vlm)
    r1 = ai_inspect.deep_inspect_card(tmp_path, card, url="http://localhost:8001")
    r2 = ai_inspect.deep_inspect_card(tmp_path, card, url="http://localhost:8001")
    assert vlm_calls == 1 and r1["cached"] is False and r2["cached"] is True

    # Rewrite image with different size/mtime -> cache automatically invalidated
    _make_creased_card(img_path)
    img_path.write_bytes(img_path.read_bytes() + b"\x00" * 16)
    r3 = ai_inspect.deep_inspect_card(tmp_path, card, url="http://localhost:8001")
    assert vlm_calls == 2 and r3["cached"] is False
    assert r3["image_fingerprint"] != r1["image_fingerprint"]


def test_batch_inspect_opportunities_ranking_skip_and_progress(tmp_path: Path):
    for name in ("high", "mid", "low", "dup"):
        _make_clean_card(tmp_path / "images" / f"{name}_front.jpg")

    rows = [
        {"card_id": "low", "front_file": "images/low_front.jpg", "opportunity_score": 20, "year": "1981"},
        {"card_id": "mid", "front_file": "images/mid_front.jpg", "opportunity_score": 60, "year": "1981"},
        {"card_id": "high", "front_file": "images/high_front.jpg", "opportunity_score": 92, "year": "1975"},
        {
            "card_id": "dup",
            "front_file": "images/dup_front.jpg",
            "opportunity_score": 99,
            "duplicate": "rescan",
            "year": "1975",
        },
    ]

    events: list[tuple[int, int, str]] = []
    reports = ai_inspect.batch_inspect_opportunities(
        tmp_path,
        rows,
        limit=2,
        min_score=35,
        progress=lambda done, total, cid: events.append((done, total, cid)),
    )

    # Should rank high (92) then mid (60), skipping rescan dup (99) and low (20)
    assert [r["card_id"] for r in reports] == ["high", "mid"]
    assert events == [(1, 2, "high"), (2, 2, "mid")]

    # Second run skips already-inspected cards
    reports_again = ai_inspect.batch_inspect_opportunities(tmp_path, rows, limit=5, min_score=35)
    assert reports_again == []


def test_summary_fields_uninspected_contract():
    card = {
        "card_id": "box01-0001",
        "year": "1981",
        "brand": "FLEER",
        "card_number": "1",
        "player": "PETE ROSE",
        "centering_worst": "55",
        "condition_grade": "9",
        "dpi": "600",
        "price_ungraded": "4.00",
        "price_psa8": "35.00",
        "price_psa9": "110.00",
        "price_psa10": "450.00",
    }
    sf = ai_inspect.summary_fields(None, card, grading_fee=20.0)
    required = {
        "ev_net",
        "ev_expected_value",
        "ev_likely_grade",
        "ev_prob_profitable",
        "ev_action",
        "grade_probs",
        "ai_inspected",
        "ai_mode",
        "ai_defects_count",
        "ai_summary",
        "ai_variation_status",
        "ai_variation_evidence",
        "ai_inspected_at",
    }
    assert required.issubset(sf.keys())
    assert sf["ai_inspected"] is False
    assert sf["ai_mode"] == ""
    assert sf["ai_defects_count"] == 0
    assert sf["ai_summary"] == ""
    assert sf["ai_variation_status"] == ""
    assert sf["ai_variation_evidence"] == ""
    assert sf["ai_inspected_at"] == ""
    assert isinstance(sf["ev_likely_grade"], int) and 6 <= sf["ev_likely_grade"] <= 10
    assert abs(sum(sf["grade_probs"].values()) - 1.0) < 1e-9


def test_own_grade_and_defect_alias_normalization():
    base = {"year": "1981", "centering_worst": "55", "condition_grade": "9", "dpi": "600"}
    p_low = ai_inspect.estimate_grade_distribution(dict(base, own_grade="4"))
    p_mid = ai_inspect.estimate_grade_distribution(dict(base, own_grade="7"))
    p_high = ai_inspect.estimate_grade_distribution(dict(base, own_grade="9"))

    assert p_low["6"] >= 0.90
    assert p_mid["7"] > p_mid["9"]
    assert p_high["9"] > p_mid["9"]

    norm = ai_inspect._normalize_vlm_result(
        {
            "surface_score": 12,
            "corners_score": -1,
            "edges_score": "8.5",
            "centering_eye_appeal": 9,
            "defects": [
                {
                    "type": "scratch",
                    "side": "FRONT",
                    "region": "center",
                    "severity": "severe",
                    "summary": "Deep scratch",
                    "bbox": [-0.1, 0.2, 1.4, 0.3],
                }
            ],
            "grade_probs": {"6": 2, "7": 2, "8": 0, "9": 0, "10": 0},
            "overall_summary": "Scratched.",
        },
        variation_hint="",
    )
    assert norm["surface_score"] == 10.0
    assert norm["corners_score"] == 1.0
    assert norm["edges_score"] == 8.5
    assert norm["defects"][0]["type"] == "surface_scratch"
    assert norm["defects"][0]["severity"] == "major"
    assert norm["defects"][0]["bbox"] == [0.0, 0.2, 1.0, 0.3]
    assert norm["raw_vlm_grade_probs"] == {"6": 0.5, "7": 0.5, "8": 0.0, "9": 0.0, "10": 0.0}
    assert norm["variation_status"] == "not_applicable"


def test_offline_cache_upgrades_to_vlm_and_gemini_env_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _make_clean_card(tmp_path / "images" / "u1_front.jpg")
    card = {"card_id": "u1", "front_file": "images/u1_front.jpg", "year": "1981", "dpi": "600"}

    # Step 1: offline inspection caches offline_cv
    off1 = ai_inspect.deep_inspect_card(tmp_path, card)
    off2 = ai_inspect.deep_inspect_card(tmp_path, card)
    assert off1["mode"] == "offline_cv" and off1["cached"] is False
    assert off2["mode"] == "offline_cv" and off2["cached"] is True

    # Step 2: providing GEMINI_API_KEY upgrades the cached offline_cv record to live VLM
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-secret")
    attempts = 0
    payload_obj = {
        "surface_score": 9.0,
        "corners_score": 9.0,
        "edges_score": 9.0,
        "centering_eye_appeal": 9.0,
        "defects": [],
        "grade_probs": {"6": 0.01, "7": 0.04, "8": 0.20, "9": 0.55, "10": 0.20},
        "overall_summary": "Mint candidate.",
    }

    def fake_gemini_retry(req, timeout=0):
        nonlocal attempts
        attempts += 1
        body = json.loads(req.data.decode("utf-8"))
        if "responseMimeType" in body.get("generationConfig", {}):
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b"unsupported mime"))
        # Prose-wrapped JSON without markdown fences
        text = f"Sure! Here is my JSON evaluation: {json.dumps(payload_obj)} Hope this helps."
        return _MockHTTPResponse({"candidates": [{"content": {"parts": [{"text": text}]}}]})

    monkeypatch.setattr(ai_inspect.urllib.request, "urlopen", fake_gemini_retry)
    upgraded = ai_inspect.deep_inspect_card(tmp_path, card, provider="gemini")
    assert attempts == 2
    assert upgraded["mode"] == "vlm"
    assert upgraded["cached"] is False
    assert upgraded["provider"] == "gemini"


def test_batch_inspect_computes_scores_and_respects_stop(tmp_path: Path):
    _make_clean_card(tmp_path / "images" / "a_front.jpg")
    _make_clean_card(tmp_path / "images" / "b_front.jpg")
    rows = [
        {
            "card_id": "a",
            "front_file": "images/a_front.jpg",
            "card_code": "1975-TOPPSMINI-228-BRETT",
            "year": "1975",
            "brand": "TOPPS MINI",
            "card_number": "228",
            "player": "GEORGE BRETT",
            "centering_worst": "56",
            "condition_grade": "9",
            "price_ungraded": "75.00",
            "price_psa8": "1150.00",
            "price_psa9": "2900.00",
        },
        {
            "card_id": "b",
            "front_file": "images/b_front.jpg",
            "card_code": "1975-TOPPSMINI-223-YOUNT",
            "year": "1975",
            "brand": "TOPPS MINI",
            "card_number": "223",
            "player": "ROBIN YOUNT",
            "centering_worst": "58",
            "condition_grade": "8",
            "price_ungraded": "50.00",
            "price_psa8": "650.00",
            "price_psa9": "1800.00",
        },
    ]
    stopped = False

    def on_progress(done, total, cid):
        nonlocal stopped
        if done >= 1:
            stopped = True

    reports = ai_inspect.batch_inspect_opportunities(
        tmp_path,
        rows,
        limit=5,
        min_score=50,
        progress=on_progress,
        stop=lambda: stopped,
    )
    assert len(reports) == 1
    assert reports[0]["card_id"] == "a"

