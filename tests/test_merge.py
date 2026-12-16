"""Merge rules on small synthetic parsed tables (no archive needed)."""
import os
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from pipeline import classify, geocode, merge
from pipeline.config import load_config

CW = classify.load()


def test_block_label_and_address_parts():
    a = geocode.split_address("742 BROOKLINE ST SW, ATLANTA GA 30310")
    assert (a["house_number"], a["street"], a["zip"]) == ("742", "BROOKLINE ST SW", "30310")
    assert geocode.block_label(a["house_number"], a["street"]) == "700 block Brookline St SW"
    assert geocode.block_label("57", "FORSYTH ST NW") == "0 block Forsyth St NW"
    assert geocode.block_label(None, "PEACHTREE ST") == "Peachtree St"
    assert geocode.split_address(None)["address_norm"] is None


def test_cpi_conversion():
    cpi = {2010: 200.0, 2026: 300.0}
    assert merge.to_dollars(100.0, 2010, cpi, 2026) == 150.0
    assert merge.to_dollars(None, 2010, cpi, 2026) is None
    assert merge.to_dollars(100.0, 1990, cpi, 2026) is None
    real = merge.load_cpi()
    assert real[2026] > real[2010] > real[1999]


def test_workflow_dates():
    wf = [
        {"task": "Application Intake", "status": "Accepted", "date": date(2021, 9, 13)},
        {"task": "Issue Permit", "status": "Issued", "date": date(2021, 11, 23)},
        {"task": "Certificate of Occupancy", "status": "Issued", "date": date(2022, 6, 1)},
        {"task": "Closed", "status": "Expired", "date": date(2023, 1, 1)},
        {"task": "Inspection", "status": None, "date": None},
    ]
    d = merge.workflow_dates(wf)
    assert d == {"applied": date(2021, 9, 13), "accepted": date(2021, 9, 13),
                 "issued": date(2021, 11, 23), "finaled": date(2022, 6, 1),
                 "expired": date(2023, 1, 1)}
    assert merge.workflow_dates([])["issued"] is None


def test_pick_opendata_prefers_live_then_latest():
    a = {"layer": "building_permits_2009_2014", "status_date": date(2014, 1, 1)}
    b = {"layer": "building_permits_2009_2014", "status_date": date(2014, 6, 1)}
    c = {"layer": "building_permits_live", "status_date": date(2013, 1, 1)}
    assert merge.pick_opendata([a, b]) is b
    assert merge.pick_opendata([a, b, c]) is c


# ---------------------------------------------------------------- build() on synthetic tables

def _search(rid, typ, status, d, desc="", addr="100 MAIN ST NW, ATLANTA GA 30303"):
    return {"source_record_id": rid, "search_date": d, "record_type_raw": typ, "address_raw": addr,
            "description": desc, "permit_name": None, "status": status, "short_notes": None,
            "search_file": "x"}


def _detail(rid, typ, status, vd=None, vc=None):
    base = {k: None for k in ("record_number_on_page", "address_raw", "addresses_raw", "description",
                              "parcel_id", "occupancy_group", "construction_type", "dwelling_units",
                              "units_added", "units_removed", "buildings", "sq_ft", "stories",
                              "scope_code", "fees_total", "fee_rows_complete", "owner_name",
                              "applicant_name", "contractor_name", "contractor_license",
                              "supplemental_files", "scraped_at", "detail_path", "parse_error")}
    base.update(source="accela", source_record_id=rid, record_type_raw=typ, status=status,
                valuation_declared=vd, valuation_calculated=vc, capture_status="done")
    return base


@pytest.fixture
def built(tmp_path, monkeypatch):
    d = date(2024, 5, 1)
    search = [
        _search("BB-1", "Residential New", "Issued", d, "new house"),
        _search("BB-2", "Residential New", "VOID", d),
        _search("BB-3", "Residential Alteration", "Issued", d, "revision to BB-1"),
        _search("BB-4", "Residential New", "Potential Duplicate", d),
        _search("ZLA-1", "Business Licenses", "License Approved", d),
        _search("BB-5", "Residential Miscellaneous", "Issued", d, "misc work"),
        _search("BB-6", "Residential Miscellaneous", "Issued", d, "misc"),
        _search("BB-7", "Commercial New", "Issued", d, "master"),
        _search("BB-8", "Commercial New", "Issued", d, "phase 1"),
        _search("BB-9", "Commercial New", "Issued", d, "phase 2"),
    ] + [_search(f"BB-M{i}", "Residential Miscellaneous", "Issued", d, "misc") for i in range(6)]
    detail = [
        _detail("BB-1", "Residential New", "Issued", vd=300000, vc=50),     # calc placeholder
        _detail("BB-3", "Residential Alteration", "Issued", vd=350000),
        _detail("BB-5", "Residential Miscellaneous", "Issued", vd=400000),  # upgraded by value
        _detail("BB-6", "Residential Miscellaneous", "Issued", vd=1),       # placeholder
        _detail("BB-7", "Commercial New", "Issued", vd=1000000),
        _detail("BB-8", "Commercial New", "Issued", vd=500000),
        _detail("BB-9", "Commercial New", "Issued", vd=480000),
    ] + [_detail(f"BB-M{i}", "Residential Miscellaneous", "Issued", vd=10000) for i in range(5)] + [
        _detail("BB-M5", "Residential Miscellaneous", "Issued", vd=600000)]  # > 50x median 10,000
    rel = [
        {"source": "accela", "source_record_id": "BB-3", "related_record_id": "BB-1", "relation": "parent",
         "related_type": "Residential New", "related_name": None, "related_date": d, "depth": 1},
        {"source": "accela", "source_record_id": "BB-7", "related_record_id": "BB-8", "relation": "child",
         "related_type": "Commercial New", "related_name": None, "related_date": d, "depth": 2},
        {"source": "accela", "source_record_id": "BB-7", "related_record_id": "BB-9", "relation": "child",
         "related_type": "Commercial New", "related_name": None, "related_date": d, "depth": 2},
    ]
    wf = [{"source": "accela", "source_record_id": "BB-1", "task": "Issue Permit", "status": "Issued",
           "date": date(2024, 4, 2), "due_date": None, "assigned_to": None, "by": None,
           "comment": None, "seq": 0}]
    for name, rows in (("accela_search", search), ("accela_detail", detail), ("relationships", rel),
                       ("workflow", wf)):
        pq.write_table(pa.Table.from_pylist(rows), tmp_path / f"{name}.parquet")
    monkeypatch.setattr(merge, "PARSED", str(tmp_path))
    rows, report, decisions, conflicts, review, medians = merge.build(load_config(), CW)
    return rows, decisions, review


def test_inclusion_rules(built):
    rows, _, _ = built
    assert rows["BB-1"]["counted"]
    assert rows["BB-2"]["excluded_reason"] == "not_issued"
    assert rows["BB-4"]["excluded_reason"] == "duplicate"
    assert rows["ZLA-1"]["excluded_reason"] == "not_a_construction_permit"


def test_event_date_is_issue_date_when_known(built):
    rows, _, _ = built
    assert rows["BB-1"]["event_date"] == date(2024, 4, 2)
    assert rows["BB-1"]["event_date_source"] == "issued_workflow"
    assert rows["BB-5"]["event_date_source"] == "search_date"
    assert "event_date_not_issue_date" in rows["BB-5"]["flags"]


def test_valuation_rules(built):
    rows, _, _ = built
    r = rows["BB-1"]
    assert r["valuation_calculated"] is None and "calculated_value_placeholder" in r["flags"]
    assert r["valuation"] == 300000 and r["valuation_source"] == "declared"
    assert r["valuation_2026usd"] > r["valuation"]          # 2024 -> 2026 dollars
    assert rows["BB-6"]["valuation"] is None and "declared_value_placeholder" in rows["BB-6"]["flags"]


def test_revision_adds_only_increase(built):
    rows, _, _ = built
    r3, r1 = rows["BB-3"], rows["BB-1"]
    assert r3["is_revision"]
    assert r3["value_for_metrics_2026usd"] == pytest.approx(r3["valuation_2026usd"] - r1["valuation_2026usd"], abs=0.02)


def test_master_children(built):
    rows, decisions, _ = built
    assert rows["BB-7"]["is_master"]
    assert rows["BB-7"]["value_for_metrics_2026usd"] == 0.0
    assert "master_children_counted" in rows["BB-7"]["flags"]
    assert rows["BB-8"]["value_for_metrics_2026usd"] == rows["BB-8"]["valuation_2026usd"]
    assert any("BB-7" in x for x in decisions)


def test_suspect_value_and_category_upgrade(built):
    rows, _, review = built
    assert rows["BB-M5"]["suspect_value"] and rows["BB-M5"]["value_for_metrics_2026usd"] is None
    assert any(r["source_record_id"] == "BB-M5" for r, _, _ in review)
    assert rows["BB-M5"]["category"] == "OTHER"                 # suspect values never upgrade
    assert rows["BB-5"]["category"] == "MAJOR_RENOVATION"
    assert rows["BB-5"]["category_base"] == "OTHER"
    assert "category_upgraded_by_value" in rows["BB-5"]["flags"]
