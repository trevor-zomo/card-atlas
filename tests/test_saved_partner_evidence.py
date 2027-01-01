"""Partner evidence follows a page through import, relabeling and partial repairs."""

import base64
import io

import pytest
from PIL import Image

from card_grading import app, capture, capture_quality, evidence_checks, page_identity, repairs
from test_folder_integrity import local as local
from test_folder_integrity import photo
from test_paper_pair_identity import comment, flagged, payload


def alternative(data, turn):
    if not turn:
        return comment(data)
    output = io.BytesIO()
    with Image.open(io.BytesIO(data)) as image:
        image.transpose(Image.Transpose.ROTATE_90).save(output, "PNG", dpi=(150, 150))
    return output.getvalue()


def add(api, pair, *, kind="paper", layout="named"):
    request = payload([pair], layout)
    if kind == "protected":
        request["protected"] = True
    if kind == "photo":
        del request["scan_pairing"]
    api.upload_cards(request, scan_folder=kind != "photo")
    return app.read_catalogue(api.library)[1][-1]


def retake(api, cid, side, data):
    api.reader_state = lambda **_: {"reachable": False}
    args = dict(card_id=cid, version=repairs.detail(api, cid)["card"]["version"],
                photo=base64.b64encode(data).decode(), side=side)
    return repairs.apply(api, args | dict(verified=True, preview=repairs.preview(api, args)["preview"]))


@pytest.mark.parametrize("kind", ["paper", "protected", "photo", "marked", "retaken"])
@pytest.mark.parametrize("route,turn", [("named", True), ("alternating", False)])
@pytest.mark.parametrize("use_crop", [True, False])
def test_new_import_reuses_a_side_even_when_its_donor_is_held(local, kind, route, turn, use_crop):
    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    donor = add(local, (a, b), kind=kind)
    if kind == "marked":
        local.update_card(donor["card_id"], {"protection": "manual"})
    if kind == "retaken":
        retake(local, donor["card_id"], "front", d)
    raw = local.image(donor["back_file"], None)[0] if use_crop else b
    opts = payload([(c, alternative(raw, turn))], route)
    assert flagged(capture_quality.check(local, opts)["items"]) == [1]
    local.upload_cards(opts, scan_folder=True)
    first, second = app.read_catalogue(local.library)[1]
    assert not capture.pair_flagged(first)
    assert capture.pair_flagged(second) and not second.get("duplicate")
    assert evidence_checks.problem(local.library, [first, second], second["card_id"]) == "pair"
    assert not page_identity.disputed(local.library, [first, second])


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("kind", ["marked", "photo"])
def test_prior_accepted_problem_does_not_disappear_with_a_label_or_camera_side(local, which, kind):
    a, b, c = [photo(i, "JPEG") for i in range(1, 4)]
    add(local, (a, b))
    add(local, (c, comment(b)))
    columns, rows = app.read_catalogue(local.library)
    rows[1].update(capture_checks="", note="")
    app.write_catalogue(local.library, columns, rows)
    ids = {r["card_id"] for r in rows}
    assert page_identity.disputed(local.library, rows) == ids
    if kind == "marked":
        local.update_card(rows[which]["card_id"], {"protection": "manual"})
    else:
        rows[which]["capture_source"] = "photo"
        app.write_catalogue(local.library, columns, rows)
    current = app.read_catalogue(local.library)[1]
    assert page_identity.disputed(local.library, current) == ids
    assert evidence_checks.problem(local.library, current, rows[1 - which]["card_id"], grading=True) == "pair"


@pytest.mark.parametrize("use_crop", [True, False])
def test_repair_must_replace_the_disputed_face(local, use_crop):
    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    donor = add(local, (a, b))
    raw = local.image(donor["back_file"], None)[0] if use_crop else b
    target = add(local, (c, comment(raw)))["card_id"]
    with pytest.raises(app.ApiError, match="reuses a page"):
        retake(local, target, "front", d)
    assert capture.pair_flagged(app.read_catalogue(local.library)[1][1])
    retake(local, target, "back", d)
    rows = app.read_catalogue(local.library)[1]
    assert not any(capture.pair_flagged(r) for r in rows)
    assert not page_identity.disputed(local.library, rows)


@pytest.mark.parametrize("working", [False, True])
def test_unsealed_substitution_is_still_visible_after_an_unrelated_repair(local, working):
    a, b, c, d, e = [photo(i, "JPEG") for i in range(1, 6)]
    target = add(local, (a, b))
    donor = add(local, (c, d))
    retake(local, donor["card_id"], "front", e)
    _, rows = app.read_catalogue(local.library)
    rows[0].update(scan_pairing="direct", folder_originals="", back_crop_sha256="")
    rows[1]["capture_checks"] = '[{"code":"pair","side":""}]'
    path = local.library / target["back_file"]
    previous = path.read_bytes()
    assert not page_identity.disputed(local.library, rows)
    path.write_bytes((local.library / donor["back_file"]).read_bytes() if working else d)
    assert page_identity.disputed(local.library, rows) == {target["card_id"]}
    path.write_bytes(previous)
    assert not page_identity.disputed(local.library, rows)


def test_photo_without_a_public_original_keeps_the_identity_of_the_retake(local, tmp_path):
    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    # The low-level internal import retains the older unarchived photo contract.
    # New app uploads have their own original and must satisfy the same pair check below.
    front, back = tmp_path / "front.jpg", tmp_path / "back.jpg"
    front.write_bytes(a)
    back.write_bytes(b)
    capture.import_cards([capture.CardScan(front, back)], local.library, "Box", preserve_sides=True, photo=True)
    donor, = app.read_catalogue(local.library)[1]
    assert not donor.get("front_original") and not donor.get("back_original")
    retake(local, donor["card_id"], "back", d)
    again = add(local, (c, alternative(d, True)))
    assert capture.pair_flagged(again)
    row = app.read_catalogue(local.library)[1][0]
    assert not row.get("back_original")
    assert row["back_page_pixels"].startswith(row["back_input_sha256"] + ":")


def test_photo_upload_keeps_the_archived_retake_and_original_while_checking_the_same_pair(local):
    a, b, c, d = [photo(i, "JPEG") for i in range(1, 5)]
    donor = add(local, (a, b), kind="photo")
    retake(local, donor["card_id"], "back", d)
    again = add(local, (c, alternative(d, True)))
    assert capture.pair_flagged(again)
    row = app.read_catalogue(local.library)[1][0]
    assert (local.library / donor["back_original"]).read_bytes() == b
    assert (local.library / row["front_original"]).read_bytes() == a
    assert (local.library / row["back_original"]).read_bytes() == d
    assert row["back_page_pixels"].startswith(row["back_input_sha256"] + ":")
