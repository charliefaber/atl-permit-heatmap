from datetime import date

import pytest

from pipeline.archive_accela import Retryable, classify, expanded_in_html, paged_inspection_grids, priority_band, parse_export, shows_record, week_grid
from pipeline.config import load_config

RULES = load_config()["accela"]["tiers"]
HEADER = "Date,Record Number,Record Type,Address,Description,Permit Name,Status,Short Notes,\r\n"


def test_week_grid_is_sunday_anchored_newest_first_and_contiguous():
    grid = week_grid(date(1999, 12, 1), date(2026, 12, 15))
    assert grid[0] == (date(2026, 12, 13), date(2026, 12, 19))
    assert grid[-1][0] <= date(1999, 12, 1) <= grid[-1][1]
    assert all(s.weekday() == 6 for s, _ in grid)
    assert all((newer[0] - older[1]).days == 1 for newer, older in zip(grid, grid[1:]))


@pytest.mark.parametrize("rid,rtype,desc,tier", [
    ("BB-202001610", "Residential Demolition", "", 3),
    ("BB-202001591", "Multi Family New", "", 3),
    ("BB-202001605", "Commercial Alteration", "", 3),
    ("BB-201000001", "Single Family/Duplex Addition", "", 3),
    ("BE-202002334", "Residential - Electrical", "", 6),
    ("BM-201000521", "HVAC Single Family/Duplex", "", 6),
    ("BE-202608344", "Commercial Electrical Vehicle", "", 6),
    ("BB-202601042", "Residential Miscellaneous", "", 4),
    ("ORR-2020-1", "Open Record Request", "", 4),
    ("BB-200803266", "Building Historical Permit", "Erect a single family dwelling.", 3),
    ("BB-200303857", "Building/Historical/NA/NA", "Addition to single family dwelling", 3),
    ("BB-200300001", "Building/Historical/NA/NA", "Reroof", 4),
    ("BBRI-200300101", "Building/Historical/NA/NA", "Reinspection Penalty", 4),
    ("BEEP-200906313", "Building Historical Permit", "NEW ELECTRICAL INSTALLATION", 6),
    ("BHRP-200901849", "Building Historical Permit", "RESIDENTIAL HVAC INSTALLATION", 6),
])
def test_classify(rid, rtype, desc, tier):
    assert classify(rid, rtype, desc, RULES) == tier


def test_parse_export_accepts_rows_in_window():
    raw = (HEADER + '12/07/2026,BE-1,Residential - Electrical,"1 A ST, ATLANTA GA",x,y,Issued,,\r\n').encode("utf-8-sig")
    rows = parse_export(raw, date(2026, 12, 1), date(2026, 12, 7))
    assert rows[0]["Record Number"] == "BE-1"


def test_parse_export_rejects_rows_outside_window():
    raw = (HEADER + "10/04/2009,BEEP-1,Building Historical Permit,a,b,c,d,,\r\n").encode()
    with pytest.raises(Retryable, match="outside"):
        parse_export(raw, date(2010, 3, 1), date(2010, 3, 7))


def test_parse_export_rejects_non_csv():
    with pytest.raises(Retryable):
        parse_export(b"<html>error</html>", date(2010, 3, 1), date(2010, 3, 7))


def test_parse_export_accepts_quoted_header():
    raw = b'"Date","Record Number","Record Type","Address","Description","Permit Name","Status","Short Notes"\r\n"12/14/2026","BB-1","Residential New","a","b","c","d",""\r\n'
    assert parse_export(raw, date(2026, 12, 13), date(2026, 12, 19))[0]["Record Type"] == "Residential New"


HEADER_HTML = ('<h1><span id="ctl00_PlaceHolderMain_per_permitDetail_label_permit">Record</span>&nbsp;'
               '<span id="ctl00_PlaceHolderMain_lblPermitNumber" dir="ltr">BB-202610719</span>:&nbsp;</h1>')


def test_shows_record_matches_header_label():
    assert shows_record(HEADER_HTML, "BB-202610719")
    assert not shows_record(HEADER_HTML, "BB-20261071")
    assert not shows_record('<a href="?RecordAltID=BB-202610719">x</a>', "BB-202610719")


def test_paged_inspection_grids():
    html = ("<a href=\"javascript:__doPostBack('ctl00$PlaceHolderMain$InspectionList$gvListCompleted$ctl08$ctl03','')\">2</a>"
            "<a href=\"javascript:__doPostBack('ctl00$PlaceHolderMain$InspectionList$gvListCompleted$ctl08$ctl04','')\">3</a>")
    assert paged_inspection_grids(html) == ["gvListCompleted"]
    assert paged_inspection_grids("<a href='javascript:__doPostBack(\"ctl00$PlaceHolderMain$InspectionList$btnRefreshGridView\",\"\")'>") == []


def test_priority_band_orders_gap_years_and_high_dollar_types_first():
    bands = [{"start": "2026-11-20"},
             {"start": "2015-01-01", "end": "2022-09-19", "type": r"(?i)\bnew\b|commercial|multi"},
             {"start": "2015-01-01", "end": "2022-09-19"}]
    assert priority_band("2026-12-08", "Residential New", bands) == 0
    assert priority_band("2020-03-02", "Multi Family New", bands) == 1
    assert priority_band("2020-03-02", "Commercial Alteration", bands) == 1
    assert priority_band("2020-03-02", "Residential Demolition", bands) == 2
    assert priority_band("2024-05-01", "Residential New", bands) == 3


def test_expanded_in_html_flags_sections_still_hidden():
    opened = '<a id="lnkMoreDetail"></a><tr id="TRMoreDetail" style="display: table-row;">'
    closed = '<a id="lnkASI"></a><tr id="trASIList" style="display: none;">'
    assert expanded_in_html(opened) == []
    assert expanded_in_html(opened + closed) == ["Application Information"]
    assert expanded_in_html("<p>no collapsible sections</p>") == []


def test_skip_reason():
    from pipeline import classify
    from pipeline.archive_accela import skip_reason
    a = {"skip_records": r"^\d{2}TMP-", "tier4_skip_non_permit": True}
    cw = classify.load()
    assert skip_reason("26TMP-079141", "Residential New", 3, a, cw) == "temporary record number"
    assert skip_reason("ZLA-202001032", "Business Licenses", 4, a, cw) == "not a construction permit"
    assert skip_reason("BLR1-200100615", "Building Historical Permit", 4, a, cw) == "not a construction permit"
    assert skip_reason("BB-202501874", "Residential Express", 4, a, cw) is None
    assert skip_reason("XX-1", "Type Not In Crosswalk", 4, a, cw) is None
    assert skip_reason("ZLA-202001032", "Business Licenses", 3, a, cw) is None
