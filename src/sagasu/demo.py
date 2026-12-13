"""Sample report data (invented listings), for checking the page before the first real run."""
from __future__ import annotations

from datetime import date


def demo_payload() -> dict:
    today = [
        {"id": "facebook:1001", "source": "facebook", "source_id": "1001", "url": "https://www.facebook.com/marketplace/",
         "title": "MUJI oak stacking shelf, 3 tier (sample)", "price": 45.0, "location_text": "Hackney, London",
         "images": [], "product": "MUJI", "area": "London", "distance_km": 6.2, "dims": "H 121 × W 42 × D 28 cm",
         "condition_issues": [], "brand": "MUJI", "brand_kind": "current",
         "retail": {"price": 149, "name": "MUJI Stacking Shelf", "url": "https://www.muji.com/uk/", "retailer": "MUJI",
                    "kind": "table", "match": "exact", "saving": 104, "saving_pct": 70}, "price_drop_from": None},
        {"id": "gumtree:2002", "source": "gumtree", "source_id": "2002", "url": "https://www.gumtree.com/",
         "title": "Mid-century teak console table (sample)", "price": 80.0, "location_text": "Brockenhurst",
         "images": [], "product": "Console table", "area": "Lymington", "distance_km": 7.4,
         "dims": "H 76 × W 110 × D 35 cm", "condition_issues": ["ring marks", "loose joint"], "brand": "",
         "brand_kind": "", "retail": None, "price_drop_from": 110.0},
        {"id": "ebay:3003", "source": "ebay", "source_id": "3003", "url": "https://www.ebay.co.uk/",
         "title": "Habitat oak ladder shelf, 3 tier (sample)", "price": 30.0, "location_text": "Cherry Hinton, Cambridge",
         "images": [], "product": "Ladder shelf", "area": "Cambridge", "distance_km": 4.1, "dims": "",
         "condition_issues": ["scratches"], "brand": "Habitat", "brand_kind": "current",
         "retail": {"price": 120, "kind": "seller", "match": "seller", "name": "", "url": "", "retailer": "",
                    "saving": 90, "saving_pct": 75}, "price_drop_from": None},
    ]
    for c in today:
        c["status"] = "new"
    return {
        "date": date.today().isoformat(),
        "summary": {"new": 3, "price_drops": 1, "retail": 2, "shown": 3, "searched": {}, "errors": {}},
        "today": today[:2],
        "earlier": [dict(c, status="reported") for c in today[2:]],
        "shortlist": [],
        "searches": {
            "products": [{"name": n, "prefer": p, "queries": [n]} for n, p in [
                ("Ladder shelf", ["oak", "mid-century", "3 tier"]), ("MUJI", ["oak"]), ("Shoe rack", ["tall", "oak"]),
                ("Console table", ["mid-century", "teak"]), ("Side table", ["mid-century", "teak"])]],
            "areas": [{"name": n, "radius_km": 30} for n in ("Lymington", "London", "Cambridge")],
        },
    }
