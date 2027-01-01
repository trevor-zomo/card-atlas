"""What the commands say when they are given the wrong thing: one line that names it, and no traceback."""

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, assess, backup, capture, identify, pricedb, prices, scans, sets  # noqa: E402

CARD = {"card_id": "box01-0001", "year": "1981", "brand": "FLEER", "card_number": "650", "player": "REGGIE JACKSON"}


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file").write_text("not a folder")
    (tmp_path / "list.txt").write_text("Reggie Jackson #650|1.86|31.00|166.71\n")
    capture.write_catalogue(tmp_path / "library" / "cards.csv", list(CARD), [CARD])
    return tmp_path


def card(path, left=40):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (900, 1200), (25, 25, 28))
    image.paste((245, 245, 238), (100, 100, 725, 975))
    image.paste((180, 60, 50), (100 + left, 140, 685, 935))
    image.save(path)


@pytest.mark.parametrize(("command", "arguments", "says"), [
    (capture, "--library new --batch box01 --from_folder typo", "typo"),
    (capture, "--library file --batch box01 --from_folder library", "No scans found in library"),
    (sets, "--library typo", "Not a folder: typo"),
    (sets, "--library new --add Fleer 1981 --list list.txt", "Fleer is not a year"),
    (app, "--library file --port 0 --no_browser", "The library has to be a folder.*'file'"),
    (backup, "--library library --to file", "Not a folder"),
])
def test_a_mistake_is_named_in_one_line(command, arguments, says):
    with pytest.raises(SystemExit, match=says) as end:
        command.main(arguments.split())
    assert "\n" not in str(end.value) and "already running" not in str(end.value)


def test_a_disk_that_takes_no_copy_is_named(folder):
    (folder / "disk").mkdir()
    (folder / "disk" / "library").write_text("in the way")
    with pytest.raises(SystemExit, match="disk/library"):
        backup.main(["--library", "library", "--to", "disk"])


@pytest.mark.parametrize("command", [capture, identify, prices, sets, backup])
def test_a_library_that_cannot_be_read_is_named(folder, command):
    assert not (folder / "library" / "cards.csv").exists()
    (folder / "library" / "cards.db").write_bytes(b"no database at all " * 100)
    (folder / "disk").mkdir()
    card(folder / "scans" / "a.png")
    arguments = {capture: "--batch box01 --from_folder scans --single_sided", backup: "--to disk"}.get(command, "")
    with pytest.raises(SystemExit, match=r"cards\.db could not be read"):
        command.main(["--library", "library", *arguments.split()])
    assert (folder / "library" / "cards.db").read_bytes() == b"no database at all " * 100
    assert not (folder / "library" / "cards.csv").exists()


def test_empty_import_does_not_create_a_library(folder):
    (folder / "empty").mkdir()
    with pytest.raises(SystemExit, match="No scans found in empty"):
        capture.main(["--library", "new", "--batch", "box01", "--from_folder", "empty"])
    assert not (folder / "new").exists()


def test_a_scan_that_cannot_be_read_does_not_keep_the_others_from_being_cut(folder, capsys):
    for name in ("a.png", "c.png"):
        card(folder / "scans" / name)
    (folder / "scans" / "b.png").write_text("half a download")
    with pytest.raises(SystemExit, match=r"1 scan\(s\) could not be cut: b\.png"):
        scans.main(["scans", "--output_dir", "cut"])
    assert sorted(path.name for path in (folder / "cut").iterdir()) == ["a_01.jpg", "c_01.jpg"]
    assert "2 card image(s) saved" in capsys.readouterr().out


def test_only_the_images_that_were_measured_are_counted(folder, capsys):
    card(folder / "scans" / "a.png")
    scans.main(["scans", "--output_dir", "cut"])
    (folder / "cut" / "b.jpg").write_text("half a download")
    assess.main(["--images", "cut", "--output", "out.csv"])
    said = capsys.readouterr().out
    assert "1 image(s) assessed" in said and "1 without a result" in said and "b.jpg" in said


def test_the_prices_of_a_library_without_cards_can_be_imported(folder, capsys):
    (folder / "site.csv").write_text("id,console-name,product-name,loose-price,graded-price,genre\n"
                                     "1,Baseball Cards 1981 Fleer,Reggie Jackson #650,$1.86,$31.00,Baseball Card\n")
    prices.main(["--library", "new", "--import_csv", "site.csv"])
    assert pricedb.stats(folder / "new")["guide_rows"] == 1
    with pytest.raises(SystemExit, match="has no catalogue"):   # to look up cards, there have to be some
        prices.main(["--library", "new"])
