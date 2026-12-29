"""Private development libraries for the pretend server. No hardware or network access."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from card_grading import app, capture, identity_review, sets

MARKER = ".card-grading-pretend"
ENDPOINT = "http://127.0.0.1:9"
PLAYERS = ("Robin Soto", "Alex Vale", "Cam Reed", "Jules Park", "Max Ellis", "Sam Lee", "Jordan North")
TEAMS = ("Rooks", "Comets", "Pilots")


def _sample(number: int, back: bool) -> Image.Image:
    """Fictional two-sided baseball cards, drawn locally for reproducible screenshots."""
    accent = ("#444bb6", "#126754", "#934022")[(number - 1) % len(TEAMS)]
    page = Image.new("RGB", (480, 672), "#f7f2e8")
    draw = ImageDraw.Draw(page)

    def label(y, text, size, color):
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:  # Pillow 10.0
            font = ImageFont.load_default()
        draw.text((240, y), text, font=font, fill=color, anchor="mm")

    draw.rectangle((21, 22, 458, 649), fill=accent)
    label(75, PLAYERS[number - 1] if back else TEAMS[(number - 1) % 3], 46, "white")
    draw.rectangle((37, 133, 442, 530), fill="#f7f2e8")
    if back:
        label(188, "Season record", 34, accent)
        for i, caption in enumerate(("Games", "Hits", "Runs", "Doubles")):
            label(254 + 63 * i, f"{caption}     {140 - i * 42 + number}", 30, "#242332")
    else:
        draw.polygon([(240, 148), (429, 337), (240, 522), (51, 337)], fill=accent)
        x, y = 240 + (number % 3 - 1) * 55, 335 + ((number - 1) // 3 * 2 - 1) * 40
        draw.ellipse((x - 98, y - 98, x + 98, y + 98), fill="#fffcf5", outline="#222739", width=4)
        for offset, angle in ((-146, -48), (146, 132)):
            draw.arc((x + offset - 92, y - 112, x + offset + 92, y + 112), angle, angle + 96, fill="#b34329", width=5)
        draw.text((x, y), str(number), anchor="mm", fill=accent, font=ImageFont.load_default())
    label(588, f"2025  Sample  #{number}" if back else PLAYERS[number - 1], 39, "white")
    return page


def seed(library: Path) -> None:
    """Exercise the real import, edit and draft paths. No current customer's data is needed."""
    sets.add_set(library, "2025", "SAMPLE", [f"{player} #{n}|{n}.25|18|35"
                                              for n, player in enumerate(PLAYERS, 1)], "Fictional demo", "2025-01-01")
    with tempfile.TemporaryDirectory() as source:
        for n in range(1, 7):
            for suffix in ("", "_b"):
                # A mismatched back for Scan repair, without reusing a good pair's exact image.
                shown = 7 if n == 6 and suffix else n
                _sample(shown, bool(suffix)).save(Path(source) / f"card{n}{suffix}.jpg", quality=95)
        capture.import_folder(Path(source), library, "demo")
    api = app.CardApp(library, ENDPOINT, grader_url=ENDPOINT)
    try:
        for n, player in enumerate(PLAYERS[:6], 1):
            cid = f"demo-{n:04d}"
            fields = dict(year="2025", brand="SAMPLE", card_number=str(n), player=player.upper())
            if n <= 3:
                api.update_card(cid, fields | {"team": TEAMS[(n - 1) % 3]})
                continue
            back = 7 if n == 6 else n
            proof = dict(front=player, back=PLAYERS[back - 1], number=str(back),
                         warning="Check the printed number." if n == 5 else "")
            identity_review.decide(api, dict(card_id=cid, action="stage", reading=fields | {"evidence": proof},
                                             suggestions=[fields], version=identity_review.detail(api, cid)["version"]))
    finally:
        api.close()


def prepare(destination: Path, source: Path | None, *, demo=False, fresh=False, auto=None) -> Path:
    """Only a marked test folder can be cleared. Always honor an explicit --auto on an existing copy."""
    if destination.is_symlink():
        raise ValueError("Choose a separate folder for the test library, not a symlink.")
    clone = destination.resolve()
    for original in (Path(__file__).resolve().parents[1] / "my_cards", source):
        if original is None:
            continue
        library = original.resolve()
        if clone.is_relative_to(library) or library.is_relative_to(clone):
            raise ValueError("Choose a test folder separate from the source library.")
    if source is not None and not clone.exists() and not source.is_dir():
        raise ValueError("Source library missing. Use --demo for sample cards or --empty for first launch.")
    marker = clone / MARKER
    if fresh and clone.exists():
        if not marker.is_file() or marker.is_symlink() or marker.read_text().strip() != str(clone):
            raise ValueError("Refusing to reset an unmarked folder. Choose a new --clone path.")
        if source is not None and not source.is_dir():
            raise ValueError("Source library missing. Existing copy kept.")
        shutil.rmtree(clone)
    new = not clone.exists()
    if new:
        clone.parent.mkdir(parents=True, exist_ok=True)
        if source is None:
            clone.mkdir(mode=0o700)
        elif sys.platform == "darwin":
            subprocess.run(["cp", "-Rc", str(source.resolve()), str(clone)], check=True)
        else:
            shutil.copytree(source, clone)
        marker.write_text(str(clone) + "\n")
    elif source is None and not marker.is_file() and any(clone.iterdir()):
        raise ValueError("Use an empty test folder or a previously created demo.")
    elif source is None and not marker.is_file():
        marker.write_text(str(clone) + "\n")
        new = True
    if new or auto is not None:
        # Do not inherit a real model address, desktop notifications, or a running
        # pipeline when a developer supplies their own APFS copy with --auto off.
        automatic = auto == "on" if auto is not None else source is not None
        app.save_settings(clone, dict(auto=automatic, notify=False, reader_url=ENDPOINT, grader_url=ENDPOINT))
    if demo and new:
        seed(clone)
    control = clone / "pretend.json"
    if not control.exists():
        config = dict(reader=True, grader=True, read_seconds=1.0, grade_seconds=0.4,
                      scan_cards=1 if demo else 8, scan_seconds_per_card=1.0, scanner=True)
        control.write_text(json.dumps(config, indent=2) + "\n")
    if source is None:
        os.environ["CARD_LIBRARY_LABEL"] = "Demo"
    return clone
