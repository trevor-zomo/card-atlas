import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_archive as archive  # noqa: E402


def original(root):
    catalog = root / archive.CATALOG
    catalog.parent.mkdir(parents=True)
    catalog.write_text('{"id":"abc","type":"Card","owner":{"wallet":"private-value"}}\n')
    for v in ("v6", "v7"):
        folder = root / "build" / v / "cc_originals"
        folder.mkdir(parents=True)
    for side in ("front", "back"):
        (root / "build" / ("v6" if side == "front" else "v7") / "cc_originals" / f"abc_{side}.jpg").write_bytes(
            side.encode()
        )
    data = archive.inventory(root)
    grant = dict(
        source="collector_crypt",
        action="restricted_backup",
        reference="test-fixture",
        catalog_sha256=data["files"][archive.CATALOG]["sha256"],
        covers_full_catalog=True,
        covers_original_photos=True,
    )
    return data, grant


def test_verified_snapshot_and_restore(tmp_path):
    data, grant = original(tmp_path)
    assert "private-value" not in json.dumps(data)
    assert data["summary"]["pairs"] == 1
    out = tmp_path / "backup"
    stream = io.BytesIO()
    archive.send(tmp_path, data, grant, stream)
    stream.seek(0)
    archive.receive(out, stream)
    assert archive.restore_test(out) == data["summary"]
    assert (tmp_path / archive.CATALOG).read_bytes() == (out / archive.CATALOG).read_bytes()
    with pytest.raises(ValueError, match="fresh"):
        archive.receive(out, stream)
    (out / archive.CATALOG).write_text("{}")
    with pytest.raises(ValueError):
        archive.restore_test(out)


def test_no_publish_on_expired_permission_change_or_corruption(tmp_path):
    data, grant = original(tmp_path)
    stream = io.BytesIO()
    for override in (
        {"reference": ""},
        {"expires": "2000-01-01"},
        {"catalog_sha256": "other"},
        {"covers_original_photos": False},
    ):
        with pytest.raises(ValueError):
            archive.send(tmp_path, data, grant | override, stream)
    assert stream.tell() == 0
    archive.send(tmp_path, data, grant, stream)
    for payload in (
        stream.getvalue()[:-1],
        stream.getvalue() + b"extra",
        stream.getvalue().replace(b"build/v7/cc_originals", b"../outside"),
    ):
        with pytest.raises(ValueError):
            archive.receive(tmp_path / "out", io.BytesIO(payload))
        assert not (tmp_path / "out").exists()
    (tmp_path / archive.CATALOG).write_text('{"id":"abc","type":"Card","note":"different"}\n')
    with pytest.raises(ValueError):
        archive.send(tmp_path, data, grant, io.BytesIO())
