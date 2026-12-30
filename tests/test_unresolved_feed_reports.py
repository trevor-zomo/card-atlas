"""Review exports should distinguish a possible feed edge from a measured one."""

import io

import pytest
from PIL import ImageOps

from card_grading import assess, calibration, calibration_files, centering, consistency, frame_review, scans
from test_confirmed_feed_sites import pair
from test_framed_rotation import scan


def test_cli_withholds_disagreeing_edges_at_every_rotation(tmp_path):
    full = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    mixed = ImageOps.expand(full.crop((0, 80, full.width, full.height)), (0, 12, 12, 0), 0)
    for turn in (0, 90, 180, 270):
        front = scans.rotated_card(mixed, turn)
        candidates = centering.scan_start_candidates(front)
        assert {round(centering.measure_centering(front, edge).worst) for edge in candidates} == {72, 83}
        path = tmp_path / f"{turn}.png"
        front.save(path)
        assert assess.centering_row(path, cut_off=True) == {}


def test_cli_preserves_measurable_ratio_on_single_edge(tmp_path):
    front, _ = pair((1, 14, 14, 14))
    front.save(path := tmp_path / "front.png")
    (edge,) = centering.scan_start_candidates(front)
    expected = centering.measure_centering(front, edge)
    assert expected is not None
    assert assess.centering_row(path, cut_off=True)["centering_worst"] == f"{expected.worst:.0f}"


def test_audit_keeps_the_entire_tie_and_skips_an_unsupported_padding_control(tmp_path, monkeypatch):
    front, back = pair((14, 3, 3, 14))
    card = {"card_id": "A", "front_file": "a", "back_file": "b", "cut": True}
    monkeypatch.setattr(consistency, "trials", lambda *_: [(c, front, back, 300) for c in ("base", "padding")])
    base, padded = consistency._measure(tmp_path, card)
    assert base["front_feed"] is None
    assert set(base["front_feed_candidates"]) == set(centering.scan_start_candidates(front))
    assert base["back_feed"] == "top" and base["back_feed_candidates"] == ["top"]
    assert padded["fixed_feed_ceiling"] is None


def test_frame_review_counts_confirmed_sites_only(tmp_path, monkeypatch):
    front, back = pair((14, 3, 3, 14))
    pair_info = dict(card_id="A", front_sha256="f", back_sha256="b", number="", year="", brand="")
    monkeypatch.setattr(consistency, "_paths", lambda *_: ("a", "b"))
    monkeypatch.setattr(consistency, "_source", lambda _, key: front if key == "f" else back)
    monkeypatch.setattr(frame_review.capture, "is_cut_off", lambda _: True)
    record = frame_review._measure((tmp_path, {"card_id": "A", "dpi": "300"}, pair_info))
    assert len(record["feed"]) == 2
    assert record["front_corners"] == 1


@pytest.mark.parametrize("candidates", [[], ["left"], ["left", "top"]])
def test_calibration_does_not_claim_one_of_several_possible_edges(tmp_path, monkeypatch, candidates):
    raw = io.BytesIO()
    pair((14, 3, 3, 14))[0].save(raw, "JPEG", quality=100)
    monkeypatch.setattr(calibration, "_page", lambda _, n, *a, **kw: ({"number": n, "flagged": bool(candidates)}, n))
    monkeypatch.setattr(calibration_files, "measured_crop", lambda *_: raw.getvalue())
    face = {"corners_seen": 2, "confirmed_corners_seen": 1, "cut_edge": candidates[0] if candidates else None,
            "cut_edge_candidates": candidates, "corners": {"br": {"reason": None, "provisional": True}}}
    monkeypatch.setattr(calibration.condition, "inspect_boundary", lambda *args: face)
    pages = calibration.analyse_pair(tmp_path, 300)
    for page in pages:
        assert page["excluded_edge"] == ("left" if len(candidates) == 1 else None)
        assert page.get("cut_edge_candidates", []) == (candidates if len(candidates) > 1 else [])
        assert page["corners"] == 1 and page["reasons"] == {"br": "feed_ambiguity"}
