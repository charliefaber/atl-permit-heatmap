"""Parser tests on redacted real pages (tests/fixtures/accela)."""
import gzip
import os
from datetime import date

import pytest

from pipeline import classify
from pipeline.sources import accela

F = os.path.join(os.path.dirname(__file__), "fixtures", "accela")
CW = classify.load()


def parse(rid):
    return accela.parse_archived_record(F, rid, f"{rid}.html.gz")


def dims(out):
    r = out["record"]
    scope = " ".join(x for x in (r["scope_code"], r["occupancy_group"]) if x)
    return CW.classify(r["source_record_id"], r["record_type_raw"], r["description"] or "", scope)


# rid: (type, status, declared, calculated, fees, kind, category)
EXPECTED = {
    "BB-202610719": ("Residential Addition", "Issued", 150000.0, 71128.3, 1385.0, "building", "ADDITION"),
    "BB-202610570": ("Residential Demolition", "Routed for Review", 20000.0, None, 275.0, "building", "DEMOLITION"),
    "BB-202610619": ("Residential New", "Routed for Review", 550000.0, None, 2050.0, "building", "NEW_CONSTRUCTION"),
    "BB-202610679": ("Commercial Conversion", "Routed for Review", 3000.0, None, 175.0, "building", "MAJOR_RENOVATION"),
    "BB-202610609": ("Commercial Alteration", "Routed for Review", 1200000.0, None, 4225.0, "building", "MAJOR_RENOVATION"),
    "BB-202501979": ("Residential New", "Routed for Review", 340000.0, 236330.6, 2725.0, "building", "NEW_CONSTRUCTION"),
    "BB-202501874": ("Residential Express", "No CO Required", 25000.0, None, 375.0, "building", "OTHER"),
    "BB-202001485": ("Commercial Alteration", "CO Issued", 8821630.0, 4245777.2, 62076.41, "building", "MAJOR_RENOVATION"),
    "BB-202001571": ("Multi Family Alteration", "Closed", 625000.0, 0.0, 4500.0, "building", "MAJOR_RENOVATION"),
    "BB-201501256": ("Residential Addition", "Issued", 75000.0, 36960.0, 780.0, "building", "ADDITION"),
    "BB-201001027": ("Residential New", "Closed", 87360.0, 119695.68, 903.0, "building", "NEW_CONSTRUCTION"),
    "BB-201000950": ("Commercial Alteration", "CO Issued", 125000.0, 356801.22, 800.63, "building", "MAJOR_RENOVATION"),
    "BB-201000921": ("Residential Demolition", "Issued", 102000.0, 0.0, 510.0, "building", "DEMOLITION"),
    "BE-201001386": ("Residential - Electrical", "Closed - Approved", None, None, 131.0, "trade", "TRADE"),
    "BM-202500941": ("Commercial - HVAC", "Closed", None, None, 175.0, "trade", "TRADE"),
    "BB-200101578": ("Building Historical Permit", "Converted", None, None, None, "building", "ADDITION"),
    "BB-200303800": ("Building Historical Permit", "Converted", None, None, 0, "building", "NEW_CONSTRUCTION"),
    "BLR1-200301559": ("Building Historical Permit", "APPR", 181500.0, None, 0, "non_permit", "OTHER"),
    "ADDH-200801974": ("Building Historical Permit", "COMP", None, None, None, "non_permit", "OTHER"),
    "ZLA-202001032": ("Business Licenses", "License Approved", None, None, 50.0, "non_permit", "OTHER"),
    "BA-201501236": ("Arborist Dead Dying Hazardous Tree", "Closed", None, None, None, "non_permit", "OTHER"),
    "QCR-2020-01193": ("Residential QCR", "Closed", 359600.0, None, None, "non_permit", "OTHER"),
}


def test_fixture_set_is_complete():
    files = {f[:-8] for f in os.listdir(F) if f.endswith(".html.gz")}
    assert files == set(EXPECTED)
    cats = {v[6] for v in EXPECTED.values() if v[5] != "non_permit"}
    assert cats == {"NEW_CONSTRUCTION", "DEMOLITION", "MAJOR_RENOVATION", "ADDITION", "TRADE", "OTHER"}


@pytest.mark.parametrize("rid", sorted(EXPECTED))
def test_normalized_fields(rid):
    out = parse(rid)
    r = out["record"]
    typ, status, vd, vc, fees, kind, cat = EXPECTED[rid]
    assert r["record_number_on_page"] == rid
    assert r["record_type_raw"] == typ
    assert r["status"] == status
    assert r["valuation_declared"] == vd
    assert r["valuation_calculated"] == vc
    assert r["fees_total"] == fees
    d = dims(out)
    assert (d["kind"], d["category"]) == (kind, cat)
    # every page yields the lossless attribute rows, all tagged with this record
    assert out["attributes"] and {a["source_record_id"] for a in out["attributes"]} == {rid}


@pytest.mark.parametrize("rid", sorted(EXPECTED))
def test_no_people_leak_into_fixture(rid):
    with gzip.open(os.path.join(F, f"{rid}.html.gz"), "rt", encoding="utf-8") as f:
        html = f.read()
    r = parse(rid)["record"]
    for k in ("owner_name", "contractor_name"):
        assert r[k] in (None, "") or "REDACTED" in r[k]
    assert "@" not in "".join(a["field_value_raw"] or "" for a in parse(rid)["attributes"]
                             if "mail" in a["field_label"].lower()) or "example.invalid" in html


def test_full_page_with_side_files():
    out = parse("BB-202610719")
    r = out["record"]
    assert r["parcel_id"] == "15 204 04 003"
    assert r["construction_type"] == "5B"
    assert r["occupancy_group"].startswith("R-3")
    assert r["sq_ft"] == 1651
    assert r["dwelling_units"] == 1 and r["buildings"] == 1
    # 5 inspections on the page + 10 from the two supplemental pages
    assert len(out["inspections"]) == 15
    assert {i["page"] for i in out["inspections"]} == {1, 2, 3}
    first = out["inspections"][0]
    assert first["inspection_type"] == "Pre-Construction Meeting" and first["result"] == "Non-Compliance"
    assert first["date"] == date(2022, 1, 28)
    issued = [w["date"] for w in out["workflow"] if w["status"] == "Issued"]
    assert min(issued) == date(2021, 11, 23)
    intake = out["workflow"][0]
    assert intake["task"] == "Application Intake" and intake["status"] == "Accepted"
    assert intake["date"] == date(2021, 9, 13) and intake["due_date"] == date(2021, 9, 14)
    parents = [x for x in out["related"] if x["relation"] == "parent"]
    assert [p["related_record_id"] for p in parents] == ["BB-202106309"]
    assert parents[0]["related_type"] == "Residential Addition"
    # the fee grid shows 5 rows per page and only page 1 is archived; the page's own
    # "Total paid fees" line is complete, so fees_total comes from it
    assert sum(f["amount"] for f in out["fees"] if f["paid"]) == pytest.approx(1305.0)
    assert r["fees_total"] == 1385.0 and r["fee_rows_complete"] is False


def test_application_information_subsections():
    out = parse("BB-202610719")
    got = {(a["section"], a["field_label"]): a["field_value_raw"] for a in out["attributes"]}
    assert got[("Record Details/Application Information/BASE PERMT INFO", "Scope Code")] == "R1 Single Family Residence"
    assert got[("Record Details/Application Information/ARBORIST", "Will trees be destroyed?")] == "No"
    assert got[("Record Details/Additional Information", "Cost of Construction($)")] == "$150,000.00"
    assert got[("Valuation Calculator", "Total Job Value")] == "$71,128.30"


def test_legacy_kiva_quantities_keep_rows_together():
    out = parse("BLR1-200301559")
    rows = accela.kiva_quantities(out["attributes"])
    val = [r for r in rows if r["Group Code"] == "BUILDING PERMIT VALUATION"][0]
    assert (val["Number"], val["Unit of Measurement"], val["Value"], val["Rate"]) == ("2750", "SQFT", "181500", "66")
    units = [r for r in rows if r["Group Code"] == "DWELLING UNITS GAINED"][0]
    assert "Number" not in units          # the empty field did not steal the next row's value
    assert parse("BB-200303800")["record"]["units_added"] == 1


def test_legacy_relationship_to_application():
    out = parse("BB-200303800")
    parents = [x["related_record_id"] for x in out["related"] if x["relation"] == "parent"]
    assert parents == ["BLR1-200203572"]


def test_workflow_comment_split_from_name():
    out = parse("BA-201501236")
    w = out["workflow"]
    assert all("Due on" not in (x["by"] or "") and "Comment" not in (x["by"] or "") for x in w)


def test_placeholder_calculated_value_parsed_as_zero():
    assert parse("BB-202001571")["record"]["valuation_calculated"] == 0.0
    assert parse("BB-202001571")["record"]["dwelling_units"] == 48


def test_inspection_page_delta():
    with gzip.open(os.path.join(F, "inspections", "BB-202610719.gvListCompleted.p2.html.gz"), "rt",
                   encoding="utf-8") as f:
        rows = accela.parse_inspection_page(f.read(), "BB-202610719", 2)
    assert len(rows) == 5 and all(r["page"] == 2 and r["date"] for r in rows)
