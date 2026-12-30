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
