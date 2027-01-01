"""A repeated protected image can be acknowledged exactly as it was first committed."""

import base64
import io
from contextlib import closing

import pytest

from card_grading import app, capture, catalogue, protection
from test_import_publication import _service
from test_repairs import card


def pair(seed, wrapped=False):
    def image(n):
        output = io.BytesIO()
        card(n).save(output, "JPEG", quality=91, comment=b"new metadata" if wrapped else b"")
        return base64.b64encode(output.getvalue()).decode()

    return dict(front=image(seed), back=image(seed + 1))


def request(key, *cards, **options):
    return dict(batch="Box", upload_id=key, cards=list(cards), preserve_sides=True, **options)


def rows(library):
    return [{k: v for k, v in row.items() if v} for row in app.read_catalogue(library)[1]]


def media(library):
    return {path: path.read_bytes() for name in ("images", "originals")
            for path in (library / name).rglob("*") if path.is_file()}


def receipts(library):
    return dict(catalogue.review_data(library, "SELECT upload_id, files FROM upload_media"))


def stale(api, payload):
    with pytest.raises(app.ApiError, match="saved images") as error:
        api.upload_cards(payload)
    assert error.value.status == 409


@pytest.mark.parametrize("folder", [False, True])
@pytest.mark.parametrize("variant", ["exact", "wrapped", "one_side"])
def test_mixed_load_confirms_final_reuse_without_rebinding_an_earlier_upload(tmp_path, folder, variant):
    prior = request("prior", pair(10))
    donor = request("donor", pair(20), protected=True)
    repeat = pair(20, wrapped=variant == "wrapped")
    if variant == "one_side":
        repeat["back"] = pair(30)["back"]
    incoming = request("current", pair(40), repeat)
    if folder:
        incoming.update(scan_pairing="named", preserve_sides=False)
    with closing(_service(tmp_path)) as api:
        api.upload_cards(prior)
        api.update_card("Box-0001", {"player": "Robin Soto", "value": "77"})
        api.upload_cards(donor)
        before, files, proofs = rows(tmp_path), media(tmp_path), receipts(tmp_path)
        api.upload_cards(incoming, scan_folder=folder)
        saved = rows(tmp_path)
        assert saved[:2] == before and saved[0]["value"] == "77.00"
        assert not saved[2].get("protection") and saved[3]["protection"] == protection.REUSED
        assert all(path.read_bytes() == data for path, data in files.items())
        assert all(receipts(tmp_path)[key] == value for key, value in proofs.items())
        result = api.upload_cards(incoming, scan_folder=folder)
        assert result["already_added"] and result["card_ids"] == ["Box-0003", "Box-0004"]
        for original in (prior, donor):
            assert api.upload_cards(original)["already_added"]
        with pytest.raises(app.ApiError) as error:
            api.upload_cards(incoming | {"protected": True}, scan_folder=folder)
        assert error.value.status == 412
        assert rows(tmp_path) == saved
        assert sorted(catalogue.review_data(tmp_path, "SELECT quantity FROM activity WHERE kind='add'")) == [
            (1,), (1,), (2,)
        ]


def test_new_declaration_does_not_rebind_prior_receipt_even_if_the_old_card_becomes_held(tmp_path):
    old = request("old", pair(11))
    other = request("other", pair(21))
    donor = request("donor", pair(11, wrapped=True), protected=True)
    with closing(_service(tmp_path)) as api:
        api.upload_cards(old)
        api.upload_cards(other)
        previous, proofs = rows(tmp_path), receipts(tmp_path)
        api.upload_cards(donor)
        now = rows(tmp_path)
        assert now[0]["protection"] == protection.REUSED
        assert now[1] == previous[1] and now[2]["protection"] == protection.MANUAL
        assert all(receipts(tmp_path)[key] == value for key, value in proofs.items())
        stale(api, old)
        for payload in (other, donor):
            assert api.upload_cards(payload)["already_added"]
        assert rows(tmp_path) == now


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("cut", ["export", "response"])
@pytest.mark.usefixtures("csv_mirror")
def test_reopened_reused_upload_replays_once_after_lost_response(tmp_path, monkeypatch, named, cut):
    source = request("source", pair(1), protected=True)
    incoming = request("again" if named else "", pair(1, wrapped=True))

    def interrupt(*args, **kwargs):
        raise OSError("lost response")

    with closing(_service(tmp_path)) as api:
        api.upload_cards(source)
        with monkeypatch.context() as patch, pytest.raises(OSError, match="lost response"):
            if cut == "export":
                patch.setattr(catalogue, "export_csv", interrupt)
            else:
                patch.setattr(api, "_added", interrupt)
            api.upload_cards(incoming)
    with closing(_service(tmp_path)) as api:
        restored = rows(tmp_path)
        assert len(restored) == 2 and restored[1]["protection"] == protection.REUSED
        files = media(tmp_path)
        result = api.upload_cards(incoming)
        if named:
            assert result["already_added"] and result["card_ids"] == ["Box-0002"]
        else:
            assert result == capture.ALREADY_ADDED
        assert not catalogue.review_data(tmp_path, "SELECT slot FROM import_publications")
        assert api.upload_cards(source)["already_added"]
        assert rows(tmp_path) == restored and media(tmp_path) == files


@pytest.mark.parametrize("change", ["protection", "front_input_sha256", "crop"])
def test_receipt_for_reused_capture_rejects_a_later_edit(tmp_path, change):
    incoming = request("copy", pair(2))
    with closing(_service(tmp_path)) as api:
        api.upload_cards(request("donor", pair(2), protected=True))
        api.upload_cards(incoming)
        assert api.upload_cards(incoming)["already_added"]
        columns, saved = app.read_catalogue(tmp_path)
        if change == "crop":
            path = tmp_path / saved[-1]["front_file"]
            path.write_bytes(path.read_bytes()[:-1])
        else:
            saved[-1][change] = "" if change == "protection" else "0" * 64
            capture.write_catalogue(tmp_path / "cards.csv", columns, saved)
        stale(api, incoming)
        assert len(rows(tmp_path)) == 2


@pytest.mark.parametrize("fault", ["binding", "commit"])
def test_cannot_publish_an_unrelated_change_or_leave_a_receipt_on_rollback(tmp_path, monkeypatch, fault):
    source = request("donor", pair(3), protected=True)
    incoming = request("again", pair(3), pair(8))
    with closing(_service(tmp_path)) as api:
        api.upload_cards(source)
        before = rows(tmp_path), media(tmp_path), receipts(tmp_path)
        original = protection.mark_repeats if fault == "binding" else catalogue.mark_import

        def interrupt(*args, **kwargs):
            original(*args, **kwargs)
            if fault == "binding":
                args[1][-1]["front_input_sha256"] = "0" * 64
            else:
                raise OSError("commit failed")

        with monkeypatch.context() as patch:
            if fault == "binding":
                patch.setattr(protection, "mark_repeats", interrupt)
            else:
                patch.setattr(catalogue, "mark_import", interrupt)
            with pytest.raises(capture.CaptureError if fault == "binding" else OSError):
                api.upload_cards(incoming)
        assert not catalogue.upload_receipt(tmp_path, "again")
        assert not catalogue.review_data(tmp_path, "SELECT slot FROM import_publications")
        assert (rows(tmp_path), media(tmp_path), receipts(tmp_path)) == before
        assert api.upload_cards(source)["already_added"]
        api.upload_cards(incoming)
        assert api.upload_cards(incoming)["already_added"]


def test_unacknowledged_reuse_still_checks_settings_and_capture_fields(tmp_path, monkeypatch):
    source = request("donor", pair(9), protected=True)
    incoming = request("", pair(9))

    def interrupt(*args):
        raise OSError("lost response")

    with closing(_service(tmp_path)) as api:
        api.upload_cards(source)
        with monkeypatch.context() as patch, pytest.raises(OSError, match="lost response"):
            patch.setattr(api, "_added", interrupt)
            api.upload_cards(incoming)
        with pytest.raises(capture.CaptureError, match="cards or settings changed"):
            api.upload_cards(incoming | {"protected": True})
        columns, saved = app.read_catalogue(tmp_path)
        assert saved[-1]["protection"] == protection.REUSED
        saved[-1]["protection"] = ""
        capture.write_catalogue(tmp_path / "cards.csv", columns, saved)
        with pytest.raises(capture.CaptureError, match="cards or settings changed"):
            api.upload_cards(incoming)
        saved[-1]["protection"] = protection.REUSED
        capture.write_catalogue(tmp_path / "cards.csv", columns, saved)
        assert api.upload_cards(incoming) == capture.ALREADY_ADDED
        assert not catalogue.review_data(tmp_path, "SELECT slot FROM import_publications")
        assert len(rows(tmp_path)) == 2
