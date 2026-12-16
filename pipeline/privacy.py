"""Public-safe text: descriptions and addresses for anything exported or published.

SPEC Phase 3 privacy rules: descriptions trimmed to 120 characters with names, phone
numbers and emails stripped; never a full residential house number; commercial and
public projects may show the full address.

Name stripping is best-effort. Known names (owner, applicant, contractor from the detail
page) are removed exactly; for records without a detail page, project-name patterns that
usually carry a surname ("SMITH RESIDENCE", "JONES- ADDITION (RES)") are removed too.
"""
from __future__ import annotations

import re

MAX_LEN = 120
_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_URL = re.compile(r"https?://\S+|www\.\S+", re.I)
# "SMITH RESIDENCE", "Jones house", "THE SMITH HOME"
_NAMED_HOME = re.compile(r"\b(?:the\s+)?[A-Z][A-Za-z'\-]+\s+(residence|house|home|property|res\.)\b", re.I)
# leading "SURNAME- ..." / "SURNAME: ..." / "J. SMITH - ..." project names (1-3 words)
_LEAD_NAME = re.compile(r"^\s*((?:[A-Z][A-Za-z.'\-]*\s+){0,2}[A-Z][A-Za-z.'\-]+)\s*[-–:]\s+")
# words that start real descriptions and must not be taken for names
_KEEP_LEAD = re.compile(
    r"^(new|demo\w*|addition|add|alter\w*|renovat\w*|remodel\w*|repair\w*|replace\w*|convert\w*|"
    r"interior|exterior|install\w*|construct\w*|erect|build\w*|residential|commercial|res|com|"
    r"phase|unit|suite|ste|bldg|building|lot|tenant|retail|office|restaurant|hotel|multi\w*|"
    r"single|sfr|sfd|adu|pool|deck|fence|roof\w*|hvac|electrical|plumbing|mechanical|sign\w*|"
    r"permit|revision|otc|express|xprs|scope|the|a|an|garage|porch|kitchen|bath\w*|basement|"
    r"site|land|grading|foundation|shell|core|amenity|parking|apartment\w*|townhome\w*|"
    r"condo\w*|church|school|hospital|airport|marta|city|county|state)\b", re.I)
_HOME_OK = {"family", "single", "new", "existing", "private", "main", "primary", "story", "unit",
            "detached", "attached", "guest", "carriage", "pool", "tiny", "town", "row", "model",
            "spec", "duplex", "mobile", "manufactured", "the", "a", "my", "our", "entire", "whole",
            "rental", "residential", "dwelling", "two", "one", "brick", "wood", "frame", "historic"}
# "Mr. Smith", "DR. & MRS. JAMES F JONES", "Mrs Lee's deck": the honorific and up to 3 name
# tokens go; consuming stops at a word that reads as part of the work description.
_HONORIFIC = re.compile(r"(?<![A-Za-z])(?:mr|mrs|dr|ms\.)\.?(?:\s*&\s*(?:mr|mrs|ms|dr)\.?)?\s+", re.I)
_WORK_WORDS = {"retaining", "wall", "walls", "house", "home", "residence", "res", "repair", "repairs",
               "remodel", "remodeling", "renovation", "kitchen", "bath", "bathroom", "deck", "roof",
               "addition", "fence", "garage", "porch", "pool", "basement", "driveway", "unit", "units",
               "slim", "panel", "hvac", "and", "at", "for", "to", "in", "on", "of", "with", "property"}
_UNIT_WORD = re.compile(r"^(sq|square|sf|s\.f|ft|feet|foot|lf|unit|units|stor|bed|bath|gal|amp|"
                        r"ton|kw|car|space|seat|room|x\b|%|')", re.I)
_HOUSE_NUM = re.compile(r"(?<![\d$,.#/\-])(\d{2,6})(\s+)([A-Za-z][A-Za-z.']*)")


def _strip_honorifics(text: str) -> str:
    out, pos = [], 0
    for m in _HONORIFIC.finditer(text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.start()])
        end, taken = m.end(), 0
        rest = text[m.end():]
        k = 0
        while taken < 3:
            tm = re.match(r"([A-Za-z][A-Za-z'.\-]*)(\s*)", rest[k:])
            if not tm:
                break
            word = tm.group(1).lower().rstrip(".").removesuffix("'s").removesuffix("s'")
            if word in _WORK_WORDS or _KEEP_LEAD.match(word) and len(word) > 1:
                break
            k += tm.end()
            taken += 1
        if taken == 0:
            out.append(m.group(0))
            pos = m.end()
            continue
        pos = m.end() + k
    out.append(text[pos:])
    return "".join(out)


def _floor_house_numbers(text: str) -> str:
    def sub(m):
        n, sp, word = m.group(1), m.group(2), m.group(3)
        if _UNIT_WORD.match(word) or int(n) < 100:
            return m.group(0)
        return f"{int(n) // 100 * 100}{sp}{word}"
    return _HOUSE_NUM.sub(sub, text)


def scrub_description(text: str | None, names: list[str] | tuple = (), residential: bool = True) -> str | None:
    if not text:
        return None
    t = re.sub(r"\s+", " ", str(text)).strip()
    t = _URL.sub("", t)
    t = _EMAIL.sub("", t)
    t = _PHONE.sub("", t)
    for n in sorted({n for n in names if n}, key=len, reverse=True):
        for part in [n] + [w for w in re.findall(r"[A-Za-z][A-Za-z'\-]{3,}", n)]:
            t = re.sub(r"(?<![A-Za-z])" + re.escape(part) + r"(?![A-Za-z])", "", t, flags=re.I)
    t = _strip_honorifics(t)
    t = _NAMED_HOME.sub(lambda m: m.group(0) if m.group(0).split()[-2].lower() in _HOME_OK
                        else m.group(1), t)
    m = _LEAD_NAME.match(t)
    if m and not _KEEP_LEAD.match(m.group(1)):
        t = t[m.end():]
    if residential:
        t = _floor_house_numbers(t)
    t = re.sub(r"\s+([,.;:)])", r"\1", re.sub(r"\(\s*\)", "", t))
    t = re.sub(r"\s{2,}", " ", t).strip(" -–:;,")
    if len(t) > MAX_LEN:
        cut = t[:MAX_LEN - 1]
        sp = cut.rfind(" ")
        t = (cut[:sp] if sp > MAX_LEN * 0.6 else cut).rstrip(" ,;:-") + "…"
    return t or None


def public_location(r: dict) -> str | None:
    """Full street address only for commercial and public projects; otherwise the block."""
    commercial = r.get("occupancy_class") in ("commercial", "institutional", "industrial") or r.get("is_public_owner")
    if commercial and r.get("address_norm"):
        line = r["address_norm"].split(",")[0].strip()
        return line.title() if line else r.get("block_label")
    return r.get("block_label")
