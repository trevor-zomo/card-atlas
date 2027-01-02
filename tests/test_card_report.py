"""Read made-up replies in the FF-680W's own format. No driver and no scanner."""

import json

import pytest

from card_grading import card_report

SERIAL = "X9TEST0042"


def _entry(name, data="", header=""):
    entry = {"ms": 1.0, "header": f"{name:4}x{len(data):07x}{header}#---"}
    return entry | ({"data": data + "#---"} if data else {})


def _check(info="", live="", limits="", values=""):
    """The order of a full check. Everything after the first FIN is maintenance data."""
    normal = [_entry("INFO", info), _entry("CAPA", "#ADFDPLX#ADFLDF "), _entry("RESA", "#ADF"),
              _entry("STAT", *live) if isinstance(live, tuple) else _entry("STAT", live)]
    return [*normal, _entry("FIN"), _entry("INFO", limits), _entry("CAPA", "#ADFJAM RANGd000i0999999"),
            _entry("RESA", values), _entry("FIN")]


def test_main_facts_in_plain_words():
    report = card_report.read(_check(
        info="#PRDh007FF-680W #VERh006AB1.23  #S/N**************",
        live="#ERRADF PE  ",
        limits="#ADFRKITi0200000#ADFrkiti0190000",
        values="#ADFDCNTx00004d2#ADFSCNTx0000000#ADFJAM x000000a#ADFDFUSx0000003#ADFRKITx0000320#ADFPRTFLOW #GLSNORM",
    ), SERIAL)
    assert report["firmware"] == "AB1.23"
    assert (report["glass"], report["cleaning"], report["paper_protection"]) == ("No dirt reported", "", "Low")
    assert report["counters"] == {"Duplex scans": 1234, "One-sided scans": 0, "Paper jams": 10,
                                  "Double feeds": 3, "Roller kit": 800}
    assert report["life_limits"] == {"Roller kit": 200000}
    # Everything the scanner lists is kept word for word, including what has no meaning here yet.
    assert report["replies"]["normal"]["CAPA"] == "#ADFDPLX#ADFLDF #---"
    assert report["replies"]["maintenance"]["CAPA"] == "#ADFJAM RANGd000i0999999#---"
    assert set(report["replies"]["normal"]) == {"INFO", "CAPA", "RESA", "STAT"}


def test_grouped_fields_and_binary_tables():
    trap = "#ADFJAM x0000009"  # Sixteen bytes that only look like a counter.
    tables = f"#GMTRED h010{trap}#CMXUM08h010{trap}"
    report = card_report.read(_check(values=tables + "#ADFDCNTx0000002DFUSd005JAM i0000007PRTFHIGH"), SERIAL)
    assert report["counters"] == {"Duplex scans": 2, "Paper jams": 7, "Double feeds": 5}
    assert report["paper_protection"] == "High"


@pytest.mark.parametrize("values", ["", "#ADF", "#ADFJAM ", "#ADFJAM x00001", "#ADFJAM x00000g1", "#ADFJAM i-000001",
                                    "#ADFJAM NONE", "#errADF BUSY", "#FB JAM x0000003", "#", "#GMTREDh zzz"])
def test_missing_or_damaged_counters_are_left_out(values):
    report = card_report.read(_check(values=values), SERIAL)
    assert report["counters"] == {} and report["paper_protection"] is None


@pytest.mark.parametrize("live,detection,glass,cleaning", [
    ("#GLSDIRT", "NORM", "Dirt reported", "dirt on its glass"),
    ("#GLSINVD", "NORM", "Not checked yet", ""),
    ("", "OFF ", "Detection off", ""),
    ("#WRNADF CLN ", "LOW ", "No dirt reported", "due for cleaning"),
    (("", "#GLSDIRT"), "NORM", "Dirt reported", "dirt on its glass"),  # A short reply fits in its header.
])
def test_scanner_can_ask_for_cleaning(live, detection, glass, cleaning):
    report = card_report.read(_check(live=live, values="#GLS" + detection), SERIAL)
    assert report["glass"] == glass and cleaning in report["cleaning"] and bool(cleaning) == bool(report["cleaning"])


def test_declined_maintenance_leaves_the_normal_replies():
    report = card_report.read(_check(info="#VERh004B044")[:5], SERIAL)
    assert report["firmware"] == "B044" and report["counters"] == {} and report["replies"]["maintenance"] == {}
    empty = card_report.read([{"ms": 1.0, "missing": "A reply did not fit"}], "")
    assert empty["firmware"] is None and empty["glass"] is None and empty["replies"]["missing"]


def test_a_status_reply_that_broke_off_does_not_call_the_glass_clean():
    broken = _entry("STAT", "#GLSDIRT")
    assert card_report.read([broken], "")["glass"] == "Dirt reported"
    del broken["data"]
    report = card_report.read([broken], "")
    assert report["glass"] is None and report["cleaning"] == "" and report["replies"]["normal"] == {}


def test_serial_number_is_removed_wherever_it_appears():
    report = card_report.read(_check(info=f"#VERh004B044#NAMh016FF-680W {SERIAL}", live=("", "#XYZ" + SERIAL)), SERIAL)
    assert SERIAL not in json.dumps(report) and "#NAMh016FF-680W **********" in report["replies"]["normal"]["INFO"]
