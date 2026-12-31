"""Load one validated CardAtlas web build. Only these public URLs are served."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import zlib
from dataclasses import dataclass
from functools import cached_property, lru_cache
from http import HTTPStatus
from pathlib import Path

from card_grading.app_settings import STATIC_DIR, ApiError


@dataclass(frozen=True)
class Asset:
    mime: str
    body: bytes
    compressed: bytes | None = None
    immutable: bool = False
    brotli: bytes | None = None

    @cached_property
    def digest(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


@lru_cache(maxsize=2)
def web_assets(root: Path = STATIC_DIR) -> dict[str, Asset]:
    try:
        return _load(root)
    except (OSError, EOFError, zlib.error, ValueError, TypeError, KeyError) as error:
        raise ApiError("CardAtlas web files are missing or damaged. Reinstall or run bun run build.",
                       HTTPStatus.INTERNAL_SERVER_ERROR) from error


def _load(root: Path) -> dict[str, Asset]:
    """Bind immutable URLs to the actual bytes before publishing the HTML."""
    compiled = root / "compiled"
    manifest = json.loads((compiled / "manifest.json").read_bytes())
    html = (root / "index.html").read_text(encoding="utf-8")
    assets = {"/static/cards.svg": Asset("image/svg+xml", (root / "cards.svg").read_bytes())}
    def brotli(name: str) -> bytes:
        packed = (compiled / (name + ".br")).read_bytes()
        if hashlib.sha256(packed).hexdigest() != manifest["brotli"][name]:
            raise ValueError(f"Invalid web asset {name}.br")
        return packed

    names = manifest["assets"]
    if not isinstance(names, dict) or not {"app.js", "app.css"} <= names.keys():
        raise ValueError("Missing web entry")
    for name in names:
        if name != "app.css" and not re.fullmatch(r"[a-z][a-z-]{0,31}\.js", name):
            raise ValueError(f"Unexpected web asset {name}")
        stem, ext = name.split(".")
        mime = "text/css" if ext == "css" else "application/javascript"
        packed = (compiled / (name + ".gz")).read_bytes()
        asset = Asset(mime + "; charset=utf-8", gzip.decompress(packed), packed, immutable=True, brotli=brotli(name))
        if asset.digest != names[name]:
            raise ValueError(f"Web build does not match {name}. Rebuild with bun run build.")
        path = f"/static/{stem}.{asset.digest[:16]}.{ext}"
        if stem == "app":
            if html.count("/static/" + name) != 1:
                raise ValueError(f"Unexpected template entry {name}")
            html = html.replace("/static/" + name, path)
        assets[path] = asset
    entry = assets[f'/static/app.{names["app.js"][:16]}.js']
    references = {url.decode() for url in re.findall(rb"/static/[a-z-]+\.[a-f0-9]{16}\.js", entry.body)}
    chunks = {path for path in assets if path.endswith(".js") and not path.startswith("/static/app.")}
    if chunks != references:
        raise ValueError("Incomplete web build")
    page = html.encode()
    # The development server adds its reload script after the build.
    br = brotli("index.html") if hashlib.sha256(page).hexdigest() == manifest["page"] else None
    assets["/"] = Asset("text/html; charset=utf-8", page, gzip.compress(page, mtime=0), brotli=br)
    return assets
