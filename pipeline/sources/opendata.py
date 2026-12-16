"""Open-data adapter: reads the latest snapshot in data/raw/opendata (tier 1). No requests."""
from __future__ import annotations

import glob
import gzip
import json
import os

from .base import attr, epoch_ms, money

SOURCE = "opendata"


def latest_snapshot(raw: str) -> str | None:
    days = sorted(d for d in glob.glob(os.path.join(raw, "*"))
                  if os.path.isdir(d) and ".partial" not in d
                  and os.path.exists(os.path.join(d, "snapshot.json")))
    return days[-1] if days else None


def _num(v):
    m = money(v)
    return m


def iter_features(snapshot_dir: str):
    """(layer_name, feature) for every feature of every layer in the snapshot."""
    for path in sorted(glob.glob(os.path.join(snapshot_dir, "*.features.jsonl.gz"))):
        layer = os.path.basename(path).split(".")[0]
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield layer, json.loads(line)


def parse_feature(layer: str, ft: dict) -> dict:
    a = ft.get("attributes") or {}
    g = ft.get("geometry") or {}
    rid = (a.get("RecordID") or "").strip()
    attrs = [attr(SOURCE, rid, layer, "attributes", k,
                  None if v is None else str(v)) for k, v in a.items()]
    lon = g.get("x") if g.get("x") not in (None, "NaN") else a.get("DisplayX")
    lat = g.get("y") if g.get("y") not in (None, "NaN") else a.get("DisplayY")
    status = (a.get("Status_1") or "").strip() or None
    status_date = epoch_ms(a.get("StatusDate"))
    rec = {
        "source": SOURCE, "source_record_id": rid, "layer": layer,
        "record_type_raw": (a.get("TypeCombo") or "").strip() or None,
        "record_subtype_raw": (a.get("Subtype") or "").strip() or None,
        "use_raw": (a.get("Use_") or "").strip() or None,
        "description": (a.get("Name") or "").strip() or None,
        "address_raw": (a.get("Address") or "").strip() or None,
        "parcel_id": (a.get("PARCEL") or "").strip() or None,
        "status": status,
        "status_public": (a.get("statusP") or "").strip() or None,
        "status_date": status_date,
        "opened": epoch_ms(a.get("Opend")) or epoch_ms(a.get("OrigOpened")),
        "orig_opened": epoch_ms(a.get("OrigOpened")),
        # StatusDate is the date of the current status: it is the issue date only while
        # the status is still "Issued".
        "issued_from_status": status_date if status and status.lower() == "issued" else None,
        "valuation_declared": _num(a.get("JOB_VALUE")) if a.get("JOB_VALUE") not in (None, "") else _num(a.get("JobValue")),
        "lat": float(lat) if lat not in (None, "") else None,
        "lon": float(lon) if lon not in (None, "") else None,
    }
    return {"record": rec, "attributes": attrs}
