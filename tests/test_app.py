import json
import threading
import urllib.error
import urllib.request

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, capture  # noqa: E402

BORDER = (245, 245, 238)


def make_card(color, size=(750, 1050), left=30, right=50):
    card = Image.new("RGB", size, BORDER)
    card.paste(color, (left, 40, size[0] - right, size[1] - 40))
    return card


@pytest.fixture
def library(tmp_path):
    """A library with three scanned cards, and the folder their scans were imported from."""
    scans = tmp_path / "scans"
    scans.mkdir()
    for number, color in enumerate([(180, 40, 40), (40, 90, 170), (60, 140, 70)], start=1):
        make_card(color).save(scans / f"card{number}.jpg", dpi=(300, 300))
        make_card((90, 90, 90)).save(scans / f"card{number}_b.jpg", dpi=(300, 300))
    library = tmp_path / "library"
    capture.import_folder(scans, library, "box01")
    return library


@pytest.fixture
def server(library):
    server = app.make_server(library, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(url, body=None, headers=None):
    """The status and the JSON answer of a request (a POST when it has a body)."""
    request = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), headers or {})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def wait_for_job(server):
    for _ in range(200):
        job = call(server + "/api/job")[1]
        if job["state"] != "running":
            return job
        threading.Event().wait(0.05)
    raise AssertionError("the job did not finish")


def test_clean_field():
    assert app.clean_field("value", "$1,234.5") == "1234.50"
    assert app.clean_field("own_grade", "08") == "8"
    assert app.clean_field("player", "  nolan   ryan ") == "NOLAN RYAN"
    assert app.clean_field("rarity", "") == ""
    for field, value in [("value", "a lot"), ("value", "-1"), ("own_grade", "11"), ("own_grade", "7.5"),
                         ("year", "81"), ("status", "fine"), ("status", ""), ("note", "x" * 500)]:
        with pytest.raises(app.ApiError):
            app.clean_field(field, value)


def test_state_and_page(server, library):
    status, state = call(server + "/api/state")
    assert status == 200
    assert [card["card_id"] for card in state["cards"]] == ["box01-0001", "box01-0002", "box01-0003"]
    with urllib.request.urlopen(server + "/") as response:
        assert b"Card Library" in response.read()


def test_update_card_gives_it_a_code_and_an_alert(server, library):
    url = server + "/api/card/box01-0002"
    status, card = call(url, {"player": "nolan ryan", "year": "1981", "brand": "Fleer", "card_number": "57"})
    assert status == 200
    assert card["card_code"] == "1981-FLEER-57-RYAN"
    assert card["alert"]   # Nolan Ryan is on the starter watchlist

    status, card = call(url, {"own_grade": "8", "value": "12.5", "rarity": "Rare", "category": "Keep"})
    assert (card["own_grade"], card["value"], card["rarity"], card["category"]) == ("8", "12.50", "Rare", "Keep")
    assert card["card_code"] == "1981-FLEER-57-RYAN"

    _, rows = app.read_catalogue(library)
    assert rows[1]["value"] == "12.50" and rows[0]["value"] == ""

    assert call(url, {"value": "a lot"})[0] == 400
    assert call(url, {"card_id": "other"})[0] == 400
    assert call(server + "/api/card/box01-0099", {"value": "1"})[0] == 404


def test_images_and_rotation(server, library):
    path = "/image/images/box01/box01-0001_front.jpg"
    with urllib.request.urlopen(server + path + "?w=100") as response:
        assert Image.open(response).size == (100, 140)
    assert call(server + "/image/cards.csv")[0] == 404
    assert call(server + "/image/images/../cards.csv")[0] == 404

    status, _ = call(server + "/api/card/box01-0001/rotate", {"side": "front", "degrees": 90})
    assert status == 200
    with Image.open(library / "images/box01/box01-0001_front.jpg") as image:
        assert image.size == (1050, 750)
    assert call(server + "/api/card/box01-0001/rotate", {"side": "front", "degrees": 45})[0] == 400


def test_requests_from_other_sites_are_refused(server):
    assert call(server + "/api/card/box01-0001", {"value": "1"}, {"Origin": "http://evil.example"})[0] == 403
    assert call(server + "/api/state", headers={"Host": "evil.example"})[0] == 403


def test_assess_measures_centring(server, library):
    status, job = call(server + "/api/assess", {})
    assert status == 200
    assert wait_for_job(server)["state"] == "done"
    _, rows = app.read_catalogue(library)
    assert [row["centering_left_right"] for row in rows] == ["38/62"] * 3


def test_scan_adds_cards(server, library, monkeypatch):
    def fake_scan_pages(folder, *args, **kwargs):
        pages = [folder / "page_0001.tif", folder / "page_0002.tif"]
        make_card((150, 60, 150)).rotate(90, expand=True).save(pages[0])
        make_card((90, 90, 90)).rotate(90, expand=True).save(pages[1])
        return pages

    monkeypatch.setattr(capture, "scan_pages", fake_scan_pages)
    assert call(server + "/api/scan", {"batch": "bad name"})[0] == 400
    assert call(server + "/api/scan", {"batch": "box01"})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "done" and "box01-0004" in job["message"]
    _, rows = app.read_catalogue(library)
    assert len(rows) == 4 and rows[3]["centering_worst"]


def test_a_failed_job_says_why(server, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert call(server + "/api/import", {"batch": "box02", "folder": str(empty)})[0] == 200
    job = wait_for_job(server)
    assert job["state"] == "failed" and "No scans found" in job["message"]
    assert call(server + "/api/import", {"batch": "box02", "folder": str(tmp_path / "missing")})[0] == 400


def test_export_training_data(library):
    columns, rows = app.read_catalogue(library)
    rows[0]["own_grade"], rows[2]["own_grade"] = "7", "9"
    counts = app.export_training_data(library, rows)
    base = library / app.TRAINING_DIR
    assert counts[7] == 1 and counts[9] == 1 and sum(counts.values()) == 2
    assert sorted(path.name for path in base.iterdir()) == ["PSA7_box01-0001.jpg", "PSA9_box01-0003.jpg"]

    # the training moves the images into train/ and test/; a changed grade replaces the copy there
    (base / "train" / "7").mkdir(parents=True)
    (base / "PSA7_box01-0001.jpg").rename(base / "train" / "7" / "PSA7_box01-0001.jpg")
    rows[0]["own_grade"], rows[2]["own_grade"] = "6", ""
    app.export_training_data(library, rows)
    assert sorted(path.name for path in base.rglob("*.jpg")) == ["PSA6_box01-0001.jpg"]


def test_training_needs_graded_cards(server):
    status, answer = call(server + "/api/train", {})
    assert status == 400 and ("TensorFlow" in answer["error"] or "grade of your own" in answer["error"])


def test_prices_can_be_typed_in(server, library):
    status, card = call(server + "/api/card/box01-0001", {"price_psa10": "$110", "price_ungraded": "2"})
    assert status == 200
    assert (card["price_psa10"], card["price_ungraded"], card["price_product"]) == ("110.00", "2.00", "entered by hand")
    assert call(server + "/api/card/box01-0001", {"price_psa9": "a lot"})[0] == 400
    card = call(server + "/api/card/box01-0001", {"price_psa10": "", "price_ungraded": ""})[1]
    assert (card["price_product"], card["priced_at"]) == ("", "")
