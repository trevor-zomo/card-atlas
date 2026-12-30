"""Build retired CardAtlas receipts without depending on the current version ordering."""

import hashlib

from card_grading import edge_review, scan_backing


def prior_seal(source, row, readings, version):
    assert source and "|" not in version
    key = scan_backing.assessment_key(row, readings | {scan_backing.MEASURE_MEDIA: ""})
    if edge_review.newly_checked_pair(row):
        key = "loose-perimeter-v3:" + key
    elif row.get("scan_pairing") == "direct":
        key = "direct-perimeter-v2:" + key
    prefix = version + ":" if version != "unversioned" else ""
    return hashlib.sha256((source + prefix + key).encode()).hexdigest()
