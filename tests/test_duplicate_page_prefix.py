"""A stopped scanner export and the complete JPEG decode are still one face."""

import base64
import json
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from card_grading import app_cards, app_settings, capture, capture_quality, grader, identify


def forbidden(*args, **kwargs):
    pytest.fail("Unexpected scanner or extra image decode")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner", "scanner_installed"):
        monkeypatch.setattr(capture, name, forbidden)


def printed(seed=3):
    blocks = np.random.default_rng(seed).integers(15, 220, size=(19, 13, 3), dtype=np.uint8)
    return Image.fromarray(blocks).resize((257, 377), Image.Resampling.NEAREST)


def stopped(image):
    return image.crop((0, 0, image.width, 273))


def prepare(path, image, **options):
    image.save(path)
    return capture._crop_page(path, None, path.with_suffix(".crop.tif"), None, **options)


def encoded(first, second):
    return {side: base64.b64encode(path.read_bytes()).decode()
            for side, path in (("front", first), ("back", second))}


def pair_advice(issues):
    return [issue["advice"] for issue in issues if issue["code"] == "pair"]


@pytest.mark.parametrize("reverse", [False, True])
def test_partial_and_complete_decodes_hold_in_upload_preview_review_and_publication(tmp_path, reverse):
    library = tmp_path / "library"
    service = SimpleNamespace(library=library, _closed=Event())
    full, short = tmp_path / "full.jpg", tmp_path / "stopped.tif"
    printed().save(full, quality=98)
    with Image.open(full) as decoded:
        stopped(decoded).save(short)
    a, b = (full, short) if reverse else (short, full)
    options = {"cards": [encoded(a, b)], "scan_pairing": "named", "check_before_add": True}
    checked, = capture_quality.check(service, options)["items"]
    assert pair_advice(checked["issues"]) == [capture.REPEATED_PREFIX]
    review = capture_quality.load_review(service, app_settings.Job("check", True, kind="upload"), options)

    def preview(loaded, swaps, mispaired):
        assert pair_advice(review(loaded, swaps, mispaired)[1]) == [capture.REPEATED_PREFIX]
        return {}  # Publication must independently detect the problem.

    capture.import_cards([capture.CardScan(a, b, "named")], library, "Box", on_check=preview)
    row, = app_settings.read_catalogue(library)[1]
    assert row["status"] == "needs_review" and capture.REPEATED_PREFIX in row["note"]
    assert [f["code"] for f in json.loads(row["capture_checks"])].count("pair") == 1
    assert capture.pair_flagged(row) and not capture.reused_source(row)
    assert not identify.needs_read(row, redo=True) and not grader.batch_eligible(row)
    assert app_cards.intact_sources(library, row)


def test_independent_quarter_turns_and_either_pair_order(tmp_path):
    raw = printed()
    short = [prepare(tmp_path / f"short-{k}.tif", stopped(raw).rotate(k * 90, expand=True)) for k in range(4)]
    full = [prepare(tmp_path / f"full-{k}.png", raw.rotate(k * 90, expand=True)) for k in range(4)]
    for first in short:
        for second in full:
            assert capture.pair_warning([first, second], {}) == capture.REPEATED_PREFIX
            assert capture.pair_warning([second, first], {}) == capture.REPEATED_PREFIX
    # The more specific historical conflict still takes precedence.
    known = {short[0].input_sha256: {"another"}, full[0].input_sha256: {"different"}}
    assert "different saved pairs" in capture.pair_warning([short[0], full[0]], known)


def test_preflight_preserves_conflicting_partner_and_missing_page_advice(tmp_path):
    service = SimpleNamespace(library=tmp_path)
    short, full, back = (tmp_path / f"{part}.tif" for part in ("short", "full", "back"))
    printed().save(full)
    stopped(printed()).save(short)
    printed(8).save(back)
    cards = [encoded(short, full), encoded(short, back)]

    def issues(pairing):
        return capture_quality.check(service, {"cards": cards, "scan_pairing": pairing})["items"][0]["issues"]

    assert pair_advice(issues("alternating")) == [capture.REUSED_PAGE]
    assert "missing" in pair_advice(issues("split_odd"))[0]
    named = issues("named")
    assert pair_advice(named) == [capture.REPEATED_PREFIX] and any(w["code"] == "reuse" for w in named)


@pytest.mark.parametrize("point", [(0, 0), (256, 272), (122, 133), (70, 64)])
def test_a_single_changed_channel_even_outside_the_probe_prevents_a_match(tmp_path, point):
    raw = printed()
    partial = stopped(raw)
    r, g, b = partial.getpixel(point)
    partial.putpixel(point, (r, g, b + 1))
    pair = [prepare(tmp_path / "partial.tif", partial), prepare(tmp_path / "long.tif", raw)]
    assert not capture.pair_warning(pair, {})


@pytest.mark.parametrize("header", [False, True])
def test_common_backing_or_header_does_not_establish_a_repeated_face(tmp_path, monkeypatch, header):
    raw = printed()
    raw.paste("white", (0, 36 if header else 0, 257, 273))
    pair = [prepare(tmp_path / "partial.tif", stopped(raw)), prepare(tmp_path / "long.tif", raw)]
    monkeypatch.setattr(capture, "_prefix_digest", forbidden)
    assert not capture.pair_warning(pair, {})


def test_different_faces_and_similar_set_backs_do_not_merge_or_trigger_an_extra_decode(tmp_path, monkeypatch):
    back = printed(8)
    pairs = []
    for n in (1, 2):
        front = tmp_path / f"{n}_front.tif"
        reverse = tmp_path / f"{n}_back.tif"
        stopped(printed(n)).save(front)
        back.putpixel((43, 98), (254, 240, n))
        back.save(reverse)
        pairs.append(capture.CardScan(front, reverse, "named"))
    monkeypatch.setattr(capture, "_prefix_digest", forbidden)
    rows = capture.import_cards(pairs, tmp_path / "library", "Box")
    assert len(rows) == 2 and not any(capture.pair_flagged(r) or r.get("duplicate") for r in rows)


def test_photos_and_protected_paths_preserve_their_existing_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "prefix_probes", forbidden)
    short, full = tmp_path / "short.tif", tmp_path / "full.tif"
    prepare(short, stopped(printed()), photo=True)
    prepare(full, printed(), protected=True)
    service = SimpleNamespace(library=tmp_path)
    pair = encoded(short, full)
    for options in ({"cards": [pair]}, {"cards": [pair], "scan_pairing": "named", "protected": True},
                    {"cards": [dict(pair, replacement=True)], "scan_pairing": "named"}):
        capture_quality.check(service, options)


def test_changed_original_cannot_silently_remove_the_hold(tmp_path):
    raw = printed()
    short = prepare(tmp_path / "short.tif", stopped(raw))
    full = prepare(tmp_path / "full.tif", raw)
    full.source.write_bytes(b"incomplete")
    with pytest.raises(capture.CaptureError, match="original image changed"):
        capture.pair_warning([full, short], {})
    missing = capture._crop_page(full.source, None, tmp_path / "failed.tif", None)
    assert not missing.path and not capture.pair_warning([missing, short], {})
    assert not capture.pair_warning([short, None], {})
