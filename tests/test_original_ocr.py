"""Use a proven first-generation JPEG for local OCR without replacing the saved working face."""

import contextlib
import copy
import hashlib
import io

import pytest
from PIL import Image, ImageDraw

from card_grading import app, capture, identity_drafts, local_reader, match_evidence, reader_pipe, scans, strict_jpeg
from test_device_review import api as fixture_api
from test_local_reader import PAIR, plan, post, rows, wait

service = fixture_api


def _named(root, row, side="front", *, dpi=300, edge="top", extra=None, trailer=b"", change=False):
    row.update(dpi=str(dpi), capture_source="scanner", scan_pairing="named", folder_originals="yes")
    original = root / "originals" / row["batch"] / f"A-0001_source_{1 if side == 'front' else 2}.jpg"
    original.parent.mkdir(parents=True, exist_ok=True)
    working = root / row[side + "_file"]
    front = side == "front"
    pixels = Image.new("RGB", (5 * dpi // 2, 7 * dpi // 2), "wheat" if front else "maroon")
    draw = ImageDraw.Draw(pixels)
    for i in range(71):
        draw.line((0, i * 9, pixels.width - 5, i * 9 + 56), fill="#cf0630", width=2)
    if front:
        draw.ellipse((dpi, dpi, 2 * dpi, 3 * dpi), fill="#102545")
    else:
        draw.rectangle((10, 10, dpi, 2 * dpi), fill="white")
    if edge:
        scans.mark_edge(pixels, edge)
    opts = dict(quality=95, dpi=(dpi, dpi), comment=pixels.info.get("comment", b""))
    pixels.save(original, **opts, **(extra or {}))
    if trailer:
        original.write_bytes(original.read_bytes() + trailer)
    with Image.open(original) as source:
        crop = source.convert("RGB")
    if change:
        ImageDraw.Draw(crop).rectangle((201, 202, 228, 240), fill="black")
    crop.save(working, **opts)
    assert working.read_bytes() != original.read_bytes()
    row[side + "_original"] = str(original.relative_to(root))
    row[side + "_input_sha256"] = hashlib.sha256(original.read_bytes()).hexdigest()
    row[side + "_crop_sha256"] = hashlib.sha256(working.read_bytes()).hexdigest()
    return original, working


@pytest.fixture
def decode(monkeypatch):
    calls = []

    def check(data, size, *, required):
        with Image.open(io.BytesIO(data)) as source:
            source.load()
            assert required and source.size == size
        calls.append(size)

    monkeypatch.setattr(strict_jpeg, "verify", check)
    return calls


@pytest.mark.parametrize("mutation", ["none", "source", "crop", "repeat"])
def test_only_local_recognition_sees_the_unchanged_source(service, monkeypatch, decode, mutation, tmp_path_factory):
    api = service
    api.mac_reader = api.library / "fixture-reader"
    directory = tmp_path_factory.mktemp("named")
    incoming = directory / "incoming"
    incoming.mkdir()
    for side in ("front", "back"):
        fixture = {"batch": "A", side + "_file": f"{side}.jpg"}
        source, _ = _named(directory, fixture, side)
        source.rename(incoming / f"pair_{side}.jpg")
    row, = capture.import_folder(incoming, api.library, "Box")
    assert row["scan_pairing"] == "named"
    pairs = [(api.library / row[s + "_original"], api.library / row[s + "_file"]) for s in ("front", "back")]
    originals, working = (tuple(pair[i].read_bytes() for pair in pairs) for i in (0, 1))
    assert all(a != b for a, b in zip(originals, working, strict=True))
    seen = []

    @contextlib.contextmanager
    def session(*args):
        class Reader:
            def read(self, front, back):
                seen.append((front, back))
                if mutation in ("source", "crop"):
                    pairs[1][int(mutation == "crop")].write_bytes(b"changed while reading")
                return "identify", copy.deepcopy(PAIR)

        yield Reader()

    monkeypatch.setattr(reader_pipe, "session", session)
    if mutation == "repeat":
        monkeypatch.setattr(local_reader, "_repeated", lambda *args, saved=False: not saved and args == originals)
    body = plan(api, "Box")
    body["targets"] = [t for t in body["targets"] if t["card_id"] == row["card_id"]]
    assert body["targets"], api.state()["identity_queue"]
    assert post(api, body=body)[0] == 200
    job = wait(api)
    assert seen == ([] if mutation == "repeat" else [originals])
    assert len(decode) >= 2
    after = next(r for r in rows(api) if r["card_id"] == row["card_id"])
    if mutation == "none":
        assert "1 identified" in job.message and after["price_ungraded"] == "2.50"
        assert after["read_by"] == "Mac" and after["player"] == "PETE ROSE"
        assert not after.get("scan_grade") and not after.get("image_revision")
    else:
        assert not after.get("player") and not after.get("price_ungraded")
        if mutation == "repeat":
            draft = identity_drafts.records(api.library)[row["card_id"]]
            assert draft["reading"]["read_warning"] == match_evidence.REPEATED_FACE
            assert not draft["suggestions"] and draft["source"] == "Image check"
        else:
            assert not job.card_ids and not identity_drafts.records(api.library)
    for index, (original, crop) in enumerate(pairs):
        if index == 0 or mutation != "source":
            assert original.read_bytes() == originals[index]
        if index == 0 or mutation != "crop":
            assert crop.read_bytes() == working[index]


@pytest.mark.parametrize(("dpi", "edge"), [(300, "right"), (600, "bottom"), (600, "left")])
def test_first_generation_requires_exact_reproduction(tmp_path, decode, dpi, edge):
    row = dict(batch="A", front_file="working.jpg")
    source, crop = _named(tmp_path, row, dpi=dpi, edge=edge)
    assert local_reader._reader_face(tmp_path, row, "front", crop.read_bytes()) == source.read_bytes()
    assert decode == [(5 * dpi // 2, 7 * dpi // 2)]


@pytest.mark.parametrize("case", [
    "photo", "no-marker", "profile", "trailer", "progressive", "rotated", "resized", "pixels", "scale",
    "protected", "missing", "warning", "unavailable", "legacy", "direct", "different-batch", "unsupported",
])
def test_unproven_sources_keep_using_the_saved_working_pair(tmp_path, monkeypatch, decode, case):
    row = dict(batch="A", front_file="working.jpg")
    extra = {"icc_profile": b"private profile"} if case == "profile" else {}
    if case == "progressive":
        extra["progressive"] = True
    source, crop = _named(tmp_path, row, dpi=200 if case == "unsupported" else 300,
                          edge="" if case == "no-marker" else "top", change=case == "pixels",
                          extra=extra, trailer=b"private" if case == "trailer" else b"")
    row.update({
        "photo": {"capture_source": "photo"}, "rotated": {"image_revision": "2"}, "scale": {"dpi": "600"},
        "protected": {"protection": "sleeve"}, "legacy": {"folder_originals": ""}, "direct": {"scan_pairing": "direct"},
        "different-batch": {"batch": "B"},
    }.get(case, {}))
    if case == "missing":
        source.rename(tmp_path / "other.jpg")
    if case == "resized":
        with Image.open(crop) as img:
            img.resize((124, 152)).save(crop)
        row["front_crop_sha256"] = hashlib.sha256(crop.read_bytes()).hexdigest()
    if case in ("warning", "unavailable"):
        def reject(*args, **kwargs):
            if case == "unavailable":
                raise strict_jpeg.Unavailable("No strict decoder")
            raise RuntimeError("Rejected data")
        monkeypatch.setattr(strict_jpeg, "verify", reject)
    assert local_reader._reader_face(tmp_path, row, "front", crop.read_bytes()) == crop.read_bytes()


@pytest.mark.parametrize("side", ["input", "crop"])
def test_stale_evidence_stops_the_read(tmp_path, decode, side):
    row = dict(batch="A", front_file="working.jpg")
    _, crop = _named(tmp_path, row)
    row["front_" + side + "_sha256"] = "a" * 64
    with pytest.raises(app.ApiError) as exc:
        local_reader._reader_face(tmp_path, row, "front", crop.read_bytes())
    assert exc.value.status == 409
    assert not decode
