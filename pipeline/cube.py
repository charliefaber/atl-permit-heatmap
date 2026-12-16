"""Sparse binary data cubes: one file per geography holding every month of every metric.

The map used to fetch one JSON file per (month, resolution, view): thousands of small files,
a network round trip per time step, and only the numbers someone had precomputed. A cube holds
the whole history for one geography (H3 r7/r8/r9, neighborhoods or NPUs), so the browser can sum
any time window, any category subset and recompute change scores locally, with no further
requests while the reader scrubs or plays the timeline.

Layout (all little-endian):

    "APC1"                  magic
    u32                     header length in bytes
    header                  UTF-8 JSON, padded with spaces so sections start 8-byte aligned
    sections                back to back, each padded to 8 bytes

The header names the keys (H3 cells or area names), the period counts, and each section:
{name, dtype, shape, offset, length[, scale][, delta]}. Shapes:

    cell   one value per occupied (key, month) cell, in the order of the `pos` section
    keyq   dense key x quarter (official Phase 2 change scores)
    vert   six [lng, lat] vertices per key, x 1e5 (hexagon outlines)

`pos` lists the occupied cells as key * months + month, ascending, delta-encoded. Integer
sections with a `scale` hold value * scale (weighted points keep 2 decimals that way). A file
written with `gzip=True` is gzip-compressed (fixed mtime, so builds are byte-identical); the
client sniffs the gzip magic, so it works whether or not the host also compresses it.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import struct
import sys
from array import array

MAGIC = b"APC1"
NULL_I32 = -2147483648  # missing value in a scaled i32 section

_TYPECODE = {"u8": "B", "u16": "H", "u32": "I", "i32": "i", "f32": "f", "f64": "d"}
_LIMIT = {"u8": 255, "u16": 65535, "u32": 4294967295}


def _pad8(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 8)


def _arr(dtype: str, values) -> bytes:
    a = array(_TYPECODE[dtype], values)
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def int_dtype(values, signed=False) -> str:
    """Smallest unsigned type that holds every value, else f64 (huge dollar sums)."""
    hi = max(values, default=0)
    if signed:
        return "i32"
    for t in ("u8", "u16", "u32"):
        if hi <= _LIMIT[t]:
            return t
    return "f64"


class CubeWriter:
    """Collects sections for one cube file. Call cells() once with the occupied cells, then
    add fields aligned to them."""

    def __init__(self, geo: str, keys: list[str], months: int, quarters: int, meta: dict | None = None):
        self.header = {"geo": geo, "keys": keys, "months": months, "quarters": quarters,
                       "sections": [], **(meta or {})}
        self._blobs: list[bytes] = []
        self._offset = 0
        self.nnz = 0

    def _add(self, name, dtype, shape, data: bytes, length, **extra):
        self.header["sections"].append({"name": name, "dtype": dtype, "shape": shape,
                                        "offset": self._offset, "length": length, **extra})
        blob = _pad8(data)
        self._blobs.append(blob)
        self._offset += len(blob)

    def cells(self, pos: list[int]):
        """Occupied cells (key * months + month), ascending."""
        deltas = [p - q for p, q in zip(pos, [0] + pos[:-1])]
        self.nnz = len(pos)
        self.header["nnz"] = len(pos)
        self._add("pos", "u32", "cell", _arr("u32", deltas), len(pos), delta=True)

    def field(self, name: str, values, scale: int | None = None, shape="cell"):
        """Non-negative numbers; floats are stored as round(value * scale) when scale is set."""
        if scale:
            ints = [int(round((v or 0) * scale)) for v in values]
        else:
            ints = [int(round(v or 0)) for v in values]
        dt = int_dtype(ints)
        if dt == "f64":
            data = _arr("f64", [float(v or 0) * (scale or 1) for v in values])
        else:
            data = _arr(dt, ints)
        extra = {"scale": scale} if scale else {}
        self._add(name, dt, shape, data, len(ints), **extra)

    def nullable(self, name: str, values, scale: int, shape="keyq"):
        """Signed scaled values with None kept as NULL_I32 (change ratios). Values beyond the
        i32 range are clamped (a ratio of 200,000x draws like any ratio over 2x)."""
        hi = 2147483647
        ints = [NULL_I32 if v is None else max(-hi, min(hi, int(round(v * scale)))) for v in values]
        self._add(name, "i32", shape, _arr("i32", ints), len(ints), scale=scale, null=NULL_I32)

    def codes(self, name: str, values, shape="keyq"):
        self._add(name, "u8", shape, _arr("u8", values), len(values))

    def verts(self, coords: list[float]):
        self._add("verts", "i32", "vert", _arr("i32", [int(round(c * 1e5)) for c in coords]),
                  len(coords), scale=100000)

    def to_bytes(self, compress=True) -> bytes:
        head = json.dumps(self.header, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
        pre = len(MAGIC) + 4
        head += b" " * (-(pre + len(head)) % 8)
        raw = MAGIC + struct.pack("<I", len(head)) + head + b"".join(self._blobs)
        return gzip.compress(raw, 9, mtime=0) if compress else raw


def content_name(stem: str, data: bytes) -> str:
    """`stem.<hash>.bin`, so the file can be cached forever and the manifest names the version."""
    return f"{stem}.{hashlib.sha1(data).hexdigest()[:10]}.bin"


def read_cube(data: bytes) -> dict:
    """Decoder (tests and debugging); mirrors web/src/cube.ts. Returns the header plus
    {name: list} with `pos` un-delta'd and scales applied."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    assert data[:4] == MAGIC, "not a cube"
    (hl,) = struct.unpack("<I", data[4:8])
    header = json.loads(data[8:8 + hl])
    base = 8 + hl
    out = {"header": header}
    for s in header["sections"]:
        a = array(_TYPECODE[s["dtype"]])
        size = a.itemsize * s["length"]
        a.frombytes(data[base + s["offset"]: base + s["offset"] + size])
        if sys.byteorder != "little":
            a.byteswap()
        vals = list(a)
        if s.get("delta"):
            acc = 0
            for i, v in enumerate(vals):
                acc += v
                vals[i] = acc
        if "null" in s:
            vals = [None if v == s["null"] else v / s["scale"] for v in vals]
        elif s.get("scale"):
            vals = [v / s["scale"] for v in vals]
        out[s["name"]] = vals
    return out
