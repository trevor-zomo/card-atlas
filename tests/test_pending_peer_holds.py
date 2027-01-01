"""A different capture can return a hold between selection, dispatch and saving."""

import pytest
from PIL import Image

from card_grading import app, evidence_checks, grader, page_identity, scan_backing, scanner_evidence
from test_ai_evidence_gate import answer
from test_ai_evidence_gate import api as api


def copy_faces(library, row, index, change):
    item = row | {"card_id": f"A-{index:04}", "position": str(index), "protection": ""}
    for side in ("front", "back"):
        name = f"images/copy-{index}-{side}.png"
        path = library / name
        with Image.open(library / row[side + "_file"]) as image:
            if side in change:
                image.putpixel((500, 500), (0, index, 241))
            image.save(path, dpi=(600, 600))
        digest = scanner_evidence.digest(path)
        item.update({side + "_file": name, side + "_input_sha256": digest,
                     side + "_page_pixels": digest + ":" + page_identity.pixels(path)})
    item[scan_backing.MEASURE_MEDIA] = grader.measurement_key(library, item)
    return item


@pytest.mark.parametrize("hold", ["pair", "protected", "independent"])
@pytest.mark.parametrize("when", ["selected", "previous", "inflight"])
def test_a_separate_capture_can_block_sending_and_saving(api, monkeypatch, hold, when):
    library = api.library
    seed, = app.read_catalogue(library)[1]
    first = copy_faces(library, seed, 1, {"front", "back"})
    target = copy_faces(library, seed, 2, set())
    peer = copy_faces(library, seed, 3, {"front", "back"} if hold == "independent" else set())
    app.write_catalogue(library, list(target), [first, target, peer])
    key = target["card_id"]
    assert not evidence_checks.problem(library, app.read_catalogue(library)[1], key, grading=True)

    def restore():
        # Undo on the other capture restores one former partner or a protection
        # declaration. Neither changes the selected card or adds a scan link.
        columns, rows = app.read_catalogue(library)
        if hold == "pair":
            rows[-1].update(copy_faces(library, seed, 4, {"front"}) | {"card_id": peer["card_id"]})
        else:
            rows[-1]["protection"] = "manual"
        app.write_catalogue(library, columns, rows)
        current = app.read_catalogue(library)[1]
        assert current[1] == rows[1]
        assert evidence_checks.problem(library, current, key, grading=True) == (
            "" if hold == "independent" else hold)

    sent = []

    def predict(front, back, state):
        sent.append(front)
        if ((when == "previous" and front == library / first["front_file"])
                or (when == "inflight" and front == library / target["front_file"])):
            restore()
        return answer()

    monkeypatch.setattr(grader, "grade_for_model", predict)
    if when == "selected":
        restore()
    count, problems = api._grade_cards(app.Job("grade", False), [first, target], api.grader_state())
    assert (library / target["front_file"] in sent) == (when == "inflight" or hold == "independent")
    assert count == (2 if hold == "independent" else 1)
    assert bool(problems) == (hold != "independent")
    earlier, current, _ = app.read_catalogue(library)[1]
    assert earlier["ai_grade"] == "10"
    assert bool(current["ai_grade"]) == (hold == "independent")
