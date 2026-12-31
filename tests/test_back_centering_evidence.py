"""Back-centering limits and saved duplex evidence in a two-pass review."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    condition,
    duplicates,
    grader,
    measurement_review,
    prices,
    scan_backing,
    scanner_evidence,
)
from card_grading.centering import Centering
from synthetic_surround import textured_backing
from test_f97_media_and_prior_guards import (
    CODE,
    FIELDS,
    OWNER,
    PEER,
    _back_centered_pair,
    _by_id,
    _complementary_passes,
    _open_app,
)
from test_f97_media_and_prior_guards import _stub_external as _stub_external

CAP = condition.BACK_CENTERING_GRADE


def _reading(left):
    wear = dict.fromkeys(condition.CORNERS, 0.04)
    front = condition.Look(Centering(100, 100, 100, 100), "", wear | {"top-left": 0.16, "top-right": 0.16}, {}, {})
    back = condition.Look(Centering(left, 300 - left, 100, 100), "", wear, {}, {})
    return condition.assess_looks({"front": front, "back": back}, [600], False).columns()


def test_same_note_and_grade_do_not_conceal_a_weaker_back_limit():
    above, below, combined = map(_reading, (271, 269, 267))
    assert above["condition_note"] == below["condition_note"]
    assert above["condition_grade"] == below["condition_grade"] == combined["condition_grade"] == "8"
    assert above[CAP] == "8" and below[CAP] == combined[CAP] == "9"
    assert measurement_review._weaker_condition(above, combined, include_grade=False)
    assert not measurement_review._weaker_condition(below, combined, include_grade=False)
    assert scan_backing.assessment_key({}, above) != scan_backing.assessment_key({}, below)
    assert grader.measurement_seal("pair", {}, above) != grader.measurement_seal("pair", {}, below)


@pytest.mark.parametrize("left,expected", [(225, ""), (226, "9"), (270, "9"), (271, "8")])
def test_back_limit_uses_unrounded_measurement(left, expected):
    assert _reading(left).get(CAP, "") == expected


@pytest.mark.parametrize("unavailable", [{}, {"condition_grade": ""}, {scan_backing.COLUMN: "unverified"}])
def test_unresolved_legacy_limit_requires_review_even_when_wear_masks_the_difference(unavailable):
    legacy = _reading(271) | unavailable
    legacy.pop(CAP)
    assert scan_backing.assessment_key({}, legacy) == scan_backing.assessment_key({}, legacy | {CAP: ""})
    assert measurement_review.row_binding(legacy) == measurement_review.row_binding(legacy | {CAP: ""})
    assert measurement_review._weaker_condition(legacy, _reading(269), include_grade=False)
    assert not measurement_review._weaker_condition(legacy, _reading(271), include_grade=False)


@pytest.mark.parametrize("left,limit,intact", [(269, "9", True), (271, "8", True), (269, "9", False)])
def test_worn_legacy_90_10_requires_a_matching_original_to_allow_a_grade_9_back(tmp_path, left, limit, intact):
    owner, peer = _complementary_passes(tmp_path, (left, 265), worn=True)
    assert owner["condition_grade"] == "8" and "back off centre (90/10" in owner["condition_note"]
    assert owner.pop(CAP) == limit
    # Recreate the receipt issued before the separate back limit existed.
    media = scan_backing.MEASURE_MEDIA
    source = grader.measurement_source(tmp_path, owner)
    owner[media] = grader.measurement_seal(source, owner, owner) if intact else "b" * 64
    peer.update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app.write_catalogue(tmp_path, [], [owner, peer])
    before = app.read_catalogue(tmp_path)[1]
    with closing(_open_app(tmp_path)) as api:
        run = api.measure_card(OWNER)["measurement_run"]
        change, = measurement_review._load(tmp_path, run["id"])["changes"]
        assert change["before"][OWNER][media] == owner[media] and not change["before"][OWNER][CAP]
        assert change["after"][CAP] == "9" and change["after"]["condition_grade"] == "8"
        assert change["after"]["corner_wear"] == owner["corner_wear"]
        decision = dict(action="apply", run_id=run["id"], card_ids=[OWNER])
        if limit == "8" or not intact:
            assert run["protected"] == 1
            with pytest.raises(app.ApiError) as err:
                measurement_review.decide(api, decision)
            assert err.value.status == 409 and app.read_catalogue(tmp_path)[1] == before
            return
        assert run["pending"] == 1
        measurement_review.decide(api, decision)
        saved = _by_id(tmp_path)[OWNER]
        assert saved[CAP] == "9" and saved["scan_grade"] == "8"
        assert saved["corners_seen"] == saved["back_corners_seen"] == "4"
        measurement_review.decide(api, decision | {"action": "undo"})
        restored = _by_id(tmp_path)[OWNER]
        assert not restored[CAP] and restored[media] == owner[media]


def _archived_pass(library, number, left):
    folder = library / f"pass-{number}"
    folder.mkdir()
    pages = []
    for index, image in enumerate(_back_centered_pair(left, seed=70 + number), 1):
        # No surround at the leading edge. The second pass supplies the opposite corners.
        frame = textured_backing((2592, 2362), index * 182 + number)
        paper = image.crop((56, 56, 1556, 2156))
        if number == 2:
            paper = paper.transpose(Image.Transpose.ROTATE_180)
        frame.paste(paper, (546 + 3 * number, 0))
        jpeg = folder / f"page_{index:04d}.jpg"
        tiff = jpeg.with_suffix(".tif")
        frame.save(jpeg, quality=100, subsampling=1)
        with Image.open(jpeg) as saved:
            saved.save(tiff, dpi=(600, 600))
        pages.append(dict(page=index, side="front" if index == 1 else "back", transfer="JPEG",
                          expected_lines=2362, received_lines=2362, width=2592, jpeg_lines=2362,
                          bytes=jpeg.stat().st_size, sha256=scanner_evidence.digest(jpeg),
                          tiff_sha256=scanner_evidence.digest(tiff)))

    driver = dict(backend="epsonds-card-v1", mode="overscan-end", speed="default",
                  advertised_modes=["native", "overscan-end"], overscan_requested=True,
                  verified_window_px=[1251, 0, 2592, 2362], verified_dpi=600, verified_color_bits=24,
                  settings={"tl-x": 0, "tl-y": 0, "br-x": 110, "br-y": 100, "resolution": 600,
                            "adf-crp": 0, "adf-skew": 0}, pages=pages)
    scanner_evidence.atomic_json(folder / "sane.json", driver)
    load = scanner_evidence.archive(folder, library, {})
    assert load.supports_margins()
    row, = capture.import_cards(capture.pair_scans(list(load.pages)), library, "Box1", dpi=600,
                                transfer=load, load_id=load.key, preserve_sides=True)
    row.update(status="ok", read_by="hand", card_code=CODE, **FIELDS)
    assert app_cards.intact_sources(library, row)
    return row


@pytest.mark.parametrize("left, prior, expected", [
    (271, "peer", 8), (271, "owner", 8), (271, "both", 8),  # 90.33%, printed as 90/10 or 10/90
    (274, "peer", 8), (269, "peer", 9),  # 91.33% and 89.67% controls
])
def test_unchanged_back_limit_can_gain_corners(tmp_path, left, prior, expected):
    library = tmp_path / "lib"
    library.mkdir()
    app.save_settings(library, {"auto": False, "notify": False})
    owner, peer = [_archived_pass(library, i, left) for i in (1, 2)]
    assert (owner["card_id"], peer["card_id"]) == (OWNER, PEER)
    for key, row in (("owner", owner), ("peer", peer)):
        if prior in (key, "both"):
            app_cards.measure_centering(library, [row], [row])
            assert prices.recorded_condition(row) == expected
            assert (row["corners_seen"], row["back_corners_seen"]) == ("2", "2")
    peer.update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app.write_catalogue(library, [], [owner, peer])
    with closing(_open_app(library)) as api:
        run = api.measure_card(OWNER)["measurement_run"]
        change, = measurement_review._load(library, run["id"])["changes"]
        after = change["after"]
        assert (after["corners_seen"], after["back_corners_seen"]) == ("4", "4")
        assert prices.recorded_condition(owner | after) == prices.recorded_condition(peer | after) == expected
        if change["state"] != "saved":
            assert change["state"] == "pending", change["reason"]
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
    saved = _by_id(library)[OWNER]
    assert prices.recorded_condition(saved) == expected
    assert saved["scan_grade"] == saved[CAP] == str(expected)
    assert (saved["corners_seen"], saved["back_corners_seen"]) == ("4", "4")


def test_archived_preview_must_supply_complete_new_evidence_on_both_scans(tmp_path):
    owner, peer = [_archived_pass(tmp_path, i, 271) for i in (1, 2)]
    app_cards.measure_centering(tmp_path, [owner], [owner])
    peer.update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app.write_catalogue(tmp_path, [], [owner, peer])
    group = app.read_catalogue(tmp_path)[1]
    change = measurement_review._change(tmp_path, group, 600)
    assert change["state"] == "pending", change["reason"]
    assert not measurement_review._cut_preview_outdated(tmp_path, change, group)
    for field in (CAP, "condition_grade", scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA):
        after = change["after"].copy()
        assert after.pop(field)
        assert measurement_review._cut_preview_outdated(tmp_path, change | {"after": after}, group), field
        after[field] = ""
        assert measurement_review._cut_preview_outdated(tmp_path, change | {"after": after}, group), field
    for value in ("9", "invalid"):
        changed = change | {"after": change["after"] | {CAP: value}}
        assert measurement_review._cut_preview_outdated(tmp_path, changed, group)
    for scan in group:
        damaged = [s | {"front_backing": ""} if s is scan else s for s in group]
        assert measurement_review._cut_preview_outdated(tmp_path, change, damaged)


def test_verified_legacy_90_10_can_gain_corners_without_raising_the_limit(tmp_path):
    owner, peer = [_archived_pass(tmp_path, i, 271) for i in (1, 2)]
    app_cards.measure_centering(tmp_path, [peer], [peer])
    assert peer.pop(CAP) == "8"
    source = grader.measurement_source(tmp_path, peer)
    peer[scan_backing.MEASURE_MEDIA] = grader.measurement_seal(source, peer, peer)
    scan_backing.bind_assessment([peer], peer)
    assert prices.recorded_condition(peer) == 8 and app_cards.intact_measure_media(tmp_path, peer)
    peer.update(same_as=OWNER, duplicate=duplicates.RESCAN)
    app.write_catalogue(tmp_path, [], [owner, peer])
    with closing(_open_app(tmp_path)) as api:
        run = api.measure_card(OWNER)["measurement_run"]
        if run["pending"]:
            measurement_review.decide(api, dict(action="apply", run_id=run["id"], card_ids=[OWNER]))
    for saved in _by_id(tmp_path).values():
        assert saved[CAP] == saved["scan_grade"] == "8"
        assert saved["corners_seen"] == saved["back_corners_seen"] == "4"
