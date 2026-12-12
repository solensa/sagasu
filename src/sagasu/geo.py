"""Geocoding with the free postcodes.io service, and distances."""
from __future__ import annotations

import math
import re

import httpx

from .db import DB

UK_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})?\b", re.I)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class Geocoder:
    def __init__(self, db: DB, client: httpx.Client | None = None):
        self.db = db
        self.http = client or httpx.Client(base_url="https://api.postcodes.io", timeout=15)

    def locate(self, postcode: str = "", place: str = "") -> tuple[float, float] | None:
        for key, fn in ((postcode, self._postcode), (place, self._place)):
            key = (key or "").strip()
            if not key:
                continue
            cache_key = f"{fn.__name__}:{key.lower()}"
            hit = self.db.geo_get(cache_key)
            if hit is not None:
                if hit[0] is not None:
                    return hit  # type: ignore[return-value]
                continue
            try:
                res = fn(key)
            except httpx.HTTPError:
                res = None  # don't cache network errors
                continue
            self.db.geo_put(cache_key, res)
            if res:
                return res
        return None

    def _postcode(self, pc: str) -> tuple[float, float] | None:
        pc = pc.upper().replace(" ", "")
        if len(pc) >= 5:
            r = self.http.get(f"/postcodes/{pc}")
            if r.status_code == 200:
                d = r.json()["result"]
                return d["latitude"], d["longitude"]
        # outward code only, e.g. "SO41"
        outward = UK_POSTCODE.match(pc)
        if outward:
            r = self.http.get(f"/outcodes/{outward.group(1)}")
            if r.status_code == 200:
                d = r.json()["result"]
                if d.get("latitude") is not None:
                    return d["latitude"], d["longitude"]
        return None

    def _place(self, place: str) -> tuple[float, float] | None:
        # "Brockenhurst, Hampshire" -> try the full string, then the first part
        for q in dict.fromkeys([place, place.split(",")[0].strip()]):
            if not q:
                continue
            r = self.http.get("/places", params={"q": q, "limit": 5})
            if r.status_code != 200:
                continue
            results = r.json().get("result") or []
            if results:
                # Prefer settlements over other place types
                results.sort(key=lambda x: 0 if x.get("local_type") in ("City", "Town", "Village", "Suburban Area", "Hamlet") else 1)
                return results[0]["latitude"], results[0]["longitude"]
        return None
