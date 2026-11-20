import pytest

pytest.importorskip("cv2")

from card_grading import rarity  # noqa: E402

DEFAULT_SETTINGS = {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0}


def test_high_series_sp_ranges():
    # Known Topps high-series short print boundaries
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1971", "brand": "TOPPS", "card_number": "644", "player": "JIM STEWART"}
    )
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1971", "brand": "TOPPS", "card_number": "752", "player": "DICK DRAGO"}
    )
    assert rarity.TAG_HIGH_SERIES_SP not in rarity.scarcity_tags(
        {"year": "1971", "brand": "TOPPS", "card_number": "643", "player": "RICK REICHARDT"}
    )
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1972", "brand": "TOPPS", "card_number": "787", "player": "RON REED"}
    )
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1973", "brand": "TOPPS", "card_number": "529", "player": "MILT MAY"}
    )
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1970", "brand": "TOPPS", "card_number": "700", "player": "FRANK ROBINSON"}
    )
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1969", "brand": "TOPPS", "card_number": "597", "player": "ROLLIE FINGERS"}
    )
    assert rarity.TAG_HIGH_SERIES_SP in rarity.scarcity_tags(
        {"year": "1968", "brand": "TOPPS", "card_number": "534", "player": "BOB MILLER"}
    )
    # Non-Topps or non-SP years should not match
    assert rarity.TAG_HIGH_SERIES_SP not in rarity.scarcity_tags(
        {"year": "1975", "brand": "TOPPS MINI", "card_number": "660", "player": "HANK AARON"}
    )


def test_rookies_and_no_false_positive_on_rooker():
    for row in [
        {"year": "1971", "brand": "TOPPS", "card_number": "26", "player": "BERT BLYLEVEN"},
        {"year": "1971", "brand": "TOPPS", "card_number": "709", "player": "OUTFIELDERS"},
        {"year": "1975", "brand": "TOPPS MINI", "card_number": "228", "player": "GEORGE BRETT"},
        {"year": "1975", "brand": "TOPPS", "card_number": "223", "player": "ROBIN YOUNT"},
        {"year": "1975", "brand": "TOPPS MINI", "card_number": "616", "player": "1975 ROOKIE OUTFIELDERS"},
        {"year": "1975", "brand": "TOPPS MINI", "card_number": "620", "player": "1975 ROOKIE CATCHERS OUTFIELDERS"},
        {"year": "1981", "brand": "FLEER", "card_number": "140", "player": "FERNANDO VALENZUELA"},
        {"year": "1981", "brand": "FLEER", "card_number": "346", "player": "HAROLD BAINES"},
        {"year": "1981", "brand": "FLEER", "card_number": "481", "player": "KIRK GIBSON"},
        {"year": "1984", "brand": "TOPPS", "card_number": "8", "player": "DON MATTINGLY", "note": "Rookie card"},
    ]:
        assert rarity.TAG_ROOKIE in rarity.scarcity_tags(row), row

    # Jim Palmer #570 in 1971 Topps is NOT a rookie; Jim Rooker must NOT match "ROOKIE"
    assert rarity.TAG_ROOKIE not in rarity.scarcity_tags(
        {"year": "1971", "brand": "TOPPS", "card_number": "570", "player": "JIM PALMER"}
    )
    assert rarity.TAG_ROOKIE not in rarity.scarcity_tags(
        {"year": "1971", "brand": "TOPPS", "card_number": "730", "player": "JIM ROOKER"}
    )


def test_hof_all_time_icon_and_no_name_collision():
    assert rarity.TAG_HOF in rarity.scarcity_tags({"player": "HANK AARON"})
    assert rarity.TAG_HOF in rarity.scarcity_tags({"player": "CARL YASTRZEMSKI"})
    assert rarity.TAG_HOF in rarity.scarcity_tags({"player": "FERGIE JENKINS"})
    assert rarity.TAG_HOF in rarity.scarcity_tags({"player": "BOB GIBSON"})

    # Pete Rose gets "All-Time Icon", not "Hall of Fame"
    rose_tags = rarity.scarcity_tags({"year": "1981", "brand": "FLEER", "card_number": "1", "player": "PETE ROSE"})
    assert rarity.TAG_ICON in rose_tags and rarity.TAG_HOF not in rose_tags

    # Ensure look-alike surnames/first names do NOT false-positive as HOF
    for non_hof in ("KEN BRETT", "STEVE HENDERSON", "JIMMIE PRICE", "KIRK GIBSON", "BILL ROBINSON"):
        assert rarity.TAG_HOF not in rarity.scarcity_tags({"player": non_hof}), non_hof


def test_variations_mini_checklist_team_and_low_pop_tags():
    nettles = {
        "year": "1981", "brand": "FLEER", "card_number": "87", "player": "GRAIG NETTLES",
        "price_ungraded": "2.73", "price_dearest": "11.42",
    }
    assert rarity.TAG_VARIATION in rarity.scarcity_tags(nettles)
    assert "Craig" in rarity.variation_hint(nettles) and "Graig" in rarity.variation_hint(nettles)

    # Generic variation via price_dearest
    generic_var = {
        "year": "1982", "brand": "TOPPS", "card_number": "10", "player": "SOME PLAYER",
        "price_ungraded": "1.00", "price_dearest": "24.50",
    }
    assert rarity.TAG_VARIATION in rarity.scarcity_tags(generic_var)
    assert "$24.50" in rarity.variation_hint(generic_var)

    # Checklist tag & hint
    checklist = {"year": "1975", "brand": "TOPPS MINI", "card_number": "646", "player": "CHECKLIST 529-660",
                 "card_size": "mini"}
    cl_tags = rarity.scarcity_tags(checklist)
    assert rarity.TAG_CHECKLIST in cl_tags and rarity.TAG_VINTAGE_MINI in cl_tags
    assert "pencil/pen marks" in rarity.variation_hint(checklist)

    # Team card tag
    team = {"year": "1981", "brand": "FLEER", "card_number": "638", "player": "CHICAGO CUBS"}
    assert rarity.TAG_TEAM_CARD in rarity.scarcity_tags(team)

    # Low-pop multiplier: PSA 9 >= $100 and PSA 9 / max(raw, 1.0) >= 25.0
    low_pop = {"price_ungraded": "2.38", "price_psa9": "1495.00"}
    assert rarity.TAG_LOW_POP in rarity.scarcity_tags(low_pop)
    not_low_pop_cheap = {"price_ungraded": "1.00", "price_psa9": "80.00"}
    assert rarity.TAG_LOW_POP not in rarity.scarcity_tags(not_low_pop_cheap)
    not_low_pop_ratio = {"price_ungraded": "20.00", "price_psa9": "200.00"}
    assert rarity.TAG_LOW_POP not in rarity.scarcity_tags(not_low_pop_ratio)


def test_opportunity_profile_solves_pre_1980_blind_spot_and_keeps_commons_low():
    # Pre-1980 blind spot: 1975 Topps Mini #590 Cesar Cedeno, looks 9, missing PSA 8, PSA 9 = $1,495
    cedeno = {
        "card_code": "1975-TOPPSMINI-590-CEDENO",
        "year": "1975", "brand": "TOPPS MINI", "card_number": "590", "player": "CESAR CEDENO",
        "card_size": "mini", "centering_worst": "57", "condition_grade": "9",
        "price_ungraded": "2.38", "price_psa8": "", "price_psa9": "1495.00", "price_psa10": "1794.00",
    }
    prof = rarity.opportunity_profile(cedeno, DEFAULT_SETTINGS)
    assert prof["opportunity_score"] >= 80
    assert "looks 9" in prof["opportunity_reason"]
    assert "PSA 9" in prof["opportunity_reason"]
    assert prof["upside_grade"] == "9" and prof["upside_price"] == "1495.00"

    # 1975 Topps Mini #660 Hank Aaron (looks 7, HOF, raw $17.27, PSA 9 = $3,125)
    aaron = {
        "card_code": "1975-TOPPSMINI-660-AARON",
        "year": "1975", "brand": "TOPPS MINI", "card_number": "660", "player": "HANK AARON",
        "card_size": "mini", "centering_worst": "66", "condition_grade": "7",
        "price_ungraded": "17.27", "price_psa8": "", "price_psa9": "3125.01", "price_psa10": "3750.00",
    }
    aaron_prof = rarity.opportunity_profile(aaron, DEFAULT_SETTINGS)
    assert aaron_prof["opportunity_score"] >= 80
    assert aaron_prof["upside_grade"] == "9" and aaron_prof["upside_price"] == "3125.01"

    # Confirmed grading winner (with PSA 8 price filled)
    brett = {
        "card_code": "1975-TOPPSMINI-228-BRETT",
        "year": "1975", "brand": "TOPPS MINI", "card_number": "228", "player": "GEORGE BRETT",
        "card_size": "mini", "centering_worst": "58", "condition_grade": "8",
        "price_ungraded": "75.00", "price_psa8": "1150.00", "price_psa9": "2900.00",
    }
    brett_prof = rarity.opportunity_profile(brett, DEFAULT_SETTINGS)
    assert brett_prof["opportunity_score"] >= 90
    assert brett_prof["upside_grade"] == "8" and brett_prof["upside_price"] == "1150.00"
    assert "PSA 8" in brett_prof["opportunity_reason"]

    # Unidentified card stays low (< 25)
    unidentified = {"card_id": "box01-0099", "year": "", "brand": "", "card_number": "", "player": ""}
    unid_prof = rarity.opportunity_profile(unidentified, DEFAULT_SETTINGS)
    assert unid_prof["opportunity_score"] == 0 and unid_prof["opportunity_reason"] == ""

    # Worn low-value common stays low (< 25)
    common = {
        "card_code": "1981-FLEER-275-FROST",
        "year": "1981", "brand": "FLEER", "card_number": "275", "player": "DAVE FROST",
        "centering_worst": "78", "condition_grade": "5",
        "price_ungraded": "0.50", "price_psa9": "7.50", "price_psa10": "25.00",
    }
    common_prof = rarity.opportunity_profile(common, DEFAULT_SETTINGS)
    assert common_prof["opportunity_score"] < 25
