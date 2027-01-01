"""Paper-page reuse at preview, on confirmation, and after a change to an older crop."""

import base64
import csv
import hashlib
import io
from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, capture_quality, evidence_checks, page_identity, prices, sets
from test_folder_integrity import local as local
from test_folder_integrity import photo
from test_page_identity import scans as scans


def comment(raw):
    assert raw.startswith(b"\xff\xd8")
    return raw[:2] + b"\xff\xfe\x00\x06note" + raw[2:]


def payload(pairs, mode):
    return dict(batch="Box", scan_pairing=mode, check_before_add=True,
                cards=[dict(front=base64.b64encode(a).decode(), back=base64.b64encode(b).decode())
                       for a, b in pairs])


def flagged(items):
    return [item["index"] for item in items if any(i["code"] in ("pair", "reuse") for i in item["issues"])]


@pytest.mark.parametrize("route", ["alternating", "named"])
@pytest.mark.parametrize("split", [True, False])
@pytest.mark.parametrize("conflict", [True, False])
def test_preflight_and_upload_agree_on_each_position(local, route, split, conflict):
    front, back, other, left, right = [photo(i, "JPEG") for i in range(1, 6)]
    first = [(front, back)]
    rest = [(left, right), (other if conflict else front, comment(back))]
    if split:
        local.upload_cards(payload(first, route), scan_folder=True)
    opts = payload(rest if split else first + rest, route)
    assert flagged(capture_quality.check(local, opts)["items"]) == (
        ([2] if split else [1, 3]) if conflict else [])
    local.upload_cards(opts, scan_folder=True)
    rows = app.read_catalogue(local.library)[1]
    assert [capture.pair_flagged(r) for r in rows] == [conflict and not split, False, conflict]
    assert not any(r.get("duplicate") for r in rows)
    assert all(app_cards.intact_sources(local.library, row) for row in rows)


@pytest.mark.parametrize("mode", ["alternating", "named"])
@pytest.mark.parametrize("conflict", [True, False])
def test_ordered_review_survives_confirmation(local, tmp_path, mode, conflict):
    src = tmp_path / "to-add"
    src.mkdir()
    names = ("page1", "page2", "page3", "page4") if mode == "alternating" else ("a", "a_b", "b", "b_b")
    a, b, c = [photo(i, "JPEG") for i in range(1, 4)]
    for stem, body in zip(names, (a, b, c if conflict else a, comment(b)), strict=True):
        (src / (stem + ".jpg")).write_bytes(body)
    shown = []

    def start(name, work, **kwargs):
        job = app.Job(name, **kwargs)

        def keep(timeout):
            shown.extend(job.quality_review["items"])
            return True

        job.keep_load.wait = keep
        return work(job)

    local.start = start
    local.import_folder(dict(batch="Box", folder=str(src), check_before_add=True))
    assert flagged(shown) == ([1, 2] if conflict else [])
    rows = app.read_catalogue(local.library)[1]
    assert [capture.pair_flagged(r) for r in rows] == [conflict, conflict]
    assert all(not r.get("duplicate") and app_cards.intact_sources(local.library, r) for r in rows)


def test_later_direct_pair_reuses_library_owned_page_without_a_second_archive(tmp_path, scans):
    library = tmp_path / "library"
    here = library / "drop"
    here.mkdir(parents=True)
    front, back, other, alternate = scans
    originals = []
    for source in (front, back):
        dst = here / source.name
        dst.write_bytes(source.read_bytes())
        originals.append(dst)
    initial, = capture.import_cards([capture.CardScan(*originals)], library, "Box", preserve_sides=True)
    assert not initial.get("front_original") and not initial.get("back_original")
    assert not list((library / "originals").rglob("*.jpg"))
    alternate.write_bytes(comment(back.read_bytes()))
    later, = capture.import_cards([capture.CardScan(other, alternate)], library, "Box", preserve_sides=True)
    assert capture.reused_source(later)
    first, second = app.read_catalogue(library)[1]
    assert not capture.pair_flagged(first) and capture.pair_flagged(second)
    assert not page_identity.disputed(library, [first, second])


@pytest.mark.parametrize("copy", ["working", "comment", "png", "turn", "original"])
def test_unsealed_legacy_edit_compared_to_receipted_sources_and_crops(tmp_path, scans, copy):
    library = tmp_path / "library"
    capture.import_cards(capture.pair_scans(scans), library, "Box", preserve_sides=True)
    cols, rows = app.read_catalogue(library)
    old, donor = rows
    old.update(front_crop_sha256="", back_crop_sha256="", triage="submit")
    app.write_catalogue(library, cols, rows)
    cid = old["card_id"]
    current = library / old["back_file"]
    original = current.read_bytes()
    src = library / donor["back_original" if copy == "original" else "back_file"]
    with closing(app.CardApp(library, "", "")) as api:
        assert api.measure_card(cid)["scan_grade"]
    if copy in ("working", "comment"):
        raw = src.read_bytes()
        current.write_bytes(comment(raw) if copy == "comment" else raw)
    else:
        with Image.open(src) as image:
            if copy == "turn":
                image.transpose(Image.Transpose.ROTATE_90).save(current, format="TIFF")
            else:
                image.save(current, format="PNG")
    with closing(app.CardApp(library, "", "")) as api:
        saved = app.read_catalogue(library)[1]
        assert page_identity.disputed(library, saved) == {cid}
        assert evidence_checks.problem(library, saved, cid, grading=True) == "pair"
        with pytest.raises(app.ApiError) as refused:
            api.measure_card(cid)
        assert refused.value.status == 409
        assert app.read_catalogue(library)[1] == saved
        assert not api._card_result(saved[0], saved)["scan_grade"]
        assert not evidence_checks.problem(library, saved, donor["card_id"], grading=True)
        export = {r["card_id"]: r for r in csv.DictReader(io.StringIO(api.submission_csv().decode()))}
        assert not export[cid]["scan_grade"]
        current.write_bytes(original)
        assert not page_identity.disputed(library, saved)
        assert api._card_result(saved[0], saved)["scan_grade"]


def exif(raw, orientation=1):
    metadata = Image.Exif()
    metadata[274] = orientation
    metadata[315] = "Test"
    block = metadata.tobytes()
    return raw[:2] + b"\xff\xe1" + (len(block) + 2).to_bytes(2, "big") + block + raw[2:]


def test_legacy_alias_needs_a_whole_jpeg_without_orientation_change(tmp_path):
    original = photo(1, "JPEG")
    digest = hashlib.sha256(original).hexdigest()
    path = tmp_path / "source.jpg"
    for alternate in (comment(original), exif(original), comment(exif(original))):
        path.write_bytes(alternate)
        assert page_identity.before_metadata(alternate) == page_identity.before_metadata(path) == digest
        assert path.read_bytes() == alternate
    empty_exif = original[:2] + b"\xff\xe1\x00\x08Exif\0\0" + original[2:]
    for other in (original, b"unknown", photo(1), empty_exif, exif(original, 6), exif(exif(original, 6))):
        assert not page_identity.before_metadata(other)
    assert page_identity.before_metadata(comment(photo(2, "JPEG"))) != digest


@pytest.mark.parametrize("wrap", [comment, exif])
@pytest.mark.parametrize("conflict", [True, False])
def test_legacy_internal_source_whole_file_match(local, wrap, conflict):
    folder = local.library / "drop"
    folder.mkdir(parents=True)
    a, b, c = [photo(i, "JPEG") for i in range(1, 4)]
    paths = [folder / "front.jpg", folder / "back.jpg"]
    for path, raw in zip(paths, (a, b), strict=True):
        path.write_bytes(raw)
    capture.import_cards([capture.CardScan(*paths)], local.library, "Box", preserve_sides=True)
    cols, rows = app.read_catalogue(local.library)
    rows[0].update(front_page_pixels="", back_page_pixels="")
    app.write_catalogue(local.library, cols, rows)
    options = payload([(c if conflict else a, wrap(b))], "alternating")
    assert flagged(capture_quality.check(local, options)["items"]) == ([1] if conflict else [])
    local.upload_cards(options, scan_folder=True)
    first, later = app.read_catalogue(local.library)[1]
    assert not capture.pair_flagged(first) and capture.pair_flagged(later) == conflict
    assert not page_identity.disputed(local.library, [first, later])
    # Before this check existed both rows could be published as good pairs.
    later.update(capture_checks="", note="")
    expected = {first["card_id"], later["card_id"]} if conflict else set()
    assert page_identity.disputed(local.library, [first, later]) == expected
    assert not page_identity.disputed(local.library, [dict(first, capture_source="photo"), later])
    assert [path.read_bytes() for path in paths] == [a, b]


@pytest.mark.parametrize("origin", ["device", "legacy", "manual", "unknown"])
def test_reused_crop_cannot_claim_a_quote_while_its_donor_remains_priceable(tmp_path, scans, origin):
    library = tmp_path / "library"
    # The ordinary page fixture contains the same shapes on every side.
    # Give each back a distinct statistics panel before checking a genuine substitution.
    for i, path in enumerate(scans[1::2]):
        with Image.open(path) as image:
            back = image.convert("RGB")
        back.paste("wheat", (80, 80, 696, 978))
        for y in range(125, 885, 48 + 19 * i):
            back.paste("navy", (132, y, 612 - 95 * i, y + 16))
        back.save(path, quality=98, dpi=(300, 300))
    capture.import_cards(capture.pair_scans(scans), library, "Box", preserve_sides=True)
    sets.add_set(library, "1976", "Topps Football", ["Dick Himes #303|1.59", "Howard Stevens #288|1.40"], "fixture")
    columns, (old, donor) = app.read_catalogue(library)
    old.update(front_crop_sha256="", back_crop_sha256="", triage="submit")
    for row, name, number in ((old, "HOWARD STEVENS", "288"), (donor, "DICK HIMES", "303")):
        row.update(year="1976", brand="TOPPS FOOTBALL", player=name, card_number=number,
                   read_by="Mac", read_source="device", read_front=name, read_back=name, read_number=number,
                   card_code=f"1976-TOPPSFOOTBALL-{number}-{name.split()[-1]}")
    app.write_catalogue(library, columns, [old, donor])
    assert prices.price_library(library) == (2, 2)
    columns, (old, donor) = app.read_catalogue(library)
    assert old["price_ungraded"] == "1.40" and donor["price_ungraded"] == "1.59"
    if origin == "legacy":
        old["read_source"] = ""
    elif origin in ("manual", "unknown"):
        old.update(read_by="", read_source="", price_ungraded="3.00", price_binding="",
                   price_product=prices.BY_HAND if origin == "manual" else "")
    app.write_catalogue(library, columns, [old, donor])
    replaced = library / old["back_file"]
    original = replaced.read_bytes()
    replaced.write_bytes((library / donor["back_file"]).read_bytes())
    assert page_identity.disputed(library, [old, donor]) == {old["card_id"]}
    trial = old.copy()
    prices.price_row(trial, library, redo=True)
    expected = "3.00" if origin in ("manual", "unknown") else ""
    assert trial["price_ungraded"] == expected
    for refresh in (True, False):
        with closing(app.CardApp(library, "", "")) as api:
            cards = {r["card_id"]: r for r in api.state()["cards"]}
            assert not cards[old["card_id"]]["submission_eligible"]
            assert cards[old["card_id"]]["price_ungraded"] == ("3.00" if origin == "manual" else "")
            assert cards[donor["card_id"]]["price_ungraded"] == "1.59"
            if refresh:
                assert prices.price_library(library, redo=True) == (1, 1)
            held, intact = app.read_catalogue(library)[1]
            assert held["price_ungraded"] == expected and intact["price_ungraded"] == "1.59"
            assert held["card_code"] == old["card_code"]
    replaced.write_bytes(original)
    assert prices.price_library(library, redo=True) == (2, 2)
