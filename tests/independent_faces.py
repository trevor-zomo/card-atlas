"""Use distinct files for synthetic cards while keeping every fixture pixel and its DPI."""

from pathlib import Path


def independent_faces(library, row):
    result = dict(row)
    for field in ("front_file", "back_file"):
        rel = Path(row[field])
        own = rel.with_name(row["card_id"] + "-" + rel.name)
        with (library / own).open("xb") as stream:
            stream.write((library / rel).read_bytes())
        assert not (library / own).samefile(library / rel)
        result[field] = str(own)
    return result


def linked_key(library, row, readings=None):
    """Issue the current linked receipt, distinct from a single-pass receipt."""
    from card_grading import grader

    return grader.measurement_seal(grader.measurement_source(library, row), row,
                                   row if readings is None else readings, linked=True)


def linked_reading(readings, library=None, row=None, rescans=()):
    """Bind mock measurements to the actual files, including single duplex passes."""
    from card_grading import grader, scan_backing

    if not rescans:
        if library and row and row.get("back_file"):
            source = grader.measurement_source(library, row)
            assert source
            return readings | {scan_backing.MEASURE_MEDIA: grader.measurement_seal(source, row, readings)}
        return readings
    keys = [linked_key(library, scan, readings) for scan in (row, *rescans)]
    assert all(keys)
    return readings | {scan_backing.MEASURE_MEDIA: "|".join(sorted(keys))}
