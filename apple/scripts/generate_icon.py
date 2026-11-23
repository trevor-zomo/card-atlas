#!/usr/bin/env python3
"""Generate crisp multi-resolution macOS (.icns) and iOS/macOS Asset Catalog AppIcons."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def draw_icon(size: int = 1024, full_bleed: bool = False) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded square tile in the app's colour (indigo) on macOS; full-bleed square on iOS (iOS applies its own squircle mask)
    pad = 0 if full_bleed else int(size * 0.04)
    radius = 0 if full_bleed else int(size * 0.22)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(75, 87, 227, 255),
    )

    # Subtle top sheen gradient band
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for y in range(pad, size - pad):
        t = (y - pad) / max(1, (size - 2 * pad))
        alpha = int(max(0, (1.0 - t * 1.45) * 42))
        if alpha > 0:
            od.line([(pad, y), (size - pad, y)], fill=(255, 255, 255, alpha))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, size - pad, size - pad], radius=radius, fill=255)
    img.paste(Image.alpha_composite(img, overlay), (0, 0), mask)
    draw = ImageDraw.Draw(img)

    # Back tilted card silhouette for depth
    card_w = int(size * 0.48)
    card_h = int(card_w * 1.4)
    cx, cy = size // 2, int(size * 0.51)

    back_card = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(back_card)
    bx0 = cx - card_w // 2 - int(size * 0.05)
    by0 = cy - card_h // 2 + int(size * 0.01)
    bd.rounded_rectangle(
        [bx0, by0, bx0 + card_w, by0 + card_h],
        radius=int(size * 0.036),
        fill=(226, 229, 252, 235),
        outline=(40, 48, 160, 140),
        width=max(2, size // 180),
    )
    back_card = back_card.rotate(8, resample=Image.Resampling.BICUBIC, center=(cx, cy))
    img = Image.alpha_composite(img, back_card)

    # Front vintage trading card with clean white/cream border and inner picture frame
    front_card = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    fd = ImageDraw.Draw(front_card)
    fx0 = cx - card_w // 2 + int(size * 0.02)
    fy0 = cy - card_h // 2 - int(size * 0.01)
    fx1 = fx0 + card_w
    fy1 = fy0 + card_h

    # Soft drop shadow
    shadow_off = int(size * 0.018)
    fd.rounded_rectangle(
        [fx0 + shadow_off, fy0 + shadow_off, fx1 + shadow_off, fy1 + shadow_off],
        radius=int(size * 0.038),
        fill=(0, 0, 0, 60),
    )
    # Card cream border
    fd.rounded_rectangle(
        [fx0, fy0, fx1, fy1],
        radius=int(size * 0.038),
        fill=(255, 255, 255, 255),
        outline=(214, 217, 235, 255),
        width=max(2, size // 200),
    )

    # Inner coloured photo frame (classic baseball card proportion)
    bm = int(card_w * 0.095)
    ix0, iy0, ix1, iy1 = fx0 + bm, fy0 + bm, fx1 - bm, fy1 - int(card_h * 0.16)
    fd.rounded_rectangle(
        [ix0, iy0, ix1, iy1],
        radius=int(size * 0.018),
        fill=(105, 116, 242, 255),
    )

    # Stylized diamond / baseball field motif inside card frame
    mid_x = (ix0 + ix1) // 2
    mid_y = (iy0 + iy1) // 2 + int(card_h * 0.04)
    d_r = int((ix1 - ix0) * 0.30)
    fd.polygon(
        [(mid_x, mid_y - d_r), (mid_x + d_r, mid_y), (mid_x, mid_y + d_r), (mid_x - d_r, mid_y)],
        fill=(232, 169, 76, 255),
        outline=(250, 248, 242, 255),
    )
    # Centering crosshair ticks around frame
    tick = int(size * 0.025)
    tick_w = max(3, size // 140)
    for tx, ty, dx, dy in [
        (mid_x, iy0 - int(bm * 0.45), 0, tick),
        (mid_x, iy1 + int(bm * 0.45), 0, -tick),
        (ix0 - int(bm * 0.45), (iy0 + iy1) // 2, tick, 0),
        (ix1 + int(bm * 0.45), (iy0 + iy1) // 2, -tick, 0),
    ]:
        fd.line([(tx, ty), (tx + dx, ty + dy)], fill=(75, 87, 227, 220), width=tick_w)

    # Bottom nameplate bar on card
    bar_y0 = iy1 + int(card_h * 0.042)
    bar_h = int(card_h * 0.042)
    fd.rounded_rectangle(
        [ix0, bar_y0, ix0 + int((ix1 - ix0) * 0.65), bar_y0 + bar_h],
        radius=bar_h // 2,
        fill=(35, 42, 46, 190),
    )

    # Crisp "10" gem-mint gold seal badge in top-right corner of card
    badge_r = int(size * 0.095)
    bcx, bcy = fx1 - int(size * 0.02), fy0 + int(size * 0.05)
    fd.ellipse(
        [bcx - badge_r, bcy - badge_r, bcx + badge_r, bcy + badge_r],
        fill=(15, 157, 104, 255),
        outline=(250, 248, 242, 255),
        width=max(4, size // 90),
    )
    # Star-like inner dot / check mark inside badge
    s = int(badge_r * 0.44)
    fd.line(
        [(bcx - s, bcy + int(s * 0.08)), (bcx - int(s * 0.2), bcy + int(s * 0.72)), (bcx + s, bcy - int(s * 0.65))],
        fill=(255, 255, 255, 255),
        width=max(6, size // 55),
        joint="curve",
    )

    img = Image.alpha_composite(img, front_card)
    return img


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
    # anew must not put an older green in its place
    accent_file = accent_set / "Contents.json"
    if not accent_file.exists():
        accent_file.write_text(
            json.dumps(
                {
                    "colors": [
                        {
                            "color": {
                                "color-space": "srgb",
                                "components": {"alpha": "1.000", "blue": "0.275", "green": "0.369", "red": "0.086"},
                            },
                            "idiom": "universal",
                        },
                        {
                            "appearances": [{"appearance": "luminosity", "value": "dark"}],
                            "color": {
                                "color-space": "srgb",
                                "components": {"alpha": "1.000", "blue": "0.608", "green": "0.824", "red": "0.227"},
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
    ios_flat = Image.new("RGB", (1024, 1024), (25, 92, 69))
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
