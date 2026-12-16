"""Phase 2 scoring rules on synthetic inputs."""
import math
from datetime import date

import pytest

from pipeline import score
from pipeline.config import load_config

SC = load_config()["score"]


def test_quarter_helpers():
    assert score.qkey(date(2020, 4, 1)) == "2020Q2"
    assert score.qrange("2019Q4", "2020Q2") == ["2019Q4", "2020Q1", "2020Q2"]
    assert score.qend("2020Q1") == date(2020, 3, 31)
    assert score.qfrom(score.qindex("2026Q4") + 2) == "2027Q2"


def test_value_factor():
    assert score.value_factor(None, 10000) == 1.0
    assert score.value_factor(0, 10000) == 1.0
    assert score.value_factor(90000, 10000) == pytest.approx(2.0)
    assert score.percentile([1, 2, 3, 4, 5], 50) == 3


def rec(cat, v=None, units=None, occ="residential"):
    return {"category": cat, "value_for_metrics_2026usd": v, "units_added": units,
            "dwelling_units": None, "occupancy_class": occ}


def test_record_points_weights_value_and_units():
    assert score.record_points(rec("TRADE"), SC, 5.0) == pytest.approx(0.2)
    assert score.record_points(rec("DEMOLITION", 90000), SC, 5.0) == pytest.approx(10.0)
    assert score.record_points(rec("DEMOLITION", 90000), SC, 1.5) == pytest.approx(7.5)    # capped
    assert score.record_points(rec("NEW_CONSTRUCTION", None, 3), SC, 5.0) == pytest.approx(5 + 3)
    assert score.record_points(rec("NEW_CONSTRUCTION", None, 300), SC, 5.0) == pytest.approx(5 + 20)
    assert score.record_points(rec("NEW_CONSTRUCTION", None, 3, "commercial"), SC, 5.0) == pytest.approx(5)
    # missing value -> category median factor
    assert score.record_points(rec("ADDITION"), SC, 5.0, vf_missing={"ADDITION": 2.0}) == pytest.approx(4.0)
    assert score.record_points(rec("ADDITION", 90000), SC, 5.0, use_value=False) == pytest.approx(2.0)


def test_series_change_baseline_and_labels():
    qs = score.qrange("2020Q1", "2022Q4")                   # 12 quarters
    series = [4.0] * 8 + [8.0] * 4
    m = score.series_metrics(series, qs, SC, "all")
    trailing, base, change, z, label = m[-1]
    assert (trailing, base, change, label) == (8.0, 4.0, 2.0, "ratio")
    assert z is None                                         # flat baseline: no spread
    assert m[2][4] == "insufficient_history"
    low = score.series_metrics([0.1] * 8 + [1.0] * 4, qs, SC, "all")[-1]
    assert low[4] == "new_activity" and low[2] is None       # baseline below 3 points/year
    # baseline window by years
    m2 = score.series_metrics([1.0] * 4 + [4.0] * 4 + [8.0] * 4, qs, SC, "2021-2021")[-1]
    assert m2[1] == 4.0


def test_partial_quarters_left_out_of_baseline():
    qs = score.qrange("2020Q1", "2022Q4")
    series = [0.0] * 4 + [4.0] * 4 + [4.0] * 4                # first year not archived yet
    with_gap = score.series_metrics(series, qs, SC, "all")[-1]
    skipped = score.series_metrics(series, qs, SC, "all", skip={0, 1, 2, 3})[-1]
    assert with_gap[2] == pytest.approx(2.0) and skipped[2] == pytest.approx(1.0)


def test_covid_exclusion_only_changes_comparison():
    qs = score.qrange("2019Q1", "2021Q4")
    series = [4.0] * 4 + [1.0] * 4 + [4.0] * 4
    keep = score.series_metrics(series, qs, SC, "all")[-1][2]
    drop = score.series_metrics(series, qs, SC, "all", exclude={4, 5, 6, 7})[-1][2]
    assert keep == pytest.approx(4 / 2.5) and drop == pytest.approx(1.0)


def test_teardown_rebuild_by_parcel_then_address():
    base = {"parcel_id": None, "address_norm": None}
    recs = [
        {**base, "source_record_id": "D1", "category": "DEMOLITION", "event_date": date(2020, 1, 1), "parcel_id": "14 001"},
        {**base, "source_record_id": "N1", "category": "NEW_CONSTRUCTION", "event_date": date(2021, 6, 1), "parcel_id": "14001"},
        {**base, "source_record_id": "N2", "category": "NEW_CONSTRUCTION", "event_date": date(2024, 6, 1), "parcel_id": "14 001"},
        {**base, "source_record_id": "D2", "category": "DEMOLITION", "event_date": date(2022, 1, 1), "address_norm": "1 A ST, ATLANTA"},
        {**base, "source_record_id": "N3", "category": "NEW_CONSTRUCTION", "event_date": date(2022, 3, 1), "address_norm": "1 A ST, ATLANTA, GA"},
    ]
    got = {r["source_record_id"] for r in score.teardowns(recs, 36)}
    assert got == {"N1", "N3"}
