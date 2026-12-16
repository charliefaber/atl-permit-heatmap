"""The binary cube format (pipeline/cube.py; decoded in the browser by web/src/cube.ts)."""
import gzip

import h3

from pipeline import export
from pipeline.cube import NULL_I32, CubeWriter, content_name, int_dtype, read_cube


def test_round_trip_and_types():
    w = CubeWriter("r8", ["a", "b"], months=3, quarters=1, meta={"categories": ["X"]})
    pos = [0, 2, 4]  # (a, m0), (a, m2), (b, m1)
    w.cells(pos)
    w.field("n", [1, 300, 70000])
    w.field("w", [0.25, 1.5, 2.126], scale=100)
    w.field("v", [5e9, 0, 1])  # over u32 -> f64
    w.nullable("chg", [1.25, None], 1000)
    w.codes("chl", [0, 3])
    data = w.to_bytes()
    assert data[:2] == b"\x1f\x8b"
    c = read_cube(data)
    types = {s["name"]: s["dtype"] for s in c["header"]["sections"]}
    assert types == {"pos": "u32", "n": "u32", "w": "u8", "v": "f64", "chg": "i32", "chl": "u8"}
    assert c["pos"] == pos and c["n"] == [1, 300, 70000]
    assert c["w"] == [0.25, 1.5, 2.13] and c["v"] == [5e9, 0, 1]
    assert c["chg"] == [1.25, None] and c["chl"] == [0, 3]
    # every section starts 8-byte aligned, so the browser can view it as a typed array in place
    raw = gzip.decompress(data)
    hl = int.from_bytes(raw[4:8], "little")
    assert (8 + hl) % 8 == 0
    assert all(s["offset"] % 8 == 0 for s in c["header"]["sections"])
    assert NULL_I32 not in [v for v in c["chg"] if v is not None]


def test_deterministic_and_named_by_content():
    def build():
        w = CubeWriter("r7", ["k"], 1, 1)
        w.cells([0])
        w.field("n", [3])
        return w.to_bytes()
    a, b = build(), build()
    assert a == b
    assert content_name("r7", a) == content_name("r7", b)
    assert content_name("r7", a).startswith("r7.") and content_name("r7", a).endswith(".bin")


def test_int_dtype():
    assert int_dtype([0, 255]) == "u8" and int_dtype([256]) == "u16"
    assert int_dtype([70000]) == "u32" and int_dtype([2 ** 32]) == "f64"


def _permit(rid, month, cat, h, v=None, nb="Kirkwood"):
    return {"source_record_id": rid, "month": month, "category": cat, "h3_r7": h3.cell_to_parent(h, 7),
            "h3_r8": h3.cell_to_parent(h, 8), "h3_r9": h, "neighborhood": nb, "npu": "O",
            "value_for_metrics_2026usd": v, "units_added": 2 if cat == "NEW_CONSTRUCTION" else 0,
            "occupancy_class": "residential", "is_public_owner": False}


def test_write_cubes_sums_match_records(tmp_path):
    h = h3.latlng_to_cell(33.75, -84.33, 9)
    recs = [_permit("A", "2024-01", "NEW_CONSTRUCTION", h, 200_000.0),
            _permit("B", "2024-01", "DEMOLITION", h),
            _permit("C", "2024-03", "TRADE", h, 5_000.0, nb="Edgewood")]
    vecs = {id(r): (1, 2.5, r["value_for_metrics_2026usd"] or 0.0, 1 if r["value_for_metrics_2026usd"] else 0,
                    1 if r["source_record_id"] == "A" else 0, r["units_added"]) for r in recs}
    tables = {g: [] for g in export.GEOS}
    views = {"demos": {"label": "D", "metric": "count", "filter": {"category": "DEMOLITION"}}}
    cubes, view_cubes, stats = export.write_cubes(str(tmp_path), recs, vecs, ["2024-01", "2024-02", "2024-03"],
                                                  ["2024Q1"], tables, views, {}, set())
    core = read_cube((tmp_path / cubes["r9"]["core"]).read_bytes())
    assert core["header"]["keys"] == [h] and core["pos"] == [0, 2]
    assert core["n"] == [2, 1] and core["v"] == [200_000, 5_000] and core["nv"] == [1, 1]
    assert core["td"] == [1, 0] and core["u"] == [2, 0] and core["w"] == [5.0, 2.5]
    assert len(core["verts"]) == 12 and core["header"]["label_names"] == ["Kirkwood"]  # most common per hex
    cat = read_cube((tmp_path / cubes["r9"]["cat"]).read_bytes())
    assert cat["n.DEMOLITION"] == [1, 0] and cat["v.NEW_CONSTRUCTION"] == [200_000, 0]
    nb = read_cube((tmp_path / cubes["neighborhood"]["core"]).read_bytes())
    assert nb["header"]["keys"] == ["Edgewood", "Kirkwood"] and nb["n"] == [1, 2]
    vc = read_cube((tmp_path / view_cubes["demos"]["r8"]).read_bytes())
    assert vc["x"] == [1] and vc["n"] == [1] and vc["nv"] == [0]
    assert stats["r9"] == (1, 2)
