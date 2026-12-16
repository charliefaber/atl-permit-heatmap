"""Every crosswalk.yaml rule is exercised here (SPEC Phase 1: each rule is tested)."""
import re

import pytest

from pipeline import classify

CW = classify.load()


def c(num, typ, desc="", scope=""):
    return CW.classify(num, typ, desc, scope)


def test_every_type_has_five_dimensions_and_valid_values():
    kinds = {"building", "trade", "site", "sign", "non_permit", "legacy"}
    cats = {"NEW_CONSTRUCTION", "DEMOLITION", "MAJOR_RENOVATION", "ADDITION", "TRADE", "OTHER", "DESC"}
    for t, v in CW.raw["types"].items():
        assert len(v) == 5, t
        assert v[0] in kinds and v[1] in cats, t


@pytest.mark.parametrize("typ", sorted(CW.raw["types"]))
def test_every_type_classifies(typ):
    num = "BB-200100001" if CW.raw["types"][typ][0] == "legacy" else "XX-202100001"
    d = c(num, typ, "new single family dwelling")
    assert d["category"] in {"NEW_CONSTRUCTION", "DEMOLITION", "MAJOR_RENOVATION", "ADDITION", "TRADE", "OTHER"}
    assert d["kind"] != "legacy" and "DESC" not in d.values()


def test_unmapped_type_raises():
    with pytest.raises(KeyError):
        c("BB-202100001", "Brand New Type")
    assert not CW.known_type("Brand New Type") and CW.known_type("residential new")


def test_temporary_numbers_are_never_permits():
    assert c("26TMP-079141", "Temporary Power")["kind"] == "non_permit"
    assert c("BT-202602621", "Temporary Power")["kind"] == "trade"


@pytest.mark.parametrize("num,kind", [
    ("BB-200100001", "building"), ("B-R4-200301003", "building"), ("BS-200100001", "sign"),
    ("BERP-200100001", "trade"), ("BHCP-200100001", "trade"), ("BPAS-200100001", "trade"),
    ("BM-200100001", "trade"), ("BVEL-200100001", "trade"), ("BLR1-200100615", "non_permit"),
    ("BLC3-200100001", "non_permit"), ("BCO-200501320", "non_permit"), ("BTCO-200100001", "non_permit"),
    ("BBRI-200100001", "non_permit"), ("BZIA-200300477", "non_permit"), ("BA-200100001", "non_permit"),
    ("ADDH-200801974", "non_permit"), ("ORR-200100001", "non_permit"), ("AAPL-200100001", "non_permit"),
])
def test_legacy_prefixes(num, kind):
    d = c(num, "Building/Historical/NA/NA", "Alterations to office building")
    assert d["kind"] == kind and d["classified_by"] == "legacy_prefix"
    if kind == "trade":
        assert d["category"] == "TRADE"


def test_unknown_legacy_prefix_fails():
    with pytest.raises(KeyError):
        c("QQQ-200100001", "Building Historical Permit")


@pytest.mark.parametrize("desc,cat", [
    ("ERECT FENCE Erect a 5' high wooden fence", "OTHER"),
    ("Repairs to single family dwelling", "OTHER"),
    ("Re-roof existing house", "OTHER"),
    ("Change of Contractor", "OTHER"),
    ("Demolish single family dwelling", "DEMOLITION"),
    ("WRECKING PERMIT", "DEMOLITION"),
    ("Addition to restaurant", "ADDITION"),
    ("New single family dwelling w/detached garage", "NEW_CONSTRUCTION"),
    ("Erect a single family dwelling", "NEW_CONSTRUCTION"),
    ("Alter office building", "MAJOR_RENOVATION"),
    ("Convert existing building to daycare", "MAJOR_RENOVATION"),
    ("Interior finish of retail space", "MAJOR_RENOVATION"),
    ("Replace windows", "OTHER"),
    ("", "OTHER"),
])
def test_description_rules(desc, cat):
    assert c("BB-200100001", "Building Historical Permit", desc)["category"] == cat


def test_airport_types_use_description():
    assert c("BB-202609575", "Airport General", "new hangar building")["category"] == "NEW_CONSTRUCTION"
    assert c("BB-202609931", "Airport General", "interior renovation of the pilots lounge")["category"] == "MAJOR_RENOVATION"
    assert c("BB-202609931", "Airport General", "x")["use_type"] == "airport"


@pytest.mark.parametrize("desc,occ", [
    ("Mixed-use building with retail and apartments", "mixed-use"),
    ("New single family dwelling", "residential"),
    ("Alterations to school", "institutional"),
    ("Alter warehouse", "industrial"),
    ("Alter office building", "commercial"),
    ("Erect a thing", "unknown"),
])
def test_occupancy_rules(desc, occ):
    assert c("BB-200100001", "Building Historical Permit", desc)["occupancy_class"] == occ


@pytest.mark.parametrize("desc,scope,use", [
    ("new ADU over garage", "", "ADU"),
    ("Townhome development of 12 units", "", "townhome"),
    ("New 200 unit apartment building", "", "multifamily 5+"),
    ("convert house to duplex", "", "duplex/2-4 unit"),
    ("", "R1 Single Family Residence", "single-family"),
    ("Hotel renovation", "", "hotel"),
    ("", "A-2 Assembly, Nightclub", "restaurant"),
    ("", "M Mercantile", "retail"),
    ("", "B Business", "office"),
    ("", "S-1 Storage, Moderate Hazard", "warehouse"),
    ("factory floor", "", "industrial"),
    ("new classroom wing", "", "education"),
    ("clinic buildout", "", "healthcare"),
    ("church sanctuary", "", "religious"),
    ("new parking deck", "", "parking"),
    ("work on the house", "", "single-family"),
])
def test_use_type_rules(desc, scope, use):
    assert c("BB-202100001", "Commercial Alteration", desc, scope)["use_type"] == use


def test_use_type_defaults_by_occupancy():
    assert c("BB-202100001", "Commercial Alteration", "misc")["use_type"] == "commercial-unspecified"
    assert c("BW-202100001", "Water Heater", "")["use_type"] == "unknown"
    # Accela's "Residential" types are 1-2 family dwellings
    assert c("BE-202100001", "Residential - Electrical", "")["use_type"] == "single-family"


@pytest.mark.parametrize("tag,desc", [
    ("roof", "re-roof"), ("kitchen", "kitchen remodel"), ("bath", "new bathroom"),
    ("foundation", "foundation repair"), ("pool", "inground pool"), ("solar", "roof solar pv"),
    ("fence", "fencing"), ("deck", "rear deck"), ("porch", "screened porch"), ("garage", "detached garage"),
    ("basement", "finish basement"), ("windows_doors", "replace windows"), ("siding", "new siding"),
    ("retaining_wall", "retaining wall"), ("hvac_replacement", "replace hvac unit"),
    ("water_heater", "water heater"), ("generator", "standby generator"), ("ev_charger", "EV charger"),
    ("fire_repair", "fire damage repair"), ("interior_renovation", "interior renovation of unit"),
    ("addition", "rear addition"), ("adu", "ADU"), ("elevator", "new elevator"), ("sign", "wall sign"),
    ("demolition", "demolish"), ("structural", "structural repair"),
])
def test_scope_tags(tag, desc):
    assert tag in CW.scope_tags(desc.lower())


def test_every_scope_tag_is_tested():
    tested = {"roof", "kitchen", "bath", "foundation", "pool", "solar", "fence", "deck", "porch",
              "garage", "basement", "windows_doors", "siding", "retaining_wall", "hvac_replacement",
              "water_heater", "generator", "ev_charger", "fire_repair", "interior_renovation",
              "addition", "adu", "elevator", "sign", "demolition", "structural"}
    assert set(CW.raw["scope_tags"]) == tested


@pytest.mark.parametrize("status,verdict", [
    ("Issued", "issued"), ("CO Issued", "issued"), ("Closed", "issued"), ("Expired", "issued"),
    ("ISSUE", "issued"), ("Issued Date", "issued"), ("COMP", "issued"), ("Passed", "issued"),
    ("Converted", "ambiguous"), ("APPR", "ambiguous"), ("Approved-Building Only", "ambiguous"),
    ("VOID", "not_issued"), ("Voided", "not_issued"), ("Withdrawn", "not_issued"),
    ("Cancelled", "not_issued"), ("Routed for Review", "not_issued"), ("Ready to Issue", "not_issued"),
    ("", "not_issued"), ("Potential Duplicate", "duplicate"), ("Something New", "unmapped"),
    ("issued", "issued"),
])
def test_status(status, verdict):
    assert CW.status_verdict(status) == verdict


def test_blank_status_counts_only_for_legacy_conversions():
    from datetime import date
    assert CW.status_verdict("", date(2009, 7, 1)) == "ambiguous"
    assert CW.status_verdict(None, date(2010, 12, 31)) == "ambiguous"
    assert CW.status_verdict("", date(2021, 3, 1)) == "not_issued"
    assert CW.status_verdict("", None) == "not_issued"
    assert CW.status_verdict("VOID", date(2009, 7, 1)) == "not_issued"


def test_status_lists_do_not_overlap():
    st = CW.raw["status"]
    seen = {}
    for verdict in ("issued", "ambiguous", "not_issued"):
        for s in st[verdict]:
            assert str(s).lower() not in seen, (s, seen.get(str(s).lower()), verdict)
            seen[str(s).lower()] = verdict


@pytest.mark.parametrize("text,public", [
    ("CITY OF ATLANTA", True), ("ATLANTA PUBLIC SCHOOLS", True), ("FULTON COUNTY BOARD", True),
    ("Metropolitan Atlanta Rapid Transit Authority", True), ("HOUSING AUTHORITY OF THE CITY", True),
    ("GEORGIA STATE UNIVERSITY", True), ("United States Postal Service", True),
    ("SMITH JOHN", False), ("PEACHTREE PARTNERS LLC", False),
])
def test_public_owner(text, public):
    assert CW.is_public(text) is public


def test_major_renovation_threshold_is_configured():
    assert CW.major_reno_value == 250000
