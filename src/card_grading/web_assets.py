"""Load one validated CardAtlas web build. Only these public URLs are served."""

from __future__ import annotations

import gzip
import hashlib
import json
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
    for ext, mime in (("js", "application/javascript"), ("css", "text/css")):
        name = "app." + ext
        packed = (compiled / (name + ".gz")).read_bytes()
        asset = Asset(mime + "; charset=utf-8", gzip.decompress(packed), packed, immutable=True)
        if asset.digest != manifest["assets"][name] or html.count("/static/" + name) != 1:
            raise ValueError(f"Web build does not match {name}. Rebuild with bun run build.")
        path = f"/static/app.{asset.digest[:16]}.{ext}"
        html = html.replace("/static/" + name, path)
        assets[path] = asset
    page = html.encode()
    assets["/"] = Asset("text/html; charset=utf-8", page, gzip.compress(page, mtime=0))
    return assets
