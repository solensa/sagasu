"""Spot the same item posted on more than one marketplace."""
from __future__ import annotations

import re

from .geo import haversine_km
from .models import Listing

_STOP = {"a", "an", "the", "and", "with", "for", "in", "of", "on", "to", "x", "vgc", "good", "condition",
         "excellent", "great", "lovely", "beautiful", "collection", "only", "cm", "set", "piece"}
SOURCE_RANK = {"facebook": 0, "gumtree": 1, "ebay": 2}   # keep the richer listing when equal


def tokens(title: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", title.lower()) if t not in _STOP and len(t) > 1}


def same_item(a: Listing, b: Listing) -> bool:
    if a.source == b.source:
        return False
    ta, tb = tokens(a.title), tokens(b.title)
    if not ta or not tb:
        return False
    jac = len(ta & tb) / len(ta | tb)
    if jac < 0.5:
        return False
    if a.price is not None and b.price is not None:
        hi = max(a.price, b.price)
        if hi > 0 and abs(a.price - b.price) / hi > 0.15:
            return False
    if None not in (a.lat, a.lon, b.lat, b.lon):
        if haversine_km(a.lat, a.lon, b.lat, b.lon) > 8:  # type: ignore[arg-type]
            return False
    elif a.area != b.area:
        return False
    return True


def find_duplicates(listings: list[Listing]) -> dict[str, str]:
    """Return {duplicate_id: kept_id}. Keeps the listing with more photos, then by source rank."""
    order = sorted(listings, key=lambda l: (-len(l.images), SOURCE_RANK.get(l.source, 9), l.id))
    kept: list[Listing] = []
    dupes: dict[str, str] = {}
    for l in order:
        match = next((k for k in kept if same_item(l, k)), None)
        if match:
            dupes[l.id] = match.id
        else:
            kept.append(l)
    return dupes
