"""A suspect density cannot conceal a clear interruption or establish a physical measurement."""

import csv
import io
from contextlib import closing

import numpy as np
import pytest
from PIL import Image

from card_grading import app, app_cards, condition, edge_review
from test_export_backing import api as service_fixture
from test_local_edge_review import BED, BROWN, LIGHT, stock
from test_loose_scan_edges import imported_pair
from test_rim_holds import scan

service = service_fixture


@pytest.mark.parametrize("dpi", [313, 314, 320, 628, 629, 640])
def test_header_only_change_preserves_interruption_on_import_and_reopen(service, dpi):
    cid = imported_pair(service.library, "direct", dpi)
    service.measure_card(cid)
    service.update_card(cid, {"triage": "submit"})
    with closing(app.CardApp(service.library, "", "")) as reopened:
        reopened.grader_state = service.grader_state
        _, rows = app.read_catalogue(service.library)
        row, = rows
        assert row["edge_review"] == "front left edge at 41% from top"
        assert row["corners_seen"] == row["back_corners_seen"] == "4"
        assert not row.get("backing_sites") and app_cards.intact_sources(service.library, row)
        assert reopened._card_result(row, rows)["grade_review"]["ai_paused"]
        with pytest.raises(app.ApiError):
            reopened.ai_grade_card(cid)
        line, = csv.DictReader(io.StringIO(reopened.submission_csv().decode()))
        assert not line["scan_grade"] and not line["judged_grade"]


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("paper", [LIGHT, BROWN])
def test_scaled_stock_has_only_a_location_even_at_nominal_dpi(dpi, paper):
    s = dpi // 300
    image = stock(dpi, paper)
    image.paste(BED, (0, 350 * s, 32 * s, 402 * s))
    image = image.resize(tuple(round(n * .95) for n in image.size), Image.Resampling.LANCZOS)
    pixels = np.asarray(image)
    assert all("unseen" in info for info in edge_review.inspect(pixels, dpi).values())
    assert edge_review._grid(pixels, dpi, (), brown=paper == BROWN) == ({}, "stock_size")
    checked = edge_review._readings(pixels, dpi, (), edge_review.EDGES, source_checked=True)[0]
    assert all(info.get("unseen") == "stock_size" for info in checked.values())
    finding, = checked["left"]["findings"]
    assert set(finding) == {"kind", "at_pct"} and finding["kind"] == "backing_intrusion"
    assert abs(finding["at_pct"] - 35) <= 1
    assert all(not checked[name].get("findings") for name in ("top", "bottom", "right"))


def test_partial_fit_checks_only_supported_sides_and_keeps_the_recorded_wear():
    image = scan(300, "middle", "near")
    face = condition._measure_face(image, 315, "front", None, "")
    wear = dict(face.outline.wear)
    sites = {"left", "right", "top-left"}
    edges, tips, near = edge_review._readings(
        face.pixels, 315, ("right",), sites, outline=face.outline, source_checked=True)
    assert edges["right"] == {"unseen": "excluded"}
    assert edges["top"] == edges["bottom"] == {"unseen": "unsupported"}
    assert edges["left"]["findings"] and not tips
    assert near["top-left"]["left"]["findings"] == [{"kind": "backing_intrusion"}]
    assert face.outline.wear == wear
    assert not edge_review._readings(face.pixels, 315, (), {"right"}, source_checked=True)[0]["left"].get("findings")


def test_masked_tip_stays_flagged_without_promoting_an_unseen_tip():
    face = condition._measure_face(scan(300, "tip"), 315, "front", None, "")
    sites = set(condition.CORNERS)
    for excluded, expected in [((), {"top-left": "masked_apex"}), (("left",), {})]:
        _, tips, _ = edge_review._readings(
            face.pixels, 315, excluded, sites, outline=face.outline, source_checked=True)
        assert tips == expected


@pytest.mark.parametrize("kind", ["normal", "ink", "mini", "anisotropic", "coarse", "bad_format"])
def test_uncertain_stock_alone_never_generates_a_hold(kind):
    image = stock(300, LIGHT)
    dpi = 315
    if kind == "ink":
        image.paste(BED, (16, 350, 32, 402))
    elif kind in ("mini", "anisotropic"):
        dpi = 300
        image = Image.new("RGB", (736, 1000) if kind == "mini" else (740, 1080), BED)
        image.paste(LIGHT, (31, 31, 706, 969) if kind == "mini" else (20, 12, 720, 1068))
        image.paste(BED, (0, 350, 50, 402))
    elif kind == "coarse":
        image.paste(BED, (0, 350, 32, 402))
        image = image.resize((389, 539))
        dpi = 159
    elif kind == "bad_format":
        image = image.convert("L")
    pixels = np.asarray(image)
    edges, tips, _ = edge_review._readings(pixels, dpi, (), edge_review.EDGES, source_checked=True)
    assert all("unseen" in info and not info.get("findings") for info in edges.values())
    assert not tips


def test_both_fitted_axes_can_contradict_a_header_inside_the_size_tolerance():
    # Nine pixels of backing reach into 300 dpi stock. The file density
    # alone would move the sampling band just beyond this interruption.
    image = scan(300)
    image.paste(image.getpixel((0, 0)), (0, 370, 19, 411))
    pixels = np.asarray(image)
    fits, reason = edge_review._grid(pixels, 310, ())
    assert not reason
    assert edge_review._inspect_side(*fits["left"], image.height, 310)["findings"] == []
    edges, _, _ = edge_review._readings(pixels, 310, (), {"left"}, source_checked=True)
    assert edges["left"] == {"unseen": "stock_size", "findings": [{"kind": "backing_intrusion", "at_pct": 36}]}
    assert edge_review.inspect(pixels, 310)["left"] == {"unseen": "scale_or_format"}


@pytest.mark.parametrize("dpi", [None, 0, float("nan")])
def test_missing_density_cannot_enable_a_warning_from_geometry(dpi):
    pixels = np.asarray(scan(300, "middle"))
    edges, _, _ = edge_review._readings(pixels, dpi, (), edge_review.EDGES, source_checked=True)
    assert all(v == {"unseen": "scale_or_format"} for v in edges.values())
