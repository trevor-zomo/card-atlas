import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import scans  # noqa: E402

BACKGROUND = (25, 25, 28)
COLORS = [(200, 40, 40), (40, 160, 60), (50, 80, 200), (210, 180, 40), (160, 60, 180), (40, 170, 180)]


def make_card(color, size=(250, 350), border=20):
    card = Image.new("RGB", size, (245, 245, 240))
    card.paste(color, (border, border, size[0] - border, size[1] - border))
    return card


def make_scan(placements, size=(1000, 900)):
    """A dark scan with cards pasted on it: placements are (card, (x, y), rotation in degrees)."""
    scan = Image.new("RGB", size, BACKGROUND)
    for card, position, angle in placements:
        scan.paste(card.rotate(angle, expand=True, fillcolor=BACKGROUND, resample=Image.BICUBIC), position)
    return scan


def color_distance(pixel, color):
    return max(abs(a - b) for a, b in zip(pixel, color, strict=True))


def six_card_scan():
    positions = [(60, 50), (380, 60), (700, 45), (65, 480), (385, 470), (695, 485)]
    angles = [3, -4, 0, 5, -2, 1]
    return make_scan([(make_card(color), position, angle)
                      for color, position, angle in zip(COLORS, positions, angles, strict=True)])


def test_cards_are_found_straightened_and_numbered_row_by_row():
    scan = six_card_scan()
    scan.paste((250, 250, 250), (500, 440, 506, 446))   # a speck of dust

    cards, skipped = scans.split_scan(scan)

    assert (len(cards), skipped) == (6, 0)
    for card, color in zip(cards, COLORS, strict=True):
        assert abs(card.width - 250) <= 6 and abs(card.height - 350) <= 6
        assert color_distance(card.getpixel((card.width // 2, card.height // 2)), color) < 30
        # straightened: the border runs along all four edges
        for point in ((card.width // 2, 6), (card.width // 2, card.height - 7), (6, card.height // 2),
                      (card.width - 7, card.height // 2)):
            assert color_distance(card.getpixel(point), (245, 245, 240)) < 40


def test_a_card_lying_sideways_is_turned_upright():
    (card,), skipped = scans.split_scan(make_scan([(make_card(COLORS[0]), (300, 300), 90)]))
    assert skipped == 0
    assert card.height > card.width


def test_touching_cards_are_left_out_and_reported():
    scan = make_scan([(make_card(COLORS[0]), (50, 50), 0), (make_card(COLORS[1]), (300, 50), 0),   # no gap
                      (make_card(COLORS[2]), (650, 50), 0), (make_card(COLORS[3]), (100, 480), 0),
                      (make_card(COLORS[4]), (500, 480), 0)])
    cards, skipped = scans.split_scan(scan)
    assert (len(cards), skipped) == (3, 1)


def test_stated_resolution_is_used_to_check_the_size():
    scan = make_scan([(make_card(COLORS[0], size=(750, 1050), border=60), (100, 100), 0),
                      (make_card(COLORS[1], size=(375, 525), border=30), (1100, 100), 0)], size=(1700, 1300))
    scan.info["dpi"] = (300, 300)
    cards, skipped = scans.split_scan(scan)   # only the first is 2.5 x 3.5 inches at 300 dpi
    assert (len(cards), skipped) == (1, 1)
    assert abs(cards[0].width - 750) <= 8


def test_scan_without_cards_gives_nothing():
    assert scans.split_scan(Image.new("RGB", (600, 500), BACKGROUND)) == ([], 0)


def test_command_saves_numbered_card_images(tmp_path, capsys):
    scan_dir, output_dir = tmp_path / "scans", tmp_path / "cards"
    scan_dir.mkdir()
    six_card_scan().save(scan_dir / "page1.png")
    (scan_dir / "notes.txt").write_text("not a scan")

    scans.main([str(scan_dir), "--output_dir", str(output_dir)])

    assert sorted(path.name for path in output_dir.iterdir()) == [f"page1_{n:02d}.jpg" for n in range(1, 7)]
    assert "page1.png: 6 card(s)" in capsys.readouterr().out


def test_card_rotated_at_45_degrees_extracts_cleanly(tmp_path):
    (card,), skipped = scans.split_scan(make_scan([(make_card(COLORS[0]), (250, 200), 45)]))
    assert skipped == 0
    assert abs(card.width - 250) <= 8 and abs(card.height - 350) <= 8
    assert color_distance(card.getpixel((card.width // 2, card.height // 2)), COLORS[0]) < 30
    with pytest.raises(SystemExit, match="Not found"):
        scans.main([str(tmp_path / "missing"), "--output_dir", str(tmp_path / "out")])


def test_card_size_prefers_closest_fit_and_preserves_dpi(tmp_path):
    # Mini dimensions (675 x 938 at 300 dpi) overlap standard's 15% tolerance: closest fit must win
    assert scans.card_size(675, 938, 300, scans.SIZE_TOLERANCE) == scans.MINI
    assert scans.card_size(750, 1050, 300, scans.SIZE_TOLERANCE) == scans.STANDARD
    # Empty dpi tuple never crashes stated_dpi
    img = Image.new("RGB", (100, 100))
    img.info["dpi"] = ()
    assert scans.stated_dpi(img) is None
    # split_scan_file preserves DPI on saved card images
    src = tmp_path / "page.png"
    out = tmp_path / "cards"
    page = make_scan([(make_card(COLORS[0], size=(750, 1050), border=50), (100, 100), 0)], size=(1100, 1300))
    page.save(src, dpi=(300, 300))
    saved, skipped = scans.split_scan_file(src, out)
    assert (saved, skipped) == (1, 0)
    with Image.open(out / "page_01.jpg") as card:
        assert round(card.info["dpi"][0]) == 300


@pytest.mark.parametrize("angle", [-5, 5])
def test_two_adjacent_margins_share_the_space_at_a_tilted_tip(angle):
    import numpy as np

    points = scans.ordered_corners(((300, 200), (350, 250), angle))
    points[:, 1] -= points[:, 1].min() - 4.1
    expanded = scans._with_margin(points, 600, 500, 6)
    assert 0 <= expanded[:, 1].min() < 1
    assert expanded[:, 1].max() > points[:, 1].max() + 5
    assert np.linalg.norm(expanded[1] - expanded[0]) == pytest.approx(362, abs=0.01)


@pytest.mark.parametrize("angle", [-1.6, 1.6])
def test_clipped_tips_still_allow_real_backing_along_both_sides(angle):
    import numpy as np

    points = scans.ordered_corners(((1300, 762), (2120, 1520), angle))
    assert points[:, 1].min() < 0 and points[:, 1].max() > 1524
    expanded = scans._with_margin(points, 2600, 1525, 12)
    assert np.allclose(expanded[:, 1], points[:, 1])
    assert np.allclose(expanded[:, 0] - points[:, 0], [-12, 12, 12, -12], atol=.01)


def test_split_rejects_companion_images_before_saving_twice(tmp_path):
    source, dest = tmp_path / "source", tmp_path / "out"
    source.mkdir()
    for name in ("a.png", "page_0001.tif", "PAGE_0001.jpg"):
        six_card_scan().save(source / name)
    with pytest.raises(SystemExit, match="same names"):
        scans.main([str(source), "-o", str(dest)])
    assert not dest.exists()


@pytest.mark.parametrize("collision", ["other", "symlink", "hard_link", "dangling"])
def test_split_preserves_previous_crops_and_aliases_to_originals(tmp_path, collision):
    path, dest = tmp_path / "scan.png", tmp_path / "out"
    six_card_scan().save(path)
    original = path.read_bytes()
    dest.mkdir()
    target = dest / "scan_06.jpg"
    if collision == "other":
        target.write_bytes(b"another scan")
    elif collision == "hard_link":
        target.hardlink_to(path)
    else:
        target.symlink_to(path if collision == "symlink" else tmp_path / "missing")
    with pytest.raises(ValueError, match="Cannot replace"):
        scans.split_scan_file(path, dest)
    assert path.read_bytes() == original and not (tmp_path / "missing").exists()
    assert list(dest.iterdir()) == [target]
    if collision == "other":
        assert target.read_bytes() == b"another scan"


def test_repeat_split_reuses_identical_crops_and_restores_missing_ones(tmp_path):
    path, dest = tmp_path / "scan.png", tmp_path / "out"
    six_card_scan().save(path)
    assert scans.split_scan_file(path, dest) == (6, 0)
    before = {p.name: p.read_bytes() for p in dest.iterdir()}
    (dest / "scan_03.jpg").unlink()
    assert scans.split_scan_file(path, dest) == (6, 0)
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == before


def test_split_rejects_an_output_folder_mixed_with_its_sources(tmp_path):
    path = tmp_path / "scan.png"
    six_card_scan().save(path)
    with pytest.raises(SystemExit, match="separate folder"):
        scans.main([str(tmp_path), "-o", str(tmp_path)])
    assert list(tmp_path.iterdir()) == [path]


def test_split_can_resume_after_running_out_of_disk_space(tmp_path, monkeypatch):
    from pathlib import Path

    source, dest = tmp_path / "scan.png", tmp_path / "out"
    six_card_scan().save(source)
    original = Path.open

    def full(path, mode="r", *args, **kwargs):
        stream = original(path, mode, *args, **kwargs)
        if mode == "xb" and path.name == "scan_03.jpg":
            write = stream.write

            def partial(data):
                write(data[:1])
                raise OSError("full disk")

            stream.write = partial
        return stream

    with monkeypatch.context() as patch, pytest.raises(OSError, match="full disk"):
        patch.setattr(Path, "open", full)
        scans.split_scan_file(source, dest)
    assert sorted(p.name for p in dest.iterdir()) == ["scan_01.jpg", "scan_02.jpg"]
    assert scans.split_scan_file(source, dest) == (6, 0)
