"""Fatal process exits and cross-volume failures during ordinary, non-feeder publication."""

import base64
import errno
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, app_cards, backup, capture, catalogue  # noqa: E402


def _forbidden(*args, **kwargs):
    raise AssertionError("Unexpected scanner, server or reader")


def _service(library):
    state = app.CardApp(library, "", "")
    state._go_on = lambda: None
    state.reader_state = state.grader_state = _forbidden

    def sync(name, work, **options):
        job = app.Job(name, **options)
        job.keep_load.set()
        return work(job)

    state.start = sync
    return state


def _image(n):
    stream = io.BytesIO()
    card = Image.new("RGB", (200, 280), "ivory")
    card.paste((40 * n, 180 - 30 * n, 60), (12, 12, 184, 265))
    card.save(stream, "PNG")
    return stream.getvalue()


def _seed(tmp_path, *, existing=True):
    source, library = tmp_path / "pages", tmp_path / "library"
    source.mkdir()
    for n, stem in enumerate(("card1", "card1_b", "card2", "card2_b"), 1):
        (source / f"{stem}.png").write_bytes(_image(n))
    if existing:
        row = {"card_id": "Old-0001", "batch": "Old", "position": "1", "player": "Original"}
        capture.write_catalogue(library / "cards.csv", list(row), [row])
    return library


def _import(state, named, protected=True):
    source = state.library.parent / "pages"
    options = dict(batch="Box", protected=protected, check_before_add=True)
    if not named:
        return state.import_folder(options | {"folder": str(source)})

    def page(stem):
        return base64.b64encode((source / f"{stem}.png").read_bytes()).decode()

    cards = [dict(front=page(f"card{n}"), back=page(f"card{n}_b")) for n in (1, 2)]
    return state.upload_cards(options | dict(cards=cards, scan_pairing="named", upload_id="stable-id"),
                              scan_folder=True)


def _child(library, named, protected, cut):
    capture.scan_pages = capture.find_scanner = capture.list_scanners = capture.inspect_scanner = _forbidden
    capture.scanner_installed = lambda: False
    app.make_server = _forbidden
    state = _service(library)
    replace, link, commit = os.replace, os.link, catalogue._replace_db_contents

    def after_replace(src, dst):
        replace(src, dst)
        if cut == "mirror" and dst.name == "cards.csv":
            os._exit(87)

    def after_link(src, dst):
        if cut == "partial" and dst.name.startswith(".import-") and dst.parent.parent.name == "images":
            raise OSError(errno.EXDEV, "cross-volume")
        result = link(src, dst)
        if dst.name.startswith(".import-"):
            if cut == "stage":
                os._exit(87)
        elif ((cut == "original" and dst.parent.parent.name == "originals")
              or (cut == "crop" and dst.parent.parent.name == "images")):
            os._exit(87)
        return result

    def after_commit(*args, **kwargs):
        commit(*args, **kwargs)
        if cut == "commit" and any(row.get("batch") == "Box" for row in args[2]):
            os._exit(87)

    os.replace, os.link, catalogue._replace_db_contents = after_replace, after_link, after_commit
    if cut == "partial":
        copy = shutil.copyfileobj

        def interrupt(src, dst, *args, **kwargs):
            if Path(dst.name).name.startswith(".import-"):
                dst.write(src.read(47))
                dst.flush()
                os.fsync(dst.fileno())
                os._exit(87)
            return copy(src, dst, *args, **kwargs)

        shutil.copyfileobj = interrupt
    if cut == "before_added":
        state._added = lambda *a, **kw: os._exit(87)
    if cut == "all":
        capture.duplicates.mark_look_alikes = lambda *args, **kwargs: os._exit(87)
    _import(state, named, protected)
    raise AssertionError("Did not reach the interruption point")


if __name__ == "__main__":
    _child(Path(sys.argv[1]), sys.argv[2] == "True", sys.argv[3] == "True", sys.argv[4])


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.delenv("CARD_GRADING_NO_CSV_SYNC", raising=False)
    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, _forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app, "make_server", _forbidden)


def _cut(library, named, cut, protected=True):
    private = library.parent / "scratch"
    private.mkdir()
    run = subprocess.run([sys.executable, "-B", __file__, str(library), str(named), str(protected), cut],
                         env=dict(os.environ, TMPDIR=str(private), TEMP=str(private), TMP=str(private)), timeout=25)
    assert run.returncode == 87


def _files(root):
    return {p.relative_to(root) for d in ("images", "originals", "failed_scans")
            for p in (root / d).rglob("*") if p.is_file()}


def _rows(library):
    return [row for row in app.read_catalogue(library)[1] if row["batch"] == "Box"]


@pytest.mark.parametrize("cut", ["original", "commit"])
def test_reopen_database_only_import_after_process_exit(tmp_path, cut):
    library = _seed(tmp_path, existing=True)
    _cut(library, True, cut)
    state = _service(library)
    assert len(_rows(library)) == (2 if cut == "commit" else 0)
    _import(state, True, True)
    assert len(_rows(library)) == 2
    assert catalogue.review_data(library, "SELECT quantity FROM activity WHERE kind='add'") == [(2,)]
    assert not catalogue.review_data(library, "SELECT 1 FROM meta WHERE key='unexported_loads'")
    assert not (library / "cards.csv").exists()


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("cut", ["stage", "original", "crop", "all", "commit", "mirror", "before_added"])
@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_fatal_import_does_not_skip_positions_or_duplicate_on_retry(tmp_path, named, cut, protected):
    library = _seed(tmp_path, existing=protected)
    _cut(library, named, cut, protected)
    committed = cut in ("commit", "mirror", "before_added")
    assert len(catalogue.review_data(library, "SELECT 1 FROM cards WHERE batch='Box'")) == 2 * committed
    assert bool(catalogue.upload_receipt(library, "stable-id")) == (named and committed)
    if cut == "commit":
        assert not any(row["batch"] == "Box" for row in catalogue._read_csv_raw(library / "cards.csv")[1])

    # Either an app reopen or a backup can be the first operation after a process death.
    if protected:
        _service(library).close()
    disk = tmp_path / "disk"
    disk.mkdir()
    backup.back_up(library, disk)
    for copy in (library, disk / library.name):
        assert len(_files(copy)) == 8 * committed
        assert not app.list_failed_scans(copy)
        assert len(_rows(copy)) == 2 * committed
        assert catalogue._read_csv_raw(copy / "cards.csv")[1] == app.read_catalogue(copy)[1]
    state = _service(library)
    if named:
        with pytest.raises(app.ApiError) as error:
            _import(state, True, not protected)
        assert error.value.status == 412
    result = _import(state, named, protected)
    if committed:
        assert result["already_added"] if named else result == capture.ALREADY_ADDED
    rows = _rows(library)
    assert [row["card_id"] for row in rows] == ["Box-0001", "Box-0002"]
    assert len(_files(library)) == 8
    assert catalogue.review_data(library, "SELECT quantity FROM activity WHERE kind='add'") == [(2,)]
    assert all(app_cards.intact_sources(library, row) for row in rows)
    assert all((row.get("protection") == "manual") == protected for row in rows)
    assert sorted(p.read_bytes() for p in (tmp_path / "pages").iterdir()) == sorted(_image(n) for n in range(1, 5))
    _import(state, named, protected)
    assert len(_rows(library)) == (2 if named else 4)  # intentional imports remain separate


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("kind", ["images", "originals"])
@pytest.mark.parametrize("full", [False, True])
def test_move_cannot_publish_a_short_copy_or_a_false_receipt(tmp_path, monkeypatch, named, kind, full):
    library = _seed(tmp_path)
    state = _service(library)
    link, copy = os.link, shutil.copyfileobj
    folder = library / kind / "Box"

    def cross_volume(src, dst):
        if Path(dst).parent == folder and Path(src).parent != folder:
            raise OSError(errno.EXDEV, "simulated cross-volume move")
        return link(src, dst)

    def partial(src, dst, **kwargs):
        if Path(dst.name).parent == folder:
            dst.write(b"half a file")
            if full:
                raise OSError(errno.ENOSPC, "disk full")
            return dst
        return copy(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", cross_volume)
        patch.setattr(shutil, "copyfileobj", partial)
        with pytest.raises((capture.CaptureError, OSError), match="verify|disk full"):
            _import(state, named)
    assert not _rows(library) and not _files(library)
    assert not catalogue.upload_receipt(library, "stable-id")
    _import(state, named)
    assert [row["card_id"] for row in _rows(library)] == ["Box-0001", "Box-0002"]
    assert all(app_cards.intact_sources(library, row) for row in _rows(library))


@pytest.mark.parametrize("same_time", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_post_commit_external_csv_edit_is_not_overwritten(tmp_path, same_time):
    library = _seed(tmp_path)
    _cut(library, True, "commit")
    csv = library / "cards.csv"
    st = csv.stat()
    external = csv.read_bytes().replace(b"Original", b"Adjusted")
    csv.write_bytes(external)
    if same_time:
        os.utime(csv, ns=(st.st_atime_ns, st.st_mtime_ns))
    state = _service(library)
    assert csv.read_bytes() == external
    assert app.read_catalogue(library)[1][0]["player"] == "Adjusted"
    assert [row["card_id"] for row in _rows(library)] == ["Box-0001", "Box-0002"]
    assert catalogue.review_data(library, "SELECT 1 FROM activity WHERE kind='edit'")
    assert _import(state, True)["already_added"]  # an outside edit cannot turn a receipt into a new import
    assert len(_files(library)) == 8


def test_numbered_archive_must_still_be_intact_when_the_cards_commit(tmp_path, monkeypatch):
    library = _seed(tmp_path)
    for i, path in enumerate(sorted((tmp_path / "pages").glob("*.png")), 1):
        with Image.open(path) as image:
            image.save(path.with_name(f"page_{i:04d}.tif"), dpi=(300, 300))
        path.unlink()
    mark = capture.duplicates.mark_look_alikes
    moved = tmp_path / "put-aside.tif"

    def move_page(*args, **kwargs):
        next(library.rglob("page_0001.tif")).rename(moved)
        return mark(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(capture.duplicates, "mark_look_alikes", move_page)
        with pytest.raises((capture.CaptureError, OSError)):
            _import(_service(library), False)
    assert not _rows(library) and not any(p.parts[0] == "images" for p in _files(library))
    assert not catalogue.review_data(library, "SELECT 1 FROM activity WHERE kind='add'")
    assert moved.read_bytes() == (tmp_path / "pages" / "page_0001.tif").read_bytes()
    moved.rename(next(library.rglob("manifest.json")).parent / "page_0001.tif")
    _import(_service(library), False)
    assert [row["card_id"] for row in _rows(library)] == ["Box-0001", "Box-0002"]
    assert all(app_cards.intact_sources(library, row) for row in _rows(library))


def _outside_edit(path, before, after):
    stat = path.stat()
    data = path.read_bytes()
    assert before in data and len(before) == len(after)
    path.write_bytes(data.replace(before, after))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


@pytest.mark.usefixtures("csv_mirror")
def test_named_receipt_checks_same_size_spreadsheet_edit_after_publication(tmp_path):
    library = _seed(tmp_path)
    _cut(library, True, "before_added")
    state = _service(library)
    _outside_edit(library / "cards.csv", b"Box-0001_front.jpg", b"Box-0002_front.jpg")
    with pytest.raises(app.ApiError) as refusal:
        _import(state, True)
    assert refusal.value.status == 409 and len(_rows(library)) == 2


@pytest.mark.usefixtures("csv_mirror")
def test_backup_sees_a_second_edit_to_an_older_mirror_even_if_the_file_time_is_restored(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "commit")
    path = library / "cards.csv"
    _outside_edit(path, b"Original", b"External")
    _service(library).close()
    assert app.read_catalogue(library)[1][0]["player"] == "External"
    _outside_edit(path, b"External", b"Adjusted")
    disk = tmp_path / "backup"
    disk.mkdir()
    backup.back_up(library, disk)
    for copy in (library, disk / library.name):
        assert app.read_catalogue(copy)[1][0]["player"] == "Adjusted"
        assert len(_rows(copy)) == 2 and len(_files(copy)) == 8


@pytest.mark.usefixtures("csv_mirror")
def test_startup_export_does_not_clobber_an_unrelated_temporary_file(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "commit")
    other = library / "cards.csv.tmp"
    other.write_bytes(b"unrelated work saved while the app was closed")
    _service(library).close()
    assert other.is_file() and other.read_bytes() == b"unrelated work saved while the app was closed"
    assert len(_rows(library)) == 2
    assert catalogue._read_csv_raw(library / "cards.csv")[1] == app.read_catalogue(library)[1]


def test_recovery_never_removes_a_changed_file_or_part_of_a_disputed_load(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "all")
    files = sorted(_files(library))
    last = library / files[-1]
    original = last.read_bytes()
    last.write_bytes(b"a different image")
    state = _service(library)
    with pytest.raises(capture.CaptureError, match="interrupted"):
        _import(state, False)
    assert not _rows(library) and sorted(_files(library)) == files
    assert last.read_bytes() == b"a different image"
    last.write_bytes(original)
    _import(state, False)
    assert [r["card_id"] for r in _rows(library)] == ["Box-0001", "Box-0002"]


@pytest.mark.usefixtures("csv_mirror")
def test_sqlite_only_import_does_not_rewrite_an_older_mirror(tmp_path, monkeypatch):
    library = _seed(tmp_path)
    csv = library / "cards.csv"
    before = csv.read_bytes()
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    _cut(library, True, "commit")
    state = _service(library)
    assert _import(state, True)["already_added"]
    assert csv.read_bytes() == before and len(_rows(library)) == 2


def test_recovery_refuses_an_identical_but_unrelated_replacement_after_a_crash(tmp_path):
    library = _seed(tmp_path)
    _cut(library, True, "original")
    path = next((library / "originals" / "Box").glob("*_source_1.png"))
    saved = tmp_path / "put-aside.png"
    path.rename(saved)
    shutil.copy2(saved, path)
    state = _service(library)
    with pytest.raises(app.ApiError, match="interrupted") as refusal:
        _import(state, True)
    assert refusal.value.status == 409 and path.read_bytes() == saved.read_bytes()
    assert not catalogue.upload_receipt(library, "stable-id")
    os.replace(saved, path)
    _import(state, True)
    assert [r["card_id"] for r in _rows(library)] == ["Box-0001", "Box-0002"]


def test_recovery_must_not_unlink_any_member_referenced_by_another_row(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "all")
    files = _files(library)
    columns, rows = app.read_catalogue(library)
    rows[0]["back_original"] = "originals/Box/Box-0002_source_2.png"
    capture.write_catalogue(library / "cards.csv", columns, rows)
    state = _service(library)
    with pytest.raises(capture.CaptureError, match="interrupted"):
        _import(state, False)
    disk = tmp_path / "disk"
    disk.mkdir()
    with pytest.raises(backup.BackupError, match="interrupted"):
        backup.back_up(library, disk)
    assert _files(library) == files
    assert not _rows(library)


def test_post_commit_library_swap_cannot_leave_a_receipt_in_an_empty_replacement(tmp_path, monkeypatch):
    library = _seed(tmp_path)
    original, state = tmp_path / "original", _service(library)
    deliver = capture.import_cards

    def move(*args, **kwargs):
        rows = deliver(*args, **kwargs)
        library.rename(original)
        library.mkdir()
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(capture, "import_cards", move)
        with pytest.raises((app.ApiError, capture.CaptureError)):
            _import(state, True)
    assert len(_rows(original)) == 2 and catalogue.upload_receipt(original, "stable-id")
    assert not _rows(library) and not app.known_uploads(library)
    assert not catalogue.upload_receipt(library, "stable-id")
    assert _import(_service(original), True)["already_added"]


def test_changed_folder_side_selection_cannot_duplicate_an_unacknowledged_load(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "before_added")
    state = _service(library)
    with pytest.raises(capture.CaptureError):
        state.import_folder(dict(folder=str(tmp_path / "pages"), batch="Box", protected=True,
                                 single_sided=True, check_before_add=True))
    assert _import(state, False) == capture.ALREADY_ADDED
    assert [row["card_id"] for row in _rows(library)] == ["Box-0001", "Box-0002"]
    assert catalogue.review_data(library, "SELECT quantity FROM activity WHERE kind='add'") == [(2,)]


def test_changed_staging_file_survives_recovery(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "stage")
    staged, = library.rglob(".import-*.tmp")
    staged.rename(tmp_path / "interrupted.png")
    staged.write_bytes(b"unrelated later file")
    _service(library).close()
    assert staged.is_file() and staged.read_bytes() == b"unrelated later file"
    with pytest.raises(capture.CaptureError, match="interrupted"):
        capture.check_recovery(library)


def test_recovery_respects_equivalent_catalogue_paths(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "all")
    files = _files(library)
    columns, rows = app.read_catalogue(library)
    rows[0]["back_original"] = "originals/./Box/Box-0002_source_2.png"
    capture.write_catalogue(library / "cards.csv", columns, rows)
    _service(library).close()
    assert _files(library) == files


@pytest.mark.parametrize("changed_field", ["protection", "batch", "front_file", "front_input_sha256"])
def test_retry_must_not_confirm_a_load_whose_capture_fields_changed(tmp_path, changed_field):
    library = _seed(tmp_path)
    _cut(library, False, "commit")
    state = _service(library)
    columns, rows = app.read_catalogue(library)
    row = rows[-1]
    if changed_field == "front_file":
        row["front_file"], row["back_file"] = row["back_file"], row["front_file"]
    else:
        row[changed_field] = {"protection": "", "batch": "Other", "front_input_sha256": "0" * 64}[changed_field]
    capture.write_catalogue(library / "cards.csv", columns, rows)
    with pytest.raises(capture.CaptureError):
        _import(state, False)
    assert len(app.read_catalogue(library)[1]) == len(rows)


@pytest.mark.parametrize("cut", ["commit", "all"])
@pytest.mark.usefixtures("csv_mirror")
def test_same_length_same_mtime_edit_preserved_in_database_and_backup(tmp_path, monkeypatch, cut):
    library = _seed(tmp_path)
    path = library / "cards.csv"
    if cut == "commit":
        _cut(library, False, cut)

    def change(*args, **kwargs):
        stat = path.stat()
        path.write_bytes(path.read_bytes().replace(b"Original", b"External"))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    if cut == "all":
        monkeypatch.setattr(capture.duplicates, "mark_look_alikes", change)
        with pytest.raises(catalogue.CatalogueChanged):
            _import(_service(library), False)
    else:
        change()
    _service(library).close()
    disk = tmp_path / "backup"
    disk.mkdir()
    backup.back_up(library, disk)
    for copy in (library, disk / library.name):
        assert app.read_catalogue(copy)[1][0]["player"] == "External"
        assert len(_rows(copy)) == (2 if cut == "commit" else 0)
        assert len(_files(copy)) == (8 if cut == "commit" else 0)
    # A second edit of the older mirror cannot delete the newly added cards either.
    path.write_bytes(path.read_bytes().replace(b"External", b"Edited again"))
    assert app.read_catalogue(library)[1][0]["player"] == "Edited again"
    assert len(_rows(library)) == (2 if cut == "commit" else 0)


@pytest.mark.usefixtures("csv_mirror")
def test_staged_file_and_aliased_csv_reference_are_not_discarded(tmp_path):
    library = _seed(tmp_path)
    columns, rows = app.read_catalogue(library)
    rows[0]["front_original"] = "originals/./Box/Box-0001_source_0.png"
    path = library / "cards.csv"
    capture.write_catalogue(path, columns, rows)
    _cut(library, False, "all")
    stat = path.stat()
    path.write_bytes(path.read_bytes().replace(b"_source_0", b"_source_1"))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _service(library).close()
    assert len(_files(library)) == 8


@pytest.mark.parametrize("change", ["different_folder", "batch", "protection", "upload"])
def test_recovery_only_acknowledges_the_original_operation(tmp_path, change):
    library = _seed(tmp_path)
    _cut(library, False, "before_added")
    state = _service(library)
    source = tmp_path / "pages"
    options = dict(batch="Box", protected=True, check_before_add=True, folder=str(source))
    if change == "different_folder":
        copy = shutil.copytree(source, tmp_path / "other")
        state.import_folder(options | {"folder": str(copy)})
    elif change == "upload":
        cards = [{side: base64.b64encode((source / f"card{i}{suffix}.png").read_bytes()).decode()
                  for side, suffix in (("front", ""), ("back", "_b"))} for i in (1, 2)]
        state.upload_cards(options | dict(cards=cards, scan_pairing="named"), scan_folder=True)
    else:
        with pytest.raises(capture.CaptureError, match="settings"):
            state.import_folder(options | ({"batch": "Other"} if change == "batch" else {"protected": False}))
    assert _import(state, False) == capture.ALREADY_ADDED
    assert len(_rows(library)) == (4 if change in ("different_folder", "upload") else 2)


@pytest.mark.parametrize("interrupted", [False, True])
def test_concurrent_unnamed_imports_cannot_both_add_the_same_retry(tmp_path, interrupted):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    library = _seed(tmp_path)
    if interrupted:
        _cut(library, False, "before_added")
    barrier = Barrier(2)

    def submit(state):
        start = state.start

        def wait(*args, **kwargs):
            barrier.wait(timeout=10)
            return start(*args, **kwargs)

        state.start = wait
        try:
            return _import(state, False)
        except capture.CaptureError as error:
            assert "Another import" in str(error)
            return "overlap"

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, [_service(library), _service(library)]))
    assert len(_rows(library)) == 2 and len(_files(library)) == 8
    assert catalogue.review_data(library, "SELECT quantity FROM activity WHERE kind='add'") == [(2,)]
    if interrupted:
        assert capture.ALREADY_ADDED in results
    assert not catalogue.review_data(library, "SELECT slot FROM import_publications")
    _import(_service(library), False)
    assert len(_rows(library)) == 4


@pytest.mark.parametrize("named", [True, False])
def test_destination_change_during_review_cannot_redirect_an_import(tmp_path, monkeypatch, named):
    library = _seed(tmp_path)
    reviewed = tmp_path / "reviewed"
    state = _service(library)

    def swap(*args, **kwargs):
        library.rename(reviewed)
        library.mkdir()
        return {}

    monkeypatch.setattr(app.capture_quality, "load_review", lambda *a: swap)
    with pytest.raises(capture.CaptureError, match="library changed"):
        _import(state, named)
    for location in (reviewed, library):
        assert not _rows(location) and not _files(location)


@pytest.mark.parametrize("numbered", [False, True])
def test_exclusive_publication_cannot_replace_a_file_arriving_during_import(tmp_path, monkeypatch, numbered):
    library = _seed(tmp_path)
    if numbered:
        for i, path in enumerate(sorted((tmp_path / "pages").glob("*.png")), 1):
            with Image.open(path) as image:
                image.save(path.with_name(f"page_{i:04d}.tif"), dpi=(300, 300))
            path.unlink()
    link = os.link
    final = library / "images/Box/Box-0001_front.jpg"

    def interpose(source, target):
        if target == final:
            final.write_bytes(b"another file")
        return link(source, target)

    monkeypatch.setattr(os, "link", interpose)
    with pytest.raises((OSError, capture.CaptureError)):
        _import(_service(library), False)
    assert not _rows(library) and final.read_bytes() == b"another file"
    _service(library).close()
    assert final.read_bytes() == b"another file"


@pytest.mark.parametrize("full", [False, True])
def test_interrupted_numbered_copy_keeps_the_archive_and_reuses_position_one(tmp_path, monkeypatch, full):
    library = _seed(tmp_path)
    for i, path in enumerate(sorted((tmp_path / "pages").glob("*.png")), 1):
        with Image.open(path) as image:
            image.save(path.with_name(f"page_{i:04d}.tif"), dpi=(300, 300))
        path.unlink()
    link = os.link
    copy = shutil.copyfileobj
    folder = library / "images" / "Box"

    def cross_volume(src, dst):
        if dst.parent == folder and src.parent != folder:
            raise OSError(errno.EXDEV, "cross-device copy")
        return link(src, dst)

    def short(src, dst, **kwargs):
        if Path(dst.name).parent == folder:
            dst.write(b"a partial copy")
            if full:
                raise OSError(errno.ENOSPC, "disk full")
            return
        return copy(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", cross_volume)
        patch.setattr(shutil, "copyfileobj", short)
        with pytest.raises((capture.CaptureError, OSError), match="verify|disk full"):
            _import(_service(library), False)
    assert not _rows(library) and not list(folder.iterdir())
    assert len(list(library.rglob("manifest.json"))) == 1
    _import(_service(library), False)
    assert [row["card_id"] for row in _rows(library)] == ["Box-0001", "Box-0002"]
    assert all(app_cards.intact_sources(library, row) for row in _rows(library))


def test_silently_truncated_backup_copy_does_not_replace_a_good_backup(tmp_path, monkeypatch):
    library = _seed(tmp_path)
    _import(_service(library), True)
    destination = tmp_path / "external"
    destination.mkdir()
    backup.back_up(library, destination)
    source = library / "private_notes.txt"
    source.write_bytes(b"previous notes")
    backup.back_up(library, destination)
    source.write_bytes(b"new notes to preserve")
    copy = shutil.copy2

    def short(src, dst, *args, **kwargs):
        if src == source:
            Path(dst).write_bytes(b"new")
            return dst
        return copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", short)
    with pytest.raises(backup.BackupError, match="verify"):
        backup.back_up(library, destination)
    assert (destination / library.name / source.name).read_bytes() == b"previous notes"


@pytest.mark.parametrize("field", ["front_file", "back_original"])
def test_no_false_receipt_when_uploaded_media_is_now_missing(tmp_path, field):
    library = _seed(tmp_path)
    _import(_service(library), True)
    (library / _rows(library)[1][field]).unlink()
    with pytest.raises(app.ApiError, match="saved images") as error:
        _import(_service(library), True)
    assert error.value.status == 409 and len(_rows(library)) == 2


def _photos(library):
    cards = [dict(front=base64.b64encode(_image(1)).decode(), back=base64.b64encode(_image(2)).decode())]
    return dict(cards=cards, batch="Box", protected=True, library_key=app.dashboard.source(library)["key"])


def test_upload_cannot_change_library_during_decode(tmp_path, monkeypatch):
    library = _seed(tmp_path)
    state, original = _service(library), tmp_path / "original"
    decode = app.capture_quality.decode_image

    def move(*args, **kwargs):
        if not original.exists():
            library.rename(original)
            library.mkdir()
        return decode(*args, **kwargs)

    monkeypatch.setattr(app.capture_quality, "decode_image", move)
    with pytest.raises((app.ApiError, capture.CaptureError)):
        state.upload_cards(_photos(library) | {"upload_id": "during-decode"})
    for root in (original, library):
        assert not _rows(root) and not _files(root)
        assert not catalogue.upload_intent(root, "during-decode")
        assert not catalogue.upload_receipt(root, "during-decode")


@pytest.mark.parametrize("name", ["card_0001.jpg", "card_0001_b.jpg"])
def test_upload_cannot_confirm_a_short_but_decodable_photo(tmp_path, monkeypatch, name):
    library = _seed(tmp_path)
    state, write = _service(library), Path.write_bytes
    options = _photos(library) | {"upload_id": "partial-photo"}

    def short(path, data):
        return write(path, data[:-12] if path.name == name else data)  # PNG without IEND still decodes.

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", short)
        with pytest.raises((app.ApiError, capture.CaptureError, OSError)):
            state.upload_cards(options)
    assert not _rows(library) and not _files(library)
    assert not catalogue.upload_receipt(library, "partial-photo")
    state.upload_cards(options)
    row, = _rows(library)
    assert {(library / row[k]).read_bytes() for k in ("front_original", "back_original")} == {_image(1), _image(2)}


@pytest.mark.parametrize("named", [True, False])
def test_cross_volume_exit_mid_copy_does_not_block_retry_or_backup(tmp_path, named):
    library = _seed(tmp_path)
    _cut(library, named, "partial")
    partial, = library.rglob(".import-*.tmp")
    assert partial.stat().st_size == 47
    prefix = partial.read_bytes()
    state = _service(library)
    disk = tmp_path / "disk"
    disk.mkdir()
    backup.back_up(library, disk)
    for root in (library, disk / library.name):
        assert not _rows(root) and not catalogue.upload_receipt(root, "stable-id")
        assert not [p for p in _files(root) if p.name.startswith("Box-")]
        retained, = (root / ".interrupted_imports").glob("*.partial")
        assert retained.read_bytes() == prefix
    _import(state, named)
    assert [row["card_id"] for row in _rows(library)] == ["Box-0001", "Box-0002"]
    assert all(app_cards.intact_sources(library, row) for row in _rows(library))
    assert catalogue.review_data(library, "SELECT quantity FROM activity WHERE kind='add'") == [(2,)]


def test_unnamed_replay_refuses_a_redirected_image_directory(tmp_path):
    library = _seed(tmp_path)
    _cut(library, False, "before_added")
    images, outside = library / "images" / "Box", tmp_path / "outside"
    images.rename(outside)
    images.symlink_to(outside, target_is_directory=True)
    state = _service(library)
    with pytest.raises(capture.CaptureError):
        _import(state, False)
    images.unlink()
    outside.rename(images)
    assert _import(state, False) == capture.ALREADY_ADDED
    assert len(_rows(library)) == 2


@pytest.mark.parametrize("field,value", [("protection", ""), ("front_input_sha256", "0" * 64)])
def test_named_retry_cannot_confirm_changed_capture_fields(tmp_path, field, value):
    library = _seed(tmp_path)
    _import(_service(library), True)
    columns, rows = app.read_catalogue(library)
    rows[-1][field] = value
    capture.write_catalogue(library / "cards.csv", columns, rows)
    with pytest.raises(app.ApiError) as error:
        _import(_service(library), True)
    assert error.value.status == 409 and len(_rows(library)) == 2


def test_overlapping_unnamed_photo_uploads_include_decode_time(tmp_path, monkeypatch):
    library = _seed(tmp_path)
    first, second, options = _service(library), _service(library), _photos(library)
    decode = app.capture_quality.decode_image

    def finish_second(*args, **kwargs):
        monkeypatch.setattr(app.capture_quality, "decode_image", decode)
        second.upload_cards(options)
        return decode(*args, **kwargs)

    monkeypatch.setattr(app.capture_quality, "decode_image", finish_second)
    with pytest.raises((app.ApiError, capture.CaptureError)):
        first.upload_cards(options)
    assert len(_rows(library)) == 1
    assert catalogue.review_data(library, "SELECT quantity FROM activity WHERE kind='add'") == [(1,)]


@pytest.mark.parametrize("kind", ["crop", "raw", "archive", "fragment", "same-length"])
def test_a_missing_or_damaged_source_cannot_replace_the_last_complete_backup(tmp_path, kind):
    library = _seed(tmp_path)
    if kind == "archive":
        for i, path in enumerate(sorted((tmp_path / "pages").glob("*.png")), 1):
            with Image.open(path) as image:
                image.save(path.with_name(f"page_{i:04d}.tif"), dpi=(300, 300))
            path.unlink()
    elif kind == "fragment":
        (tmp_path / "pages/card1_b.png").write_bytes(b"damaged page")
    _import(_service(library), False)
    row = _rows(library)[0]
    disk = tmp_path / "backup"
    disk.mkdir()
    backup.back_up(library, disk)
    relative = row[{"crop": "front_file", "raw": "front_original", "archive": "back_original",
                    "fragment": "back_fragment", "same-length": "front_original"}[kind]]
    source, saved = library / relative, disk / library.name / relative
    contents = saved.read_bytes()
    assert source.read_bytes() == contents
    if kind == "same-length":
        stamp = source.stat()
        source.write_bytes(contents[::-1])
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    else:
        source.unlink()
    with pytest.raises(backup.BackupError, match="verify|original"):
        backup.back_up(library, disk)
    assert saved.read_bytes() == contents and len(_rows(disk / library.name)) == 2
