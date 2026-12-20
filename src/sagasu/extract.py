"""Pull dimensions, condition issues, brands and seller-stated prices out of listing text."""
from __future__ import annotations

import re

from .matcher import has, norm

_NUM = r"(\d{1,3}(?:\.\d)?)"
_UNIT = r"\s*(cm|mm|in|inch|inches|\"|”)?"

# "H120 x W40 x D30cm", "120 x 40 x 30 cm", "Height 120cm", "W: 110cm"
_DIM_TRIPLE = re.compile(_NUM + r"\s*(?:cm|mm)?\s*[x×*]\s*" + _NUM + r"\s*(?:cm|mm)?\s*[x×*]\s*" + _NUM + _UNIT, re.I)
_DIM_DOUBLE = re.compile(_NUM + r"\s*(?:cm|mm)?\s*[x×*]\s*" + _NUM + _UNIT, re.I)
_L = r"\b([HWDL])\s*:?\s*"
_DIM_LETTERED = re.compile(_L + _NUM + r"\s*(?:cm|mm)?\s*[x×*,]\s*" + _L + _NUM + r"\s*(?:cm|mm)?\s*(?:[x×*,]\s*" + _L + _NUM + r")?" + _UNIT, re.I)
_DIM_LABELLED = re.compile(
    r"\b(height|h|width|w|depth|d|length|l)\b\s*[:=\-]?\s*" + _NUM + _UNIT, re.I)
_LABEL = {"height": "H", "h": "H", "width": "W", "w": "W", "depth": "D", "d": "D", "length": "L", "l": "L"}


def _fmt(n: str) -> str:
    return n[:-2] if n.endswith(".0") else n


def _unit(u: str | None) -> str:
    if not u:
        return "cm"
    u = u.lower()
    return "in" if u in ("in", "inch", "inches", '"', "”") else u


def dimensions(text: str) -> str:
    m = _DIM_LETTERED.search(text)
    if m:
        parts = [(m.group(i).upper(), _fmt(m.group(i + 1))) for i in (1, 3, 5) if m.group(i)]
        return " × ".join(f"{k} {v}" for k, v in parts) + f" {_unit(m.group(7))}"
    labelled: dict[str, str] = {}
    unit = "cm"
    for m in _DIM_LABELLED.finditer(text):
        key = _LABEL[m.group(1).lower()]
        if key not in labelled and m.group(3):          # require a unit for single labelled values
            labelled[key] = _fmt(m.group(2))
            unit = _unit(m.group(3))
    if len(labelled) >= 2:
        order = [k for k in ("H", "W", "D", "L") if k in labelled]
        return " × ".join(f"{k} {labelled[k]}" for k in order) + f" {unit}"
    m = _DIM_TRIPLE.search(text)
    if m:
        return f"{_fmt(m.group(1))} × {_fmt(m.group(2))} × {_fmt(m.group(3))} {_unit(m.group(4))}"
    m = _DIM_DOUBLE.search(text)
    if m and m.group(3):
        return f"{_fmt(m.group(1))} × {_fmt(m.group(2))} {_unit(m.group(3))}"
    if len(labelled) == 1:
        k, v = next(iter(labelled.items()))
        return f"{k} {v} {unit}"
    return ""


CONDITION_TERMS = {
    "scratch": "scratches", "scratches": "scratches", "scuff": "scuffs", "scuffs": "scuffs",
    "chip": "chips", "chipped": "chips", "chips": "chips", "dent": "dents", "dents": "dents",
    "water mark": "water marks", "water marks": "water marks", "ring mark": "ring marks", "ring marks": "ring marks",
    "watermark": "water marks", "stain": "stains", "stained": "stains", "stains": "stains",
    "wobbly": "wobbly", "wobble": "wobbly", "loose": "loose joint", "crack": "cracks", "cracked": "cracks",
    "broken": "broken part", "missing": "missing part", "damage": "damage", "damaged": "damage",
    "needs tlc": "needs TLC", "tlc": "needs TLC", "worn": "wear", "wear and tear": "wear", "fading": "fading",
    "faded": "fading", "sun bleached": "fading", "veneer lifting": "veneer lifting", "peeling": "peeling",
    "woodworm": "woodworm", "smoke": "smoke household", "pets": "pet household", "upcycle": "needs upcycling",
    "project": "project piece", "sticky drawer": "sticky drawer",
}
_NEGATIONS = ("no ", "not ", "without ", "free from ", "free of ", "zero ", "never ")


def condition_issues(text: str) -> list[str]:
    t = norm(text)
    found: list[str] = []
    for term, label in CONDITION_TERMS.items():
        for m in re.finditer(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", t):
            before = t[max(0, m.start() - 14):m.start()]
            if any(neg in before for neg in _NEGATIONS):
                continue
            if label not in found:
                found.append(label)
            break
    return found


def brand(text: str, brands: dict[str, list[str]]) -> tuple[str, str]:
    t = norm(text)
    # Vintage first, so "Old Colonial Ercol" wins over "Ercol"
    for kind in ("vintage", "current"):
        for b in sorted(brands.get(kind, []), key=len, reverse=True):
            if has(b, t):
                return b, kind
    return "", ""


_STATED = re.compile(
    r"(?:rrp|r\.r\.p|retail(?:s|ed)?(?: price)?|paid|cost|bought (?:it )?for|new (?:price|was|cost|for)|was £|currently)\D{0,20}£\s?(\d{2,5}(?:\.\d{2})?)"
    r"|£\s?(\d{2,5}(?:\.\d{2})?)\s*(?:new|rrp|when new|brand new price)", re.I)


def seller_stated_price(text: str) -> float | None:
    m = _STATED.search(text)
    if not m:
        return None
    return float(m.group(1) or m.group(2))


# ---- size and condition, as numbers and grades the per-product settings can check ----

_TO_CM = {"cm": 1.0, "mm": 0.1, "in": 2.54, "inch": 2.54, "inches": 2.54, '"': 2.54, "”": 2.54, "m": 100.0}
_LABELLED_CM = re.compile(
    r"\b(height|width|depth|length|h|w|d|l)(?![a-z])\s*[:=\-]?\s*(\d{1,4}(?:\.\d)?)\s*(cm|mm|inches|inch|\"|”|m)?(?![a-z])", re.I)
_LETTERED_GROUP = re.compile(r"\b[HWDL]\s*:?\s*\d{1,4}(?:\.\d)?(?:\s*(?:cm|mm))?\s*(?:[x×*,/]|\s)\s*[HWDL]\s*:?\s*\d", re.I)


def size_cm(text: str) -> dict[str, float]:
    """Height, width and depth in cm, only where the ad says which is which (H 120, width: 40cm...).

    Unlabelled "120 x 40 x 30" is left out: sellers put the numbers in any order."""
    out: dict[str, float] = {}
    lettered = bool(_LETTERED_GROUP.search(text))
    for m in _LABELLED_CM.finditer(text):
        key = m.group(1)[0].upper()
        unit = (m.group(3) or "").lower()
        if not unit:
            # A bare "H 120" counts only inside an "H120 x W40" group, or when another value nearby has a unit
            tail = text[m.end():m.end() + 40]
            u = re.search(r"(?<![a-z])(cm|mm|inches|inch)(?![a-z])", tail, re.I)
            if not (lettered and u):
                continue
            unit = u.group(1).lower()
        v = float(m.group(2)) * _TO_CM.get(unit, 1.0)
        if key not in out and 5 <= v <= 400:
            out[key] = round(v, 1)
    return out


LIKE_NEW = re.compile(r"\b(like new|as new|brand new|unused|never used|barely used|hardly used|mint|immaculate|pristine|"
                      r"excellent condition|perfect condition|flawless|new condition|new with tags|still boxed|in box)\b", re.I)
SERIOUS = {"broken part", "missing part", "cracks", "needs TLC", "woodworm", "needs upcycling", "project piece",
           "veneer lifting", "peeling", "damage", "wobbly"}


def condition_grade(text: str, label: str = "", issues: list[str] | None = None) -> str:
    """like_new, good, fair or "" (unknown), from the site's own condition field and the ad's words."""
    issues = condition_issues(text) if issues is None else issues
    lab = (label or "").lower()
    if issues:
        return "fair" if any(i in SERIOUS for i in issues) or "fair" in lab else "good"
    if "fair" in lab or "for parts" in lab:
        return "fair"
    if "like new" in lab or lab.startswith("new") or "new other" in lab or LIKE_NEW.search(text):
        return "like_new"
    if "good" in lab or "used" in lab:
        return "good"
    return ""


def fits_condition(want: str, grade: str) -> bool | None:
    """True or False against the product's condition setting; None when the ad doesn't say."""
    if want == "any":
        return True
    if not grade:
        return None
    if want == "like_new":
        return grade == "like_new"
    return grade in ("like_new", "good")
