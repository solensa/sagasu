"""Facebook Marketplace: reads search results in a real browser, logged out by default.

Facebook has no public Marketplace API and automated access is against its
terms. This adapter is deliberately slow (one page every few seconds, once a
day), reads only search results and item pages, and never messages anyone.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

from ..config import Area, Product
from ..models import Listing
from . import parse_price

BASE = "https://www.facebook.com"
ID_RE = re.compile(r"/marketplace/item/(\d+)")
GONE = re.compile(r"(this listing (is no longer|isn't) available|listing (has been )?(sold|removed)|"
                  r"no longer available|this content isn't available)", re.I)
LOGIN_WALL = re.compile(r"(log in to continue|you must log in|log into facebook)", re.I)


# Marketplace's own condition filter: "good or better" and "like new" both include brand new
CONDITION = {"like_new": "new,used_like_new", "good": "new,used_like_new,used_good"}


def search_url(query: str, area: Area, radius_km: int, product: Product | None = None) -> str:
    slug = area.facebook or area.name.lower().replace(" ", "")
    url = f"{BASE}/marketplace/{slug}/search?query={quote(query)}&radius={radius_km}&sortBy=creation_time_descend&exact=false"
    if product is not None:
        if product.min_price:
            url += f"&minPrice={int(product.min_price)}"
        if product.max_price:
            url += f"&maxPrice={int(product.max_price)}"
        if product.condition in CONDITION:
            url += "&itemCondition=" + quote(CONDITION[product.condition], safe="")
    return url


def parse_cards(cards: list[dict[str, Any]]) -> list[Listing]:
    """Cards read: '£45', optional old price '£60', title, 'Town, Region'."""
    out: list[Listing] = []
    for c in cards:
        m = ID_RE.search(c.get("href", ""))
        if not m:
            continue
        lines = [l.strip() for l in (c.get("text") or "").splitlines() if l.strip()]
        prices = [l for l in lines if re.match(r"^(£\s?[\d,]+(\.\d\d)?|free)$", l, re.I)]
        rest = [l for l in lines if l not in prices]
        title = rest[0] if rest else c.get("aria", "")
        loc = rest[1] if len(rest) > 1 else ""
        if re.match(r"^\d[\d,.]*\s*(km|miles?)\b", loc, re.I):   # sometimes mileage for vehicles
            loc = rest[2] if len(rest) > 2 else ""
        if not title:
            continue
        price = parse_price(prices[0]) if prices else None
        l = Listing(source="facebook", source_id=m.group(1),
                    url=urljoin(BASE, f"/marketplace/item/{m.group(1)}/"),
                    title=title, price=price, location_text=loc,
                    images=[i for i in c.get("imgs", []) if i.startswith("http")][:1])
        if len(prices) > 1:
            old = parse_price(prices[1])
            if old and price is not None and old > price:
                l.price_drop_from = old
        out.append(l)
    return out


def parse_detail(listing: Listing, page: dict[str, Any]) -> Listing:
    meta = page.get("meta", {})
    text = page.get("text", "")
    desc = meta.get("og:description") or meta.get("description") or ""
    # The visible page has the full description after "Details" or "Seller's description"
    m = re.search(r"(?:Seller's description|Description|Details)\n(.+?)(?:\nSee (?:less|translation)|\nLocation is approximate"
                  r"|\nSeller information|\nToday's picks|\Z)", text, re.S)
    if m and len(m.group(1)) > len(desc):
        desc = m.group(1).strip()
    listing.description = desc[:6000]
    loc = re.search(r"Listed .*? in ([^\n]+)", text)
    if loc:
        listing.location_text = loc.group(1).strip()
    cond = re.search(r"\nCondition\n([^\n]+)", text)
    if cond:
        listing.condition_label = cond.group(1).strip()
    if meta.get("og:image") and not listing.images:
        listing.images = [meta["og:image"]]
    listing.detail_fetched = True
    return listing


class FacebookAdapter:
    name = "facebook"
    max_queries_per_product = 1   # keep the number of page loads low (plus one per wanted word, up to 3)

    def __init__(self, profile_dir: Path, radius_km: int = 50, headless: bool = True):
        # The browser opens on first use, so only the site being searched has a window open
        self._browser_args = dict(profile_dir=profile_dir, headless=headless, min_delay=6, max_delay=14)
        self._b = None
        self.debug_dir: Path | None = None   # set by the CLI; the first empty search saves a snapshot there
        self._snapshot_saved = False
        self.radius = radius_km
        self.blocked = False
        self.max_scrolls = 8      # each scroll loads roughly another 24 listings, if Facebook allows it

    def _dismiss(self) -> None:
        self.b.click_if_present("[aria-label='Decline optional cookies']", "button:has-text('Decline optional cookies')",
                                "[aria-label='Allow all cookies']")
        self.b.click_if_present("div[role='dialog'] [aria-label='Close']")

    def search(self, product: Product, query: str, area: Area) -> list[Listing]:
        if self.blocked:
            return []
        self.b.goto(search_url(query, area, self.radius, product), wait_selector="a[href*='/marketplace/item/']")
        self._dismiss()
        self.b.scroll(2)
        self._dismiss()
        self.b.scroll_until_stable("a[href*='/marketplace/item/']", max_rounds=self.max_scrolls)
        self._dismiss()
        cards = self.b.cards("a[href*='/marketplace/item/']")
        self.last_cards = cards
        self._maybe_snapshot(cards, query, area)
        if not cards and LOGIN_WALL.search(self.b.meta().get("text", "")):
            self.blocked = True
        return parse_cards(cards)

    def search_more(self, product: Product, query: str, area: Area) -> list[Listing]:
        """The same search, scrolled about three times further, for when today's finds look like poor matches."""
        normal = self.max_scrolls
        self.max_scrolls = normal * 3
        try:
            return self.search(product, query, area)
        finally:
            self.max_scrolls = normal

    def details(self, listing: Listing) -> Listing:
        if getattr(self, "gone", False):
            return listing
        if self.blocked:
            return listing
        self.b.goto(listing.url)
        self._dismiss()
        return parse_detail(listing, self.b.meta())

    def is_available(self, listing: Listing) -> bool | None:
        if getattr(self, "gone", False):
            return None
        status = self.b.goto(listing.url)
        self._dismiss()
        page = self.b.meta()
        if status == 404 or GONE.search(page.get("text", "")):
            return False
        if LOGIN_WALL.search(page.get("text", "")) and "/marketplace/item/" not in page.get("url", ""):
            return None
        return True

    def _maybe_snapshot(self, cards: list, query: str, area: Area, force: bool = False) -> None:
        if not cards and force:
            cards = getattr(self, "last_cards", [])
        if (cards and not force) or self.debug_dir is None or (self._snapshot_saved and not force):
            return
        self._snapshot_saved = True
        import datetime
        import logging
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        path = self.b.snapshot(self.debug_dir / f"{self.name}-{stamp}", cards, note=f"{query!r} near {area.name}")
        logging.getLogger(__name__).warning("%s: no listings found; saved what the browser saw to %s", self.name, path)

    @property
    def b(self):
        if self._b is None:
            from .browser import Browser
            self._b = Browser(**self._browser_args)
        return self._b

    def close(self) -> None:
        if self._b is not None:
            self._b.close()
            self._b = None
