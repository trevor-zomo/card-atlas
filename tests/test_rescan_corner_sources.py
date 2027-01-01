"""A saved group result cannot identify which of two displayed captures supplied a tip."""

import pytest

from card_grading import activity, app_cards, rescan_center, scan_backing, scanner_evidence
from card_grading.app_settings import read_catalogue, write_catalogue
from test_device_review import request
from test_export_backing import api as offline_fixture
from test_lateral_alignment import _capture

service = offline_fixture
URL = "/api/rescans/alignment?target_id=Box-0001&card_id=Box-0002"
TIPS = ["tl", "tr", "bl", "br"]


@pytest.fixture
def linked(service):
    root = service.library
    root.mkdir(exist_ok=True)
    # The first two backs show four tips but have just 4 and 5 px of
    # retained trailing clearance. The third has 6 px (over 0.5 mm)
    # even though its JPEG also includes unverified extra rows.
    rows = [_capture(root, 1, (0, 0), back_extra=114), _capture(root, 2, (-9, 14), back_extra=113),
            _capture(root, 3, (3, -4), back_extra=112)]
    for row in rows[1:]:
        row.update(duplicate="rescan", same_as=rows[0]["card_id"])
    write_catalogue(root, list(rows[0]), rows)
    fields, rows = read_catalogue(root)
    app_cards.measure_centering(root, rows, rows)
    write_catalogue(root, fields, rows)
    return read_catalogue(root)[1]


def _opened(service, path=URL):
    status, result = request(service, path + "&corner_sources=1")
    assert status == 200
    return result


def test_only_an_explicit_request_runs_the_optional_measurements(service, linked, monkeypatch):
    def forbidden(*args):
        pytest.fail("An ordinary alignment must not inspect the corners")

    monkeypatch.setattr(rescan_center, "_corner_sources", forbidden)
    ordinary = rescan_center.alignment(service, linked[1]["card_id"], linked[0]["card_id"])
    assert set(ordinary) == {"half_turn", "lateral_print", "lateral_versions"}
    for query in ("", "&corner_sources=0", "&corner_sources=01", "&corner_sources=1&corner_sources=0"):
        assert request(service, URL + query) == (200, ordinary)


def test_linked_pair_reports_its_own_verified_corners_outside_the_write_lock(service, linked, monkeypatch):
    assert all(set(r[scan_backing.COLUMN].split("|")) == scan_backing.SITES for r in linked)
    before = {p: scanner_evidence.file_stamp(p) for p in service.library.rglob("*") if p.is_file()}
    original = rescan_center._corner_capture

    def checked(*args):
        assert not service.lock._entered.stack
        return original(*args)

    monkeypatch.setattr(rescan_center, "_corner_capture", checked)
    response = _opened(service)
    detail = response.pop("corner_sources")
    assert request(service, URL) == (200, response)
    assert response["lateral_versions"] == {"target": activity.version(linked[0]), "scan": activity.version(linked[1])}
    assert set(detail) == {"target", "scan", "version"} and detail["version"] == 1
    for role, row, extra in (("target", linked[0], 114), ("scan", linked[1], 113)):
        assert detail[role] == {
            "front": dict(measured=TIPS, backed=TIPS, review=[], extra_rows=0, image_sha256=row["front_crop_sha256"]),
            "back": dict(measured=TIPS, backed=["tl", "tr"], review=["bl", "br"], extra_rows=extra,
                         image_sha256=row["back_crop_sha256"]),
        }
    other = _opened(service, URL.replace("0002", "0003"))["corner_sources"]
    assert other["target"] == detail["target"]
    assert other["scan"]["back"] == dict(measured=TIPS, backed=TIPS, review=[], extra_rows=112,
                                         image_sha256=linked[2]["back_crop_sha256"])
    assert "corner_sources" not in _opened(service, URL.replace("0001", "0003"))
    assert before == {p: scanner_evidence.file_stamp(p) for p in service.library.rglob("*") if p.is_file()}


def test_native_sites_follow_the_turned_face_and_quarter_turns_withhold_the_report(service, linked):
    scan = linked[1]["card_id"]
    service.rotate_card(scan, "back", 180)
    first = _opened(service)
    assert first["half_turn"] == ["back"]
    capture = first["corner_sources"]["scan"]
    assert capture["back"]["backed"] == ["bl", "br"] and capture["back"]["review"] == ["tl", "tr"]
    assert capture["back"]["image_sha256"] != linked[1]["back_crop_sha256"]
    assert capture["front"]["backed"] == TIPS
    service.rotate_card(scan, "front", 90)
    assert "corner_sources" not in _opened(service)


@pytest.mark.parametrize("change", ["stale", "separate", "unsupported", "missing", "protected", "misaligned"])
def test_unverified_sources_never_claim_coverage(service, linked, change, monkeypatch):
    root = service.library
    scan = linked[1]
    if change == "stale":
        # A participant outside the displayed pair also has to retain its receipt.
        linked[2][scan_backing.MEASURE_MEDIA] = "0" * 64
    elif change == "separate":
        scan.update(duplicate="", same_as="")
    elif change == "unsupported":
        scan["capture_source"] = "photo"
    elif change == "missing":
        (root / scan["back_original"]).unlink()
    elif change == "protected":
        marker = root / ".scan_requests/protected" / (scan["source_digest"] + ".json")
        marker.parent.mkdir(parents=True, exist_ok=True)
        scanner_evidence.atomic_json(marker, {"protected": True, "source_digest": scan["source_digest"]})
    else:
        monkeypatch.setattr(rescan_center, "_compare_sources", lambda *a: {"half_turn": [], "unaligned": ["back"]})
    write_catalogue(root, list(scan), linked)
    monkeypatch.setattr(rescan_center, "_corner_capture", lambda *a: pytest.fail("Do not measure these files"))
    assert "corner_sources" not in _opened(service)


def test_a_crop_changed_during_the_optional_read_withdraws_both_hints(service, linked, monkeypatch):
    original = rescan_center._corner_capture

    def changed(library, row):
        data = original(library, row)
        path = library / row["back_file"]
        replacement = path.with_suffix(".new")
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
        return data

    monkeypatch.setattr(rescan_center, "_corner_capture", changed)
    assert _opened(service) == {"half_turn": []}
