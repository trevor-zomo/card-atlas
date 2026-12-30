"""Loose external inputs get a byte archive without scanner or replay authority."""

import csv
import io
from contextlib import closing

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    backup,
    capture,
    evidence_checks,
    grader,
    identify,
    measurement_review,
    repairs,
    rescan_center,
    scan_backing,
    scanner_evidence,
)
from test_export_backing import page
from test_repairs import card, encoded


@pytest.fixture
def pages(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or model call")

    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    source = tmp_path / "external"
    source.mkdir()
    pair = source / "card.jpg", source / "card_b.jpg"
    for n, path in enumerate(pair, 1):
        page(n, (778, 1078)).save(path, quality=98, dpi=(300, 300), comment=b"original upload")
    return pair


@pytest.mark.parametrize("damage", ["missing", "trimmed", "working"])
def test_direct_sources_survive_review_and_changed_files_pause_grading(tmp_path, pages, damage):
    library = tmp_path / "library"
    originals = [path.read_bytes() for path in pages]

    def pause(loaded, swaps, mispaired):
        # The client can change its files while reviewing. The import must own a stable snapshot.
        for path in pages:
            path.unlink()
        return {}

    row, = capture.import_cards([capture.CardScan(*pages)], library, "Box", preserve_sides=True, on_check=pause)
    assert row["scan_pairing"] == "direct" and not row.get("capture_source") and not row.get("source_digest")
    assert not row.get("folder_originals") and not grader.archived_pair(row)
    assert len(list((library / "originals").rglob("*.jpg"))) == 2
    cid = row["card_id"]
    for side, saved in zip(("front", "back"), originals, strict=True):
        source = library / row[side + "_original"]
        assert source.read_bytes() == saved and scanner_evidence.matches(source, row[side + "_input_sha256"])
        assert (library / row[side + "_file"]).read_bytes() != saved
    with closing(app.CardApp(library, "", "")) as api:
        assert api.measure_card(cid)["scan_grade"]

    with closing(app.CardApp(library, "", "")) as api:
        api.grader_state = lambda: pytest.fail("A withheld pair reached model discovery")
        _, rows = app.read_catalogue(library)
        row, = rows
        assert row[scan_backing.MEASURE_MEDIA] and app_cards.intact_sources(library, row)
        assert api.original_image(cid, "back")
        revision = api.library_revision()
        snapshot = measurement_review.initial_sources(library, rows, {cid})
        path = library / row["back_file" if damage == "working" else "back_original"]
        saved = path.read_bytes()
        if damage == "missing":
            path.unlink()
        elif damage == "trimmed":
            path.write_bytes(saved[:-4])
        else:
            page(112, (778, 1078)).save(path, quality=95, dpi=(300, 300))
        assert api.library_revision() != revision
        assert measurement_review.initial_sources(library, rows, {cid}) != snapshot
        problem = evidence_checks.problem(library, rows, cid, grading=True)
        assert problem == "missing"  # Every original and the committed working pair have independent receipts.
        if damage == "working":
            assert app_cards.intact_originals(library, row) and not app_cards.intact_sources(library, row)
        assert not api._card_result(row, rows)["scan_grade"]
        with pytest.raises(app.ApiError):
            api.ai_grade_card(cid)
        if damage != "working":
            with pytest.raises(app.ApiError, match="original transfer"):
                api.original_image(cid, "back")
        assert app.read_catalogue(library)[1] == rows
        path.write_bytes(saved)
        assert app_cards.intact_sources(library, row)
        assert api._card_result(row, rows)["scan_grade"] and api.original_image(cid, "back")


def test_retained_pages_do_not_grant_a_direct_import_a_folder_replay(tmp_path, pages):
    library = tmp_path / "library"
    direct, = capture.import_cards(capture.pair_scans(list(pages)), library, "Box")
    again, = capture.import_cards(capture.pair_scans(list(pages)), library, "Box")
    folder, = capture.import_folder(pages[0].parent, library, "Box")
    repeat, = capture.import_folder(pages[0].parent, library, "Box")
    assert not rescan_center._exact_replay(library, direct, again)
    assert not rescan_center._exact_replay(library, folder, direct)
    assert rescan_center._exact_replay(library, folder, repeat)
    assert len(list((library / "originals").rglob("*.jpg"))) == 8
    assert not app_cards.intact_sources(library, direct | {"folder_originals": "yes"})


@pytest.mark.parametrize("kind", ["local", "local-single", "photo", "benchmark", "protected", "protected-single",
                                  "protected-mixed", "folder"])
def test_other_owners_do_not_gain_an_extra_archive(tmp_path, pages, kind):
    library = tmp_path if kind.startswith("local") else tmp_path / "library"
    mode = {"photo": kind == "photo", "protected": kind.startswith("protected")}
    if kind == "protected-mixed":
        pages = mixed_sources(library, pages, "front")
    if kind == "benchmark":
        mode["receipt"] = capture.ImportSession(library, "benchmark", pages[0].parent)
    if kind == "folder":
        row, = capture.import_folder(pages[0].parent, library, "Box")
    else:
        card = capture.CardScan(pages[0], None if kind.endswith("-single") else pages[1])
        row, = capture.import_cards([card], library, "Box", **mode)
    assert row.get("scan_pairing") != "direct"
    assert not row.get("direct_front_only")
    expected = {"protected": 2, "protected-single": 1, "protected-mixed": 2, "folder": 2}
    assert len(list((library / "originals").rglob("*.jpg"))) == expected.get(kind, 0)


def test_automatic_side_correction_moves_the_source_with_its_file(tmp_path, pages, monkeypatch):
    library = tmp_path / "library"
    monkeypatch.setattr(capture, "backs_first", lambda margins: [True])
    row, = capture.import_cards([capture.CardScan(*pages)], library, "Box")
    for original, side in zip(pages, ("back", "front"), strict=True):
        assert original.read_bytes() == (library / row[side + "_original"]).read_bytes()
        assert scanner_evidence.matches(original, row[side + "_input_sha256"])
    assert app_cards.intact_sources(library, row)


def test_changed_staging_cannot_publish_mismatched_originals(tmp_path, pages):
    library = tmp_path / "library"

    def corrupt(loaded, swaps, mispaired):
        original = loaded[0][0].source
        assert original != pages[0]
        original.write_bytes(original.read_bytes()[:-4])
        return {}

    with pytest.raises(capture.CaptureError, match="staged original"):
        capture.import_cards([capture.CardScan(*pages)], library, "Box", on_check=corrupt)
    assert not app.read_catalogue(library)[1]
    assert not list((library / "originals").rglob("*.jpg"))
    assert not list((library / "images").rglob("*.jpg"))


@pytest.mark.parametrize("shared", ["front", "back"])
@pytest.mark.parametrize("when", ["same", "earlier", "during_review"])
def test_direct_pairs_with_a_reused_page_need_an_independent_image(tmp_path, pages, shared, when):
    library = tmp_path / "library"
    alternate = tmp_path / "other.jpg"
    changed = page(2 if shared == "front" else 1, (778, 1078))
    changed.paste("teal", (130, 310, 518, 426))
    changed.save(alternate, quality=98, dpi=(300, 300))
    old = capture.CardScan(*pages)
    copy = tmp_path / "copy.jpg"
    copy.write_bytes((old.front if shared == "front" else old.back).read_bytes())
    other = capture.CardScan(copy, alternate) if shared == "front" else capture.CardScan(alternate, copy)

    def check(*args):
        if when == "during_review":
            capture.import_cards([old], library, "First")
        return {}

    if when == "earlier":
        capture.import_cards([old], library, "First")
    pairs = [old, other] if when == "same" else [other]
    capture.import_cards(pairs, library, "Box", preserve_sides=True, on_check=check)
    with closing(app.CardApp(library, "", "")) as api:
        columns, rows = app.read_catalogue(library)
        assert len(rows) == 2
        assert [capture.reused_source(r) for r in rows] == [when == "same", True]
        assert all(app_cards.intact_sources(library, r) and not r.get("duplicate") for r in rows)
        for row in rows if when == "same" else rows[1:]:
            cid = row["card_id"]
            assert not identify.needs_read(row, redo=True) and not grader.batch_eligible(row)
            assert evidence_checks.problem(library, rows, cid, grading=True) == "pair"
            with pytest.raises(app.ApiError) as blocked:
                api.measure_card(cid)
            assert blocked.value.status == 409
            # A current dispute must reject a new decision atomically.
            prior = app.read_catalogue(library)
            with pytest.raises(app.ApiError) as edit:
                api.update_card(cid, {"triage": "submit", "own_grade": "8", "price_psa8": "150"})
            assert edit.value.status == 409
            assert app.read_catalogue(library) == prior
            row.update(triage="submit", own_grade="8", price_psa8="150")
        # A library can already contain a decision from before the hold.
        # Keep it in the export without allowing it to support a grade or a gain.
        app.write_catalogue(library, columns, rows)
        queued = [r for r in app.read_catalogue(library)[1] if r.get("triage") == "submit"]
        assert len(queued) == len(pairs)
        assert all(r["own_grade"] == "8" and r["price_psa8"] == "150" for r in queued)
        submitted = list(csv.DictReader(io.StringIO(api.submission_csv().decode())))
        assert len(submitted) == len(pairs)
        assert all(not r["scan_grade"] and not r["judged_grade"] and not r["est_net_gain"] for r in submitted)


def test_distinct_backs_and_repeated_complete_pairs_stay_separate(tmp_path, pages):
    library = tmp_path / "library"
    front, back = pages
    changed = []
    for i in (1, 2):
        path = tmp_path / f"another{i}.jpg"
        page(i, (778, 1078)).save(path, quality=98, dpi=(300, 300), comment=b"another exposure")
        changed.append(path)
    pairs = [capture.CardScan(*pages), capture.CardScan(back, front), capture.CardScan(*changed)]
    rows = capture.import_cards(pairs, library, "Box", preserve_sides=True)
    assert len(rows) == 3 and not any(r.get("duplicate") or capture.pair_flagged(r) for r in rows)
    assert len({r[s + "_original"] for r in rows for s in ("front", "back")}) == 6
    assert not rescan_center._exact_replay(library, rows[0], rows[1])


@pytest.mark.parametrize("lost", ["front", "back"])
def test_swap_requires_both_working_images_before_moving_either(tmp_path, pages, lost):
    library = tmp_path / "library"
    row, = capture.import_cards([capture.CardScan(*pages)], library, "Box")
    cid = row["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        _, before = app.read_catalogue(library)
        files = {library / row[s + "_file"]: (library / row[s + "_file"]).read_bytes() for s in ("front", "back")}
        missing = library / row[lost + "_file"]
        missing.unlink()
        with pytest.raises(app.ApiError) as blocked:
            api.swap_card(cid)
        assert blocked.value.status == 409
        with pytest.raises(capture.CaptureError):
            capture.swap_sides(library, row)
        assert app.read_catalogue(library)[1] == before
        assert not missing.exists() and not list(missing.parent.glob("*.swap"))
        missing.write_bytes(files[missing])
        assert all(p.read_bytes() == data for p, data in files.items())
        api.swap_card(cid)
        swapped, = app.read_catalogue(library)[1]
        assert swapped["front_original"] == row["back_original"]
        assert app_cards.intact_sources(library, swapped)


def mixed_sources(library, pages, local):
    folder = library / "drop"
    folder.mkdir(parents=True)
    return tuple(path.rename(folder / path.name) if side == local else path
                 for path, side in zip(pages, ("front", "back"), strict=True))


@pytest.mark.parametrize("kind", ["jpg", "tif"])
@pytest.mark.parametrize("local", ["front", "back", None])
def test_direct_import_freezes_both_mixed_sources_or_the_only_front(tmp_path, pages, kind, local):
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    if kind == "tif":
        for path in pages:
            with Image.open(path) as image:
                image.save(path.with_suffix(".tif"), dpi=(300, 300))
        pages = tuple(p.with_suffix(".tif") for p in pages)
    inputs = mixed_sources(library, pages, local) if local else pages[:1]
    before = [p.read_bytes() for p in inputs]

    def review(loaded, swaps, mispaired):
        for source, staged in zip(inputs, loaded[0][:len(inputs)], strict=True):
            assert staged.source != source and staged.source.read_bytes() == source.read_bytes()
            source.unlink()
        return {}

    scan = capture.CardScan(inputs[0], inputs[1] if local else None)
    row, = capture.import_cards([scan], library, "Box", preserve_sides=True, on_check=review)
    assert row["scan_pairing"] == "direct" and bool(row.get("direct_front_only")) == (not local)
    assert not any(row.get(k) for k in ("capture_source", "source_digest", "manifest_sha256", "folder_originals"))
    assert not grader.archived_pair(row) and not rescan_center._exact_replay(library, row, row)
    with closing(app.CardApp(library, "", "")) as api:
        assert api.original_image(row["card_id"], "front")
    backup.back_up(library, copies)
    for root in (library, copies / library.name):
        current, = app.read_catalogue(root)[1]
        assert app_cards.intact_sources(root, current)
        assert len(list((root / "originals").rglob(f"*.{kind}"))) == len(inputs)
        for side, original in zip(("front", "back")[:len(inputs)], before, strict=True):
            assert (root / current[side + "_original"]).read_bytes() == original
    if not local:
        assert not row.get("back_file") and not row.get("back_original")
        assert not app_cards.intact_sources(library, row | {"direct_front_only": ""})
    (library / row["front_original"]).unlink()
    assert not app_cards.intact_sources(library, row)


def test_single_marker_does_not_release_a_pair_that_lost_its_back(tmp_path, pages):
    library = tmp_path / "library"
    single, pair = capture.import_cards([capture.CardScan(pages[0], None), capture.CardScan(*pages)],
                                        library, "Box", preserve_sides=True)
    assert app_cards.intact_originals(library, single | {"note": "Personal note"})
    for key in ("original", "input_sha256", "crop_sha256", "backing", "backing_sha256", "fragment", "fragment_sha256"):
        assert not app_cards.intact_originals(library, single | {"back_" + key: "stale"})
    damaged = pair | {"back_file": "", "direct_front_only": single["direct_front_only"], "note": "no back image"}
    assert not app_cards.intact_originals(library, damaged)
    assert not app_cards.intact_originals(library, damaged | {"back_original": "", "back_input_sha256": ""})


def test_odd_page_is_archived_but_never_assumed_to_be_an_intentional_single(tmp_path, pages):
    library = tmp_path / "library"
    row, = capture.import_cards([capture.CardScan(pages[0], None)], library, "Box", odd_pages=True, by_order=True)
    assert (library / row["front_original"]).read_bytes() == pages[0].read_bytes()
    assert not row.get("direct_front_only") and not app_cards.intact_originals(library, row)


@pytest.mark.parametrize("broken", [0, 1, 2])
def test_repair_keeps_the_direct_single_or_the_unreadable_fragments(tmp_path, pages, broken):
    library = tmp_path / "library"
    for path in pages[:broken]:
        path.write_bytes(path.read_bytes()[:80])
    sources = pages if broken == 2 else pages[:1]
    original = [path.read_bytes() for path in sources]
    scan = capture.CardScan(sources[0], sources[1] if broken == 2 else None)
    row, = capture.import_cards([scan], library, "Box", preserve_sides=True)
    assert row["scan_pairing"] == "direct" and capture.unreadable_side(row) == bool(broken)
    assert app_cards.intact_sources(library, row) == (not broken)
    names = [row[side + ("_fragment" if broken else "_original")] for side in ("front", "back")[:len(sources)]]
    with closing(app.CardApp(library, "", "")) as api:
        api.reader_state = lambda **kwargs: {"reachable": False}
        for side in (("front", "back") if broken else ("back",)):
            cid = row["card_id"]
            options = dict(card_id=cid, side=side, photo=encoded(card(17 if side == "front" else 27)),
                           version=repairs.detail(api, cid)["card"]["version"])
            preview = repairs.preview(api, options)
            repairs.apply(api, options | dict(preview=preview["preview"], verified=True))
    copies = tmp_path / "copies"
    copies.mkdir()
    backup.back_up(library, copies)
    for root in (library, copies / library.name):
        repaired, = app.read_catalogue(root)[1]
        assert repaired["capture_source"] == "photo" and not grader.archived_pair(repaired)
        assert app_cards.intact_sources(root, repaired)
        assert all((root / repaired[s + "_original"]).is_file() for s in ("front", "back"))
        assert [(root / path).read_bytes() for path in names] == original
        assert not repaired.get("direct_front_only")
        assert not app_cards.intact_sources(root, repaired | {"back_file": "", "back_original": "",
                                                              "back_input_sha256": ""})


@pytest.mark.parametrize("local", [None, "front", "back"])
@pytest.mark.parametrize("damaged", ["front", "back"])
def test_a_damaged_direct_pair_keeps_both_inputs_through_backup_and_repair(tmp_path, pages, damaged, local):
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    if local:
        pages = mixed_sources(library, pages, local)
    sides = dict(zip(("front", "back"), pages, strict=True))
    good = "back" if damaged == "front" else "front"
    exact = sides[good].read_bytes()
    fragment = sides[damaged].read_bytes()[:80]
    sides[damaged].write_bytes(fragment)

    def review(*args):
        for path in pages:
            path.unlink()
        return {}

    row, = capture.import_cards([capture.CardScan(*pages)], library, "Box", preserve_sides=True, on_check=review)
    assert row["scan_pairing"] == "direct" and capture.unreadable_side(row)
    assert not row[damaged + "_file"] and not row.get(damaged + "_original")
    assert not app_cards.intact_sources(library, row)
    backup.back_up(library, copies)
    for root in (library, copies / library.name):
        current, = app.read_catalogue(root)[1]
        assert capture.pair_flagged(current)
        assert (root / current[good + "_original"]).read_bytes() == exact
        assert (root / current[damaged + "_fragment"]).read_bytes() == fragment
        assert scanner_evidence.matches(root / current[good + "_original"], current[good + "_input_sha256"])
    cid = row["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        api.reader_state = lambda **kwargs: {"reachable": False}
        options = dict(card_id=cid, side=damaged, photo=encoded(card(17)),
                       version=repairs.detail(api, cid)["card"]["version"])
        preview = repairs.preview(api, options)
        repairs.apply(api, options | dict(preview=preview["preview"], verified=True))
        repaired, = app.read_catalogue(library)[1]
        assert app_cards.intact_sources(library, repaired) and repaired["capture_source"] == "photo"
        assert (library / repaired[good + "_original"]).read_bytes() == exact
        assert (library / repaired[damaged + "_fragment"]).read_bytes() == fragment


def test_replacing_the_conflicting_face_releases_only_that_hold(tmp_path, pages):
    library = tmp_path / "library"
    capture.import_cards([capture.CardScan(*pages)], library, "Box", preserve_sides=True)
    different = tmp_path / "different.jpg"
    card(83).save(different, dpi=(300, 300))
    conflict, = capture.import_cards([capture.CardScan(different, pages[1])], library, "Other", preserve_sides=True)
    cid = conflict["card_id"]
    with closing(app.CardApp(library, "", "")) as api:
        api.reader_state = lambda **kwargs: {"reachable": False}
        assert capture.reused_source(conflict)
        options = dict(card_id=cid, side="back", photo=encoded(card(17)),
                       version=repairs.detail(api, cid)["card"]["version"])
        with pytest.raises(app.ApiError) as refused:
            repairs.preview(api, options | {"side": "front"})
        assert refused.value.status == 409
        preview = repairs.preview(api, options)
        repairs.apply(api, options | dict(preview=preview["preview"], verified=True))
        first, repaired = app.read_catalogue(library)[1]
        assert not capture.pair_flagged(repaired) and app_cards.intact_sources(library, repaired)
        assert repaired["capture_source"] == "photo" and not repaired.get("duplicate")
        assert first["back_input_sha256"] != repaired["back_input_sha256"]
        assert (library / first["back_original"]).read_bytes() == pages[1].read_bytes()
        assert (library / conflict["back_original"]).read_bytes() == pages[1].read_bytes()


def test_an_incomplete_or_replacement_pair_does_not_dispute_an_intact_direct_pair(tmp_path, pages):
    library = tmp_path / "library"
    broken, photo = tmp_path / "bad.jpg", tmp_path / "photo.jpg"
    broken.write_bytes(b"unfinished page")
    card(88).save(photo)
    rows = capture.import_cards([capture.CardScan(*pages), capture.CardScan(broken, pages[1]),
                                 capture.CardScan(photo, pages[1], replacement=True)],
                                library, "Box", preserve_sides=True)
    assert not capture.pair_flagged(rows[0])
    assert capture.unreadable_side(rows[1]) and not capture.reused_source(rows[1])
    assert rows[2]["capture_source"] == "photo" and not rows[2].get("front_original")
