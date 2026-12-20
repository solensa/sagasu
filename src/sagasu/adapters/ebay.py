"""eBay UK through the official Browse API (free developer account)."""
from __future__ import annotations

import base64
import html
import re
import time
from typing import Any

import httpx

from ..config import Area, Product
from ..models import Listing

API = "https://api.ebay.com"
# eBay condition ids: 1000 new, 1500 new other, 2500 refurbished, 3000 used. "For parts" (7000) is left out.
# eBay has no "used, like new" for furniture, so "like new" from a used seller is checked from the ad.
CONDITIONS = {"like_new": "1000|1500|2500|3000", "good": "1000|1500|2500|3000"}
SCOPE = "https://api.ebay.com/oauth/api_scope"


class EbayAdapter:
    name = "ebay"
    max_queries_per_product = 99

    def __init__(self, client_id: str, client_secret: str, category_ids: str = "3197",
                 client: httpx.Client | None = None):
        self.client_id = client_id
        self.client_secret = client_secret
        self.category_ids = category_ids
        self.http = client or httpx.Client(base_url=API, timeout=30)
        self._token: str | None = None
        self._token_exp = 0.0

    # ---- auth -----------------------------------------------------------
    def _auth(self) -> dict[str, str]:
        if not self._token or time.time() > self._token_exp - 60:
            basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
            r = self.http.post("/identity/v1/oauth2/token",
                               headers={"Authorization": f"Basic {basic}",
                                        "Content-Type": "application/x-www-form-urlencoded"},
                               data={"grant_type": "client_credentials", "scope": SCOPE})
            r.raise_for_status()
            d = r.json()
            self._token = d["access_token"]
            self._token_exp = time.time() + int(d.get("expires_in", 7200))
        return {"Authorization": f"Bearer {self._token}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_GB",
                "Accept-Language": "en-GB"}

    # ---- search ---------------------------------------------------------
    def filters(self, product: Product, area: Area) -> str:
        f = ["deliveryOptions:{SELLER_ARRANGED_LOCAL_PICKUP}", "pickupCountry:GB",
             f"pickupPostalCode:{area.postcode.replace(' ', '')}", f"pickupRadius:{int(area.radius_km)}",
             "pickupRadiusUnit:km"]
        if product.min_price or product.max_price:
            lo = int(product.min_price) if product.min_price else ""
            hi = int(product.max_price) if product.max_price else ""
            f += [f"price:[{lo}..{hi}]", "priceCurrency:GBP"]
        if product.condition in CONDITIONS:
            f.append("conditionIds:{" + CONDITIONS[product.condition] + "}")
        return ",".join(f)

    def search(self, product: Product, query: str, area: Area, offset: int = 0) -> list[Listing]:
        if not area.postcode:
            return []
        params = {"q": query, "filter": self.filters(product, area), "limit": "100", "sort": "newlyListed"}
        if offset:
            params["offset"] = str(offset)
        if self.category_ids:
            params["category_ids"] = self.category_ids
        r = self.http.get("/buy/browse/v1/item_summary/search", params=params, headers=self._auth())
        r.raise_for_status()
        found = [self._from_summary(s) for s in r.json().get("itemSummaries", [])]
        if not offset and query == product.queries[0]:
            found += self.search_aspects(product, query, area)
        return found

    def search_aspects(self, product: Product, query: str, area: Area) -> list[Listing]:
        """eBay's own Brand, Material and Style boxes, for wanted words: one search each, up to 3.

        Sellers often leave these boxes empty, so this runs alongside the word searches, never instead."""
        cat = (self.category_ids or "").split(",")[0]
        if not cat:
            return []
        out: list[Listing] = []
        picks = ([("Brand", w) for w in product.want_brand] + [("Material", w) for w in product.want_material]
                 + [("Style", w) for w in product.want_style])[:3]
        for aspect, word in picks:
            value = word.strip().title().replace("|", " ").replace("}", "").replace("{", "")
            params = {"q": query, "filter": self.filters(product, area), "limit": "50", "sort": "newlyListed",
                      "category_ids": cat, "aspect_filter": f"categoryId:{cat},{aspect}:{{{value}}}"}
            try:
                r = self.http.get("/buy/browse/v1/item_summary/search", params=params, headers=self._auth())
                if r.status_code == 200:
                    out += [self._from_summary(s) for s in r.json().get("itemSummaries", [])]
            except httpx.HTTPError:
                pass
        return out

    def search_more(self, product: Product, query: str, area: Area) -> list[Listing]:
        """The next 200 results, for when today's finds look like poor matches."""
        return self.search(product, query, area, offset=100) + self.search(product, query, area, offset=200)

    @staticmethod
    def _from_summary(s: dict[str, Any]) -> Listing:
        imgs = [s.get("image", {}).get("imageUrl")] + [i.get("imageUrl") for i in s.get("additionalImages", [])]
        loc = s.get("itemLocation", {}) or {}
        price = s.get("price") or s.get("currentBidPrice") or {}
        return Listing(
            source="ebay",
            source_id=s["itemId"],
            url=s.get("itemWebUrl", ""),
            title=s.get("title", ""),
            price=float(price["value"]) if price.get("value") else None,
            location_text=", ".join(x for x in [loc.get("city"), loc.get("postalCode")] if x),
            postcode=loc.get("postalCode", "") or "",
            images=[_big(i) for i in imgs if i],
            description=s.get("shortDescription", "") or "",
            condition_label=s.get("condition", "") or "",
        )

    # ---- details --------------------------------------------------------
    def details(self, listing: Listing) -> Listing:
        r = self.http.get(f"/buy/browse/v1/item/{listing.source_id}", headers=self._auth())
        if r.status_code != 200:
            return listing
        d = r.json()
        desc = d.get("shortDescription") or ""
        if d.get("description"):
            desc = _strip_html(d["description"])
        aspects = "; ".join(f"{a['name']}: {a['value']}" for a in d.get("localizedAspects", []) or []
                            if a.get("name") and a.get("value"))
        listing.description = "\n".join(x for x in [desc, aspects] if x)[:6000]
        imgs = [d.get("image", {}).get("imageUrl")] + [i.get("imageUrl") for i in d.get("additionalImages", []) or []]
        imgs = [_big(i) for i in imgs if i]
        if len(imgs) > len(listing.images):
            listing.images = imgs
        loc = d.get("itemLocation") or {}
        if loc.get("postalCode"):
            listing.postcode = loc["postalCode"]
        if loc.get("city"):
            listing.location_text = ", ".join(x for x in [loc.get("city"), loc.get("postalCode")] if x)
        listing.detail_fetched = True
        return listing

    def is_available(self, listing: Listing) -> bool | None:
        r = self.http.get(f"/buy/browse/v1/item/{listing.source_id}", headers=self._auth())
        if r.status_code == 404:
            return False
        if r.status_code != 200:
            return None
        d = r.json()
        end = d.get("itemEndDate")
        if end and end < time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()):
            return False
        avail = (d.get("estimatedAvailabilities") or [{}])[0].get("estimatedAvailabilityStatus")
        return avail != "OUT_OF_STOCK"

    def close(self) -> None:
        self.http.close()


def _big(url: str) -> str:
    # eBay serves s-l225 thumbnails in summaries; s-l1600 is the full photo
    return re.sub(r"s-l\d+\.", "s-l1600.", url)


def _strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", s)).strip()
