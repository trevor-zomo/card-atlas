"""Give saved "Overscan + paper end" passes the rows that an earlier check cut off at the far edge.

Works offline from the original JPEGs and never opens the scanner. It only lists the passes unless
--write is set. The short TIFF and the records then stay next to the new ones as *.original. An
earlier-start trial goes through the analyse step of lead_trial.py, which keeps them too. A pass
that carries checksums is never rewritten.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

import lead_trial
from PIL import Image

from card_grading import calibration, calibration_files, card_driver, card_tone, epson_trial


def whole_page(folder: Path, number: int, driver: dict) -> tuple[Image.Image, dict] | None:
    """The complete picture behind a short TIFF, if the current check accepts every row of it."""
    raw = driver["pages"][number - 1]
    end = raw["expected_lines"]
    if raw["received_lines"] != end or end >= raw.get("jpeg_lines", 0):
        return None
    linear = card_driver.Options.from_request(driver).tone == "linear"
    source, measured = folder / f"page_{number:04d}.tif", {}
    image = card_driver._decode(bytearray(source.with_suffix(".jpg").read_bytes()), raw["width"], end, True, 0,
                                measurements=measured, paper_window=tuple(driver["verified_window_px"][2:]),
                                look=card_tone.Look(driver["look"]) if linear else None)
    if image.height == end:
        return None
    with Image.open(source, formats=["TIFF"]) as saved:
        if saved.size != (image.width, end) or saved.tobytes() != image.crop((0, 0, *saved.size)).tobytes():
            raise ValueError("A TIFF is not the start of its original JPEG.")
    return image, {"received_lines": image.height, "initial_lines": end,
                   "backing_checked_from": measured.get("backing_checked_from", end)}


def recover(library: Path, folder: Path, *, write: bool) -> list[int]:
    """The pages of one pass that miss real rows. With write, also save them whole and measure again."""
    driver = json.loads((folder / "sane.json").read_text())
    if (driver.get("mode") != "overscan-end" or not all(driver["pages"])
            or not card_driver._valid_window(driver.get("verified_window_px"), driver["settings"]["resolution"])):
        return []
    numbers = range(1, len(driver["pages"]) + 1)
    pages = {n: page for n in numbers if (page := whole_page(folder, n, driver))}
    if pages and calibration_files.VERSION in json.loads((folder / "request.json").read_text()):
        raise ValueError("Its checksums cover the short page. Scan these cards again instead.")
    if pages and write:
        if folder.parent.name == "lead-trials":  # Its own check also needs the restored start position.
            lead_trial.execute(library, "analyse", run=folder.name)
        else:
            _replace(library, folder, driver, pages)
    return list(pages)


def _replace(library: Path, folder: Path, driver: dict, pages: dict) -> None:
    """Publish the new files as one set. Any problem before or during that keeps the previous set."""
    report, saved = (json.loads((folder / name).read_text()) for name in ("request.json", "report.json"))
    report["scan_seconds"] = saved["scan_seconds"]
    earlier = [run for run in calibration.history(library, folder.parent.name)["runs"]
               if run["captured"] < saved["captured"]]
    # The session folder also holds the standard pass that a linear one is compared with.
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        stage = Path(tmp)
        tiffs = []
        for number, raw in enumerate(driver["pages"], 1):
            source = folder / f"page_{number:04d}.tif"
            tiffs.append(stage / source.name)
            if number in pages:
                image, measured = pages[number]
                raw.update(measured)
                epson_trial._preserve_original(source, stage)
                image.save(tiffs[-1], compression="raw", dpi=(report["dpi"], report["dpi"]))
            else:
                os.link(source, tiffs[-1])
            os.link(source.with_suffix(".jpg"), tiffs[-1].with_suffix(".jpg"))
        for name in ("sane.json", "report.json"):
            epson_trial._preserve_original(folder / name, stage)
        (stage / "sane.json").write_text(json.dumps(driver, indent=2))
        result = calibration.analyse_run(stage, report, tiffs, earlier)
        if saved["usable"] and not result["usable"]:
            raise ValueError("The new measurements do not confirm it. " + " ".join(result["issues"]))
        if not calibration_files.intact(stage, result):  # The calibration page would refuse it.
            raise ValueError("The new files could not be verified together.")
        epson_trial.publish(stage, folder)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--library", type=Path, required=True, help="Folder containing the calibration directory")
    parser.add_argument("--write", action="store_true", help="Save the whole pages and measure them again")
    args = parser.parse_args(argv)
    found = left = 0
    for report in sorted(calibration._root(args.library).glob("*/*/report.json")):
        folder = report.parent
        if not calibration.ID.fullmatch(folder.name) or not (folder / "sane.json").is_file():
            continue
        try:
            pages = recover(args.library, folder, write=args.write)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            left += 1
            print(f"{folder}: left as it was. {error}")
            continue
        if pages:
            found += 1
            print(f"{folder}: page {' and '.join(map(str, pages))} {'saved whole' if args.write else 'can be whole'}")
    print(f"Repaired {found}. Left {left} as before." if args.write else
          f"Found {found}. Nothing changed. Add --write to repair.")
    if left:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
