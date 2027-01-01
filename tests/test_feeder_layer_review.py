"""An untrusted feeder scale can veto a holder image, never authorize a measurement."""

from io import BytesIO

import pytest
from PIL import Image

from card_grading import app_cards, capture, capture_quality, protection, scans
from test_protection import BACKING, SLEEVE, page, partial_wrap
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


def frame(content, *, trim=0):
    result = Image.new("RGB", (1296, 1181), BACKING)
    result.paste(content, (23, -10))
    return result.crop((trim, 0, result.width - trim, result.height))


@pytest.mark.parametrize("kind", ["full", "partial"])
@pytest.mark.parametrize("scale", [None, 72, 600])
@pytest.mark.parametrize("trim", [0, 8, 78])
def test_outer_layer_survives_missing_or_mislabeled_feeder_scale(kind, scale, trim):
    image = frame(page(SLEEVE) if kind == "full" else partial_wrap(), trim=trim)
    buf = BytesIO()
    image.save(buf, format="PNG", **({"dpi": (scale, scale)} if scale else {}))
    with Image.open(BytesIO(buf.getvalue())) as source:
        actual = scans.stated_dpi(source)
        analysis = capture.PageAnalysis(source)
        assert analysis.protected
        assert analysis.dpi == actual
        assert scans.stated_dpi(source) == actual
        assert capture.PageAnalysis(source.transpose(Image.Transpose.ROTATE_90)).protected
    assert capture_quality.cropped_photo(buf.getvalue())[2]


@pytest.mark.parametrize("photo", [True, False])
def test_review_archives_the_actual_layer_without_inventing_a_scale(tmp_path, photo):
    source = tmp_path / "unscaled.png"
    frame(partial_wrap(), trim=8).save(source)
    before = source.read_bytes()
    row, = capture.import_cards([capture.CardScan(source, None)], tmp_path, "Box", photo=photo)
    assert row["protection"] == protection.DETECTED
    assert not row.get("dpi")
    assert (tmp_path / row["front_original"]).read_bytes() == source.read_bytes() == before
    measured = app_cards.measured_row(tmp_path, row)
    assert not measured.get("condition_grade") and not measured.get("corners_seen")


@pytest.mark.parametrize("effect", [{"printed": True}, {"shadow": True}, {"right": 0}, {"gap": 10},
                                   {"colour": (149, 129, 110)}, {"height": 60}])
def test_scale_hypothesis_requires_the_same_exterior_evidence(effect):
    assert not capture.PageAnalysis(frame(partial_wrap(**effect))).protected
