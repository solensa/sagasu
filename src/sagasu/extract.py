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
