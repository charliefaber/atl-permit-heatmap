"""Rules engine for crosswalk.yaml: classification dimensions and the issued-status test."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
DIMS = ["kind", "category", "work_class", "occupancy_class", "use_type"]


class UnmappedTypes(Exception):
    pass


@dataclass
class Crosswalk:
    raw: dict
    types: dict = field(init=False)

    def __post_init__(self):
        r = self.raw
        self.types = {k.strip().lower(): dict(zip(DIMS, v)) for k, v in r["types"].items()}
        bad = [k for k, v in r["types"].items() if len(v) != len(DIMS)]
        if bad:
            raise ValueError(f"crosswalk types need {len(DIMS)} values: {bad}")
        c = lambda p: re.compile(p, re.I)
        self.non_permit_numbers = c(r["non_permit_numbers"])
        self.legacy = [(c(p), k) for p, k in r["legacy_prefixes"]]
        self.desc_rules = [(c(p), cat, wc) for p, cat, wc in r["description_rules"]]
        self.occ_rules = [(c(p), v) for p, v in r["occupancy_rules"]]
        self.use_rules = [(c(p), v) for p, v in r["use_type_rules"]]
        self.use_default = r["use_type_default"]
        self.tags = {k: c(v) for k, v in r["scope_tags"].items()}
        st = r["status"]
        self.status = {}
        for verdict in ("issued", "ambiguous", "not_issued"):
            for s in st[verdict]:
                self.status[str(s).strip().lower()] = verdict
        self.duplicates = {s.lower() for s in r["duplicate_statuses"]}
        self.blank_legacy_before = r.get("blank_status_ambiguous_before")
        self.public = c(r["public_owner"])
        self.major_reno_value = float(r["major_renovation_value_2026usd"])

    # -------------------------------------------------------------- dimensions
    def known_type(self, raw_type: str | None) -> bool:
        return (raw_type or "").strip().lower() in self.types

    def classify(self, record_number: str, raw_type: str | None, text: str = "",
                 scope: str = "") -> dict:
        """Dimensions for one record. `text` is the description; `scope` is extra
        evidence for use_type (scope code, IBC group). Raises KeyError if unmapped."""
        key = (raw_type or "").strip().lower()
        if key not in self.types:
            raise KeyError(raw_type)
        d = dict(self.types[key])
        d["classified_by"] = "type"
        if self.non_permit_numbers.search(record_number or ""):
            d.update(kind="non_permit", classified_by="number")
        elif d["kind"] == "legacy":
            for rx, kind in self.legacy:
                if rx.search(record_number or ""):
                    d["kind"] = kind
                    d["classified_by"] = "legacy_prefix"
                    break
            else:
                raise KeyError(f"legacy prefix: {record_number}")
            if d["kind"] == "trade":
                d.update(category="TRADE", work_class="trade")
            elif d["kind"] == "sign":
                d.update(category="OTHER", work_class="sign", use_type="sign")
            elif d["kind"] == "non_permit":
                d.update(category="OTHER", work_class="other")
        low = (text or "").lower()
        if d["category"] == "DESC" or d["work_class"] == "DESC":
            cat, wc = "OTHER", "other"
            for rx, c_, w_ in self.desc_rules:
                if rx.search(low):
                    cat, wc = c_, w_
                    break
            if d["category"] == "DESC":
                d["category"] = cat
            if d["work_class"] == "DESC":
                d["work_class"] = wc
        if d["occupancy_class"] == "DESC":
            d["occupancy_class"] = next((v for rx, v in self.occ_rules if rx.search(low)), "unknown")
        if d["use_type"] == "DESC":
            ev = " ".join(x for x in (low, (scope or "").lower(), key) if x)
            d["use_type"] = next((v for rx, v in self.use_rules if rx.search(ev)),
                                 self.use_default.get(d["occupancy_class"], "unknown"))
            # occupancy follows a residential use_type found in the text
            if d["use_type"] in ("ADU", "townhome", "multifamily 5+", "duplex/2-4 unit",
                                 "single-family") and d["occupancy_class"] == "unknown":
                d["occupancy_class"] = "residential"
        d["scope_tags"] = self.scope_tags(low)
        return d

    def scope_tags(self, text: str) -> list[str]:
        return [k for k, rx in self.tags.items() if rx.search(text or "")]

    # -------------------------------------------------------------- status
    def status_verdict(self, status: str | None, record_date=None) -> str:
        """issued | ambiguous | not_issued | duplicate | unmapped. A blank status on a record
        dated before `blank_status_ambiguous_before` (legacy conversions) is ambiguous."""
        s = (status or "").strip().lower()
        if not s and record_date and self.blank_legacy_before and record_date < self.blank_legacy_before:
            return "ambiguous"
        if s in self.duplicates:
            return "duplicate"
        return self.status.get(s, "unmapped")

    def is_public(self, *texts) -> bool:
        return any(t and self.public.search(t) for t in texts)


def load(path: str | None = None) -> Crosswalk:
    with open(path or os.path.join(HERE, "crosswalk.yaml"), encoding="utf-8") as f:
        return Crosswalk(yaml.safe_load(f))
