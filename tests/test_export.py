from datetime import date

import pyarrow.parquet as pq
import pytest

from pipeline import export
from pipeline.export import PUBLIC_SCHEMA, load_views, match, metric_series, project_entry


def test_filter_grammar():
    r = {"occupancy_class": "residential", "work_class": "addition", "scope_tags": ["deck", "porch"],
         "value": 50_000, "units": None}
    assert match(r, {"occupancy_class": "residential", "work_class": {"not": ["new", "demolition"]}})
    assert not match(r, {"work_class": {"not": ["addition"]}})
    assert match(r, {"occupancy_class": ["commercial", "residential"]})
    assert match(r, {"scope_tags": "deck"}) and match(r, {"scope_tags": ["pool", "porch"]})
    assert not match(r, {"scope_tags": {"not": ["deck"]}})
    assert match(r, {"value": {"min": 10_000, "max": 60_000}})
    assert not match(r, {"value": {"min": 60_000}}) and not match(r, {"units": {"min": 1}})
    assert match(r, None) and match(r, {})


def test_views_yaml_is_valid(tmp_path):
    views = load_views()
    assert "residential_reno_declared" in views
    bad = tmp_path / "v.yaml"
    bad.write_text("x:\n  label: x\n  metric: nope\n")
    with pytest.raises(ValueError):
        load_views(str(bad))


def _rec(q, cat="NEW_CONSTRUCTION", v=100_000.0, rid="A", units=2):
    return {"quarter": q, "category": cat, "occupancy_class": "residential",
            "value_for_metrics_2026usd": v, "units_added": units, "dwelling_units": None,
            "source_record_id": rid}


def test_metric_series():
    qs = ["2024Q1", "2024Q2"]
    recs = [_rec("2024Q1", rid="A"), _rec("2024Q1", v=None, rid="B"), _rec("2024Q2", v=300_000.0, rid="C")]
    sc = {"weights": {"NEW_CONSTRUCTION": 5}, "value_factor_scale": 10000, "unit_bonus_per_unit": 1,
          "unit_bonus_cap": 20}
    col = "value_for_metrics_2026usd"
    assert metric_series(recs, "count", col, qs, sc, 3, {}, set()) == [2, 1]
    assert metric_series(recs, "value_sum", col, qs, sc, 3, {}, set()) == [100_000.0, 300_000.0]
    assert metric_series(recs, "value_median", col, qs, sc, 3, {}, set()) == [100_000.0, 300_000.0]
    assert metric_series(recs, "units_added", col, qs, sc, 3, {}, set()) == [4, 2]
    assert metric_series(recs, "teardown", col, qs, sc, 3, {}, {"C"}) == [0, 1]


def test_project_entry_hides_residential_address():
    r = {"event_date": date(2024, 5, 1), "category": "ADDITION", "value_for_metrics_2026usd": 80_000.4,
         "description": "Smith residence addition at 742 Brookline St", "occupancy_class": "residential",
         "is_public_owner": False, "address_norm": "742 BROOKLINE ST SW, ATLANTA",
         "block_label": "700 block Brookline St SW", "owner_name": "Jane Smith"}
    e = project_entry(r, lambda rec: [rec["owner_name"]])
    assert e[0] == "2024-05-01" and e[2] == 80_000
    assert "Smith" not in e[3] and "742" not in e[3] and e[4] == "700 block Brookline St SW"


def test_public_parquet_has_no_private_columns():
    names = set(PUBLIC_SCHEMA.names)
    for col in ("owner_name", "applicant_name", "contractor_name", "contractor_license", "address_norm",
                "address_raw", "parcel_id", "lat", "lon", "source_record_id", "house_number"):
        assert col not in names


def test_public_parquet_row_groups(tmp_path):
    sc = {"weights": {"NEW_CONSTRUCTION": 5}, "value_factor_scale": 10000, "unit_bonus_per_unit": 1,
          "unit_bonus_cap": 20}
    base = {"event_date_source": "search_date", "kind": "building", "work_class": "new",
            "use_type": "single-family", "construction_type": None, "scope_tags": None,
            "valuation_declared_2026usd": None, "valuation_calculated_2026usd": None,
            "fees_total_2026usd": None, "sq_ft": None, "is_public_owner": False, "is_revision": False,
            "suspect_value": False, "h3_r9": "x9", "h3_r8": "x8", "h3_r7": "x7",
            "block_label": "100 block A St", "neighborhood": "N", "npu": "A", "council_district": "1",
            "zip": "30303", "description": "New house", "owner_name": None, "applicant_name": None,
            "contractor_name": None}
    recs = [dict(base, **_rec("2024Q2", rid="B"), event_date=date(2024, 5, 1)),
            dict(base, **_rec("2024Q1", rid="A"), event_date=date(2024, 1, 2)),
            dict(base, **_rec("2024Q1", rid="C"), event_date=date(2024, 2, 2))]
    p = str(tmp_path / "p.parquet")
    export.write_public_parquet(p, recs, ["2024Q1", "2024Q2"], sc, 3.0, {}, {"B"},
                                lambda r: [])
    f = pq.ParquetFile(p)
    assert f.num_row_groups == 2
    t = f.read().to_pylist()
    assert [r["quarter"] for r in t] == ["2024Q1", "2024Q1", "2024Q2"]
    assert [r["teardown_rebuild"] for r in t] == [False, False, True]


def test_pooled_bins_and_detail_parent():
    from pipeline.export import N_BINS, detail_parent, pooled_bins
    b = pooled_bins(list(range(1, 701)) + [0, None, -5])
    assert len(b) == N_BINS - 1 and b == sorted(b) and 90 < b[0] < 110
    assert pooled_bins([0, None]) == []
    import h3
    c9 = h3.latlng_to_cell(33.75, -84.39, 9)
    c8 = h3.cell_to_parent(c9, 8)
    assert detail_parent(c9) == h3.cell_to_parent(c9, 7)
    assert detail_parent(c8) == h3.cell_to_parent(c9, 6)
