"""Tier 1: full snapshot of the City of Atlanta building permit open data (ArcGIS).

Writes data/raw/opendata/YYYY-MM-DD/ with, per layer: layer metadata (schema),
all features as gzipped JSON lines, plus snapshot.json and MANIFEST.sha256.
"""
import argparse
import json
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone

from pipeline.config import ROOT, load_config, user_agent_suffix
from pipeline.rawstore import write_once


def fetch_json(url: str, ua: str, **params) -> dict:
    params.setdefault("f", "json")
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": ua})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
            if "error" in data:
                raise RuntimeError(f"ArcGIS error: {data['error']}")
            return data
        except Exception:
            if attempt == 4:
                raise
            time.sleep(5 * 2**attempt)


def snapshot(day: str | None = None) -> None:
    cfg = load_config()
    od = cfg["opendata"]
    ua = user_agent_suffix(cfg)
    day = day or date.today().isoformat()
    final = ROOT / cfg["paths"]["raw_opendata"] / day
    if final.exists():
        raise SystemExit(f"{final} already exists; not overwriting.")
    # Build in a fresh partial folder and rename at the end, so a dated folder is always complete.
    out = final.with_name(f"{day}.partial-{int(time.time())}")
    manifest = out / "MANIFEST.sha256"
    summary = {"started_utc": datetime.now(timezone.utc).isoformat(), "user_agent": "atl-permit-heatmap", "layers": []}

    for layer in od["layers"]:
        name, url = layer["name"], layer["url"]
        meta = fetch_json(url, ua)
        write_once(out / f"{name}.layer.json.gz", json.dumps(meta, indent=1).encode(), manifest)
        oid = meta.get("objectIdField") or next(f["name"] for f in meta["fields"] if f["type"] == "esriFieldTypeOID")
        expected = fetch_json(url + "/query", ua, where="1=1", returnCountOnly="true")["count"]
        lines, offset = [], 0
        while offset < expected:
            time.sleep(od["delay_s"])
            page = fetch_json(url + "/query", ua, where="1=1", outFields="*", orderByFields=oid,
                              resultOffset=offset, resultRecordCount=od["page_size"],
                              returnGeometry="true", outSR=4326)
            feats = page.get("features", [])
            if not feats:
                break
            lines += [json.dumps(f, separators=(",", ":")) for f in feats]
            offset += len(feats)
            print(f"  {name}: {offset}/{expected}")
        ids = {json.loads(l)["attributes"][oid] for l in lines}
        if len(lines) != expected or len(ids) != expected:
            raise SystemExit(f"{name}: got {len(lines)} rows ({len(ids)} unique) but layer reports {expected}; not marking complete.")
        write_once(out / f"{name}.features.jsonl.gz", ("\n".join(lines) + "\n").encode(), manifest)
        summary["layers"].append({
            "name": name, "url": url, "rows": expected,
            "last_edit_utc": (datetime.fromtimestamp(meta["editingInfo"]["lastEditDate"] / 1000, timezone.utc).isoformat()
                              if meta.get("editingInfo", {}).get("lastEditDate") else None),
            "fields": [{"name": f["name"], "type": f["type"]} for f in meta["fields"]],
        })
        print(f"{name}: {expected} rows saved")

    summary["finished_utc"] = datetime.now(timezone.utc).isoformat()
    write_once(out / "snapshot.json", json.dumps(summary, indent=2).encode(), manifest, gz=False)
    out.rename(final)
    print(f"snapshot complete: {final}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--day", help="override the snapshot folder date (YYYY-MM-DD)")
    snapshot(ap.parse_args().day)
