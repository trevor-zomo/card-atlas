#!/usr/bin/env python3
"""Generate crisp multi-resolution macOS (.icns) and iOS/macOS Asset Catalog AppIcons."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


# The colours of the app (Theme.swift, and the page's :root): the raised surface of the dark, and
# the accent as it is in the dark, as a fill and as a line
GRAPHITE = (28, 28, 33)  # #1C1C21
INDIGO = (88, 99, 242)  # #5863F2
INDIGO_LINE = (148, 157, 255)  # #949DFF


def draw_icon(size: int = 1024, full_bleed: bool = False) -> Image.Image:
    """The mark of the app on a graphite tile: two cards that overlap, as in the header of the page.

    It is flat: no sheen, no shadow, nothing but the two cards. It is drawn four times as large as
    asked and scaled down, so that the tilted edges are smooth.
    """
    big = size * 4
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))

    # A rounded tile on macOS; the whole square on iOS, which cuts its own corners
    pad = 0 if full_bleed else int(big * 0.04)
    radius = 0 if full_bleed else int(big * 0.22)
    ImageDraw.Draw(img).rounded_rectangle([pad, pad, big - pad, big - pad], radius=radius, fill=GRAPHITE + (255,))

    # The page draws the mark in a box of 26 units (the <svg> of .brand-mark in index.html). Here
    # the box is two thirds of the tile, moved a little so that the two cards sit in its middle
    unit = big * (0.64 if full_bleed else 0.70) / 26
    left = big / 2 - 12.6 * unit
    top = big / 2 - 13.6 * unit

    def card(x, y, width, height, corner, turn, centre, grow=0.0, fill=None, outline=None, line=0.0):
        """A card of the mark on a layer of its own: a rounded rectangle, turned about its middle."""
        layer = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(
            [left + (x - grow) * unit, top + (y - grow) * unit,
             left + (x + width + grow) * unit, top + (y + height + grow) * unit],
            radius=(corner + grow) * unit, fill=fill, outline=outline, width=max(1, round(line * unit)))
        return layer.rotate(turn, resample=Image.Resampling.BICUBIC,
                            center=(left + centre[0] * unit, top + centre[1] * unit))

    # the card behind: only its outline, tilted to the left (a line of the page is half inside
    # its rectangle and half outside; one drawn here is all inside, so the rectangle is grown by half the line)
    img = Image.alpha_composite(img, card(3, 7.5, 12, 16, 2.6, 9, (9, 15.5), grow=0.9,
                                          outline=INDIGO_LINE + (150,), line=1.8))
    # the card in front: filled, tilted to the right, with a little of the tile round it so that
    # the two cards stay apart at the size of a menu bar
    img = Image.alpha_composite(img, card(10.5, 3.5, 12, 16, 2.6, -7, (16.5, 11.5), grow=1.0,
                                          fill=GRAPHITE + (255,)))
    img = Image.alpha_composite(img, card(10.5, 3.5, 12, 16, 2.6, -7, (16.5, 11.5), fill=INDIGO + (255,)))
    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    apple_dir = Path(__file__).resolve().parent.parent
    assets = apple_dir / "Assets.xcassets"
    appiconset = assets / "AppIcon.appiconset"
    accent_set = assets / "AccentColor.colorset"
    resources = apple_dir / "Resources"
    appiconset.mkdir(parents=True, exist_ok=True)
    accent_set.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)

    (assets / "Contents.json").write_text(json.dumps({"info": {"author": "xcode", "version": 1}}, indent=2) + "\n")
    # The accent colour is the app's (``AppColors.accent`` in Theme.swift), and is kept in the asset
    # catalogue as Xcode writes it. It is only written here when there is none: making the icons
    # anew must not put another colour in its place
    accent_file = accent_set / "Contents.json"
    if not accent_file.exists():
        accent_file.write_text(
            json.dumps(
                {
                    "colors": [
                        {
                            "color": {
                                "color-space": "srgb",
                                "components": {"alpha": "1.000", "blue": "0.890", "green": "0.341", "red": "0.294"},
                            },
                            "idiom": "universal",
                        },
                        {
                            "appearances": [{"appearance": "luminosity", "value": "dark"}],
                            "color": {
                                "color-space": "srgb",
                                "components": {"alpha": "1.000", "blue": "1.000", "green": "0.616", "red": "0.580"},
                            },
                            "idiom": "universal",
                        },
                    ],
                    "info": {"author": "xcode", "version": 1},
                },
                indent=2,
            )
            + "\n"
        )

    master = draw_icon(1024, full_bleed=False)

    # Write iOS universal 1024x1024 (full-bleed opaque RGB for iOS App Store compliance)
    ios_master = draw_icon(1024, full_bleed=True)
    ios_flat = Image.new("RGB", (1024, 1024), GRAPHITE)
    ios_flat.paste(ios_master, (0, 0), ios_master)
    ios_flat.save(appiconset / "icon-ios-1024.png", "PNG")

    mac_specs = [
        (16, 1), (16, 2),
        (32, 1), (32, 2),
        (128, 1), (128, 2),
        (256, 1), (256, 2),
        (512, 1), (512, 2),
    ]
    images_json: list[dict] = [
        {"filename": "icon-ios-1024.png", "idiom": "universal", "platform": "ios", "size": "1024x1024"},
    ]
    for pt, scale in mac_specs:
        px = pt * scale
        fname = f"icon-mac-{pt}x{pt}@{scale}x.png"
        master.resize((px, px), Image.Resampling.LANCZOS).save(appiconset / fname, "PNG")
        images_json.append(
            {"filename": fname, "idiom": "mac", "scale": f"{scale}x", "size": f"{pt}x{pt}"}
        )

    (appiconset / "Contents.json").write_text(
        json.dumps({"images": images_json, "info": {"author": "xcode", "version": 1}}, indent=2) + "\n"
    )

    # Also build macOS .icns bundle icon using iconutil if available
    if shutil.which("iconutil"):
        with tempfile.TemporaryDirectory() as tmp:
            iconset = Path(tmp) / "AppIcon.iconset"
            iconset.mkdir()
            for pt, scale in mac_specs:
                px = pt * scale
                suffix = f"@{scale}x" if scale > 1 else ""
                master.resize((px, px), Image.Resampling.LANCZOS).save(
                    iconset / f"icon_{pt}x{pt}{suffix}.png", "PNG"
                )
            icns_out = resources / "AppIcon.icns"
            subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_out)], check=True)
            print(f"Generated {icns_out} and {appiconset}")
    else:
        print(f"Generated {appiconset} (iconutil unavailable)")


if __name__ == "__main__":
    main()
