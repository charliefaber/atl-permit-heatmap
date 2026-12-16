"""Shared schema for source adapters.

Every adapter produces the same shapes:
- attribute rows (the lossless long table `permit_attributes`)
- one `record` dict per source record (columns of the wide `permits` table that the
  source can fill; merge.py fills the rest)
- rows for the related tables (inspections, fees, workflow, relationships)
"""
from __future__ import annotations

import re
from datetime import date, datetime

PARSER_VERSION = "1.0"

# permit_attributes. `item` (not in the spec's column list) numbers repeated rows of the
# same label in one section, e.g. the 3rd fee row, so the table stays lossless.
ATTR_COLS = ["source", "source_record_id", "page", "section", "field_label", "item",
             "field_value_raw", "parser_version"]

INSPECTION_COLS = ["source", "source_record_id", "grid", "inspection_type", "inspection_id",
                   "result", "date", "inspector", "page", "seq"]
FEE_COLS = ["source", "source_record_id", "paid", "item", "amount", "date", "seq"]
WORKFLOW_COLS = ["source", "source_record_id", "task", "status", "date", "due_date",
                 "assigned_to", "by", "comment", "seq"]
REL_COLS = ["source", "source_record_id", "related_record_id", "relation", "related_type",
            "related_name", "related_date", "depth"]

# Fields only for private analysis: never exported or published (spec Phase 1).
PEOPLE_FIELDS = ["owner_name", "applicant_name", "contractor_name", "contractor_license"]


def attr(source, rid, page, section, label, value, item=0):
    return {"source": source, "source_record_id": rid, "page": page, "section": section,
            "field_label": label, "item": item, "field_value_raw": value,
            "parser_version": PARSER_VERSION}


_MONEY = re.compile(r"-?\$?\s*-?[\d,]+(?:\.\d+)?")


def money(s) -> float | None:
    """'$150,000.00' -> 150000.0; anything without a number -> None."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    m = _MONEY.search(str(s))
    if not m:
        return None
    t = m.group(0).replace("$", "").replace(",", "").replace(" ", "")
    try:
        return float(t)
    except ValueError:
        return None


def number(s) -> float | None:
    if s is None:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(s))
    return float(m.group(0).replace(",", "")) if m else None


def mdy(s) -> date | None:
    """'09/13/2021' or '9/13/2021' -> date. Returns None for anything else."""
    if not s:
        return None
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", str(s))
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


def epoch_ms(v) -> date | None:
    if v in (None, ""):
        return None
    try:
        return datetime.utcfromtimestamp(int(v) / 1000).date()
    except (ValueError, OverflowError, OSError):
        return None
