"""A checkout detects stale bundles. An installed app needs only the compiled files."""

import gzip
import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from card_grading.app_settings import STATIC_DIR, ApiError
from card_grading.web_assets import web_assets

ROOT = Path(__file__).resolve().parents[1]


def test_centering_guides_match_the_visible_borders_and_hold_disputed_ratios(js_runtime):
    subprocess.run([js_runtime, "tests/detail_centering_test.js"], cwd=ROOT, check=True, timeout=30)


@pytest.mark.skipif(importlib.util.find_spec("setuptools") is None, reason="Wheel check needs the build backend")
def test_wheel_contains_the_app_and_the_standalone_review_assets(tmp_path):
    # Build from the same inputs as the container, without an editable checkout or stale egg-info.
    for name in ("LICENSE", "README.md", "pyproject.toml"):
        shutil.copy2(ROOT / name, tmp_path)
    shutil.copytree(STATIC_DIR.parent, tmp_path / "src/card_grading", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run([sys.executable, "-c", 'import setuptools.build_meta as b; b.build_wheel("dist")'],
                   cwd=tmp_path, capture_output=True, text=True, check=True, timeout=60)
    wheel, = (tmp_path / "dist").glob("*.whl")
    expected = {"index.html", "cards.svg", "compiled/manifest.json", "compiled/index.html.br"}
    for asset in json.loads((STATIC_DIR / "compiled/manifest.json").read_text())["assets"]:
        expected.update({f"compiled/{asset}.gz", f"compiled/{asset}.br"})
    for kind in ("recovery", "precision", "severity"):
        expected.update({f"{kind}.css", f"js/{kind}.js"})
    with zipfile.ZipFile(wheel) as package:
        prefix = "card_grading/app_static/"
        assert {p.removeprefix(prefix) for p in package.namelist() if p.startswith(prefix)} == expected
        for name in expected:
            assert package.read(prefix + name) == (STATIC_DIR / name).read_bytes()


@pytest.fixture
def web_copy(tmp_path):
    shutil.copytree(ROOT / "frontend", tmp_path / "frontend")
    return shutil.copytree(STATIC_DIR, tmp_path / "src/card_grading/app_static")


@pytest.mark.parametrize("damage", ["missing", "truncated", "mismatched", "template", "worker", "brotli"])
def test_incomplete_build_never_publishes_a_broken_page(web_copy, damage):
    script = web_copy / "compiled/app.js.gz"
    if damage in ("worker", "brotli"):
        script = web_copy / ("compiled/guide-worker.js.gz" if damage == "worker" else "compiled/app.css.br")
    packed = script.read_bytes()
    page = web_copy / "index.html"
    template = page.read_bytes()
    if damage == "missing":
        script.unlink()
    elif damage in ("truncated", "worker", "brotli"):
        script.write_bytes(packed[:10])
    elif damage == "mismatched":
        script.write_bytes(gzip.compress(b"wrong version"))
    else:
        page.write_bytes(template.replace(b"/static/app.js", b"/static/old.js"))
    with pytest.raises(ApiError, match="bun run build") as failure:
        web_assets(web_copy)
    assert failure.value.status == 500
    script.write_bytes(packed)
    page.write_bytes(template)
    assert web_assets(web_copy)["/"].body == web_assets()["/"].body


def test_quick_check_detects_unbuilt_sources(js_runtime, tmp_path, web_copy):
    def check():
        return subprocess.run([js_runtime, "-e", 'import("./frontend/build.mjs").then(m => m.checkSources())'],
                              cwd=tmp_path, capture_output=True, text=True, timeout=15)

    assert check().returncode == 0
    extra = web_copy / "js/another.js"
    extra.write_text("const another = true;")
    result = check()
    assert result.returncode and "entries.json" in result.stderr
    extra.unlink()
    (web_copy / "styles.css").write_text("body { color: red; }")
    result = check()
    assert result.returncode and "bun run build" in result.stderr


@pytest.mark.skipif(not shutil.which("bun"), reason="Building web assets requires Bun 1.5")
def test_bun_rebuild_is_reproducible_and_type_errors_preserve_last_build(tmp_path, web_copy):
    def build(*args):
        return subprocess.run(["bun", "frontend/build.mjs", *args], cwd=tmp_path,
                              capture_output=True, text=True, timeout=30)

    def files():
        return {file.name: file.read_bytes() for file in (web_copy / "compiled").iterdir()}

    saved = files()
    result = build("--check")
    assert result.returncode == 0, result.stdout + result.stderr
    core = web_copy / "js/core.js"
    original_js = core.read_text()
    core.write_text(original_js + '\n$("guide-grade").showModal();\n')
    result = build()
    assert result.returncode and "TS2339" in result.stdout + result.stderr
    assert files() == saved
    core.write_text(original_js)
    html = web_copy / "index.html"
    original_html = html.read_text()
    html.write_text(original_html.replace('<select id="guide-grade"', '<div id="guide-grade"'))
    result = build()
    assert result.returncode and "TS2339" in result.stdout + result.stderr
    assert files() == saved
    html.write_text(original_html)
    progress = web_copy / "js/progress.ts"
    original = progress.read_text()
    progress.write_text(original + '\nconst invalidCount: number = "one";\n')
    result = build()
    assert result.returncode and "TS2322" in result.stdout + result.stderr
    assert files() == saved
    progress.write_text(original.replace("Starting the feeder", "Powering up"))
    assert build("--check").returncode != 0 and files() == saved
    assert build().returncode == 0
    updated = files()
    assert updated["app.css.gz"] == saved["app.css.gz"]
    assert updated["app.js.gz"] != saved["app.js.gz"]
    assert b"Powering up" in gzip.decompress(updated["app.js.gz"])
    progress.write_text(original)
    assert build().returncode == 0 and files() == saved
