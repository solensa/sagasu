"""Gumtree UK: reads its public search pages in a real browser."""
from __future__ import annotations

import json
import re

# Pages Gumtree shows instead of results when it thinks a robot is searching
BLOCK = re.compile(r"(access denied|unusual (traffic|activity)|are you a (robot|human)|verify (that )?you are (a )?human|"
                   r"just a moment|captcha|request (was )?blocked|pardon our interruption)", re.I)
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

from ..config import Area, Product
from ..models import Listing
from . import parse_price

BASE = "https://www.gumtree.com"
ID_RE = re.compile(r"/p/[^?#]*?/(\d{6,})")


def search_url(query: str, area: Area, distance_miles: int, category: str = "home-garden",
               product: Product | None = None) -> str:
    # With "all", Gumtree guesses one narrow sub-category from the words (for example
    # "ladder shelf" becomes "Other Wardrobes, Shelving & Storage") and misses most ads.
    params = {"search_category": category, "q": query, "search_location": area.gumtree or area.name,
              "distance": distance_miles, "sort": "date"}
    # Gumtree filters by price but has no condition filter for furniture: condition is checked from the ad
    if product is not None and product.min_price:
        params["min_price"] = int(product.min_price)
    if product is not None and product.max_price:
        params["max_price"] = int(product.max_price)
    return f"{BASE}/search?" + urlencode(params)


def parse_cards(cards: list[dict[str, Any]]) -> list[Listing]:
    out: list[Listing] = []
    for c in cards:
        m = ID_RE.search(c.get("href", ""))
        if not m or c.get("nearby"):
            continue
        lines = [l.strip() for l in (c.get("text") or "").splitlines() if l.strip()]
        price_txt = c.get("price") or next((l for l in lines if "£" in l or l.lower() == "free"), "")
        title = c.get("title") or next((l for l in lines if "£" not in l and len(l) > 6
                                        and not re.match(r"^\d+\s*(mins?|hours?|days?)\b", l, re.I)), "")
        loc = c.get("location") or ""
        if not loc:
            # The location line usually follows the title and has no price
            try:
                i = lines.index(title)
                loc = next((l for l in lines[i + 1:] if "£" not in l and len(l) < 60), "")
            except ValueError:
                pass
        if not title:
            continue
        out.append(Listing(source="gumtree", source_id=m.group(1), url=urljoin(BASE, urlparse(c["href"]).path),
                           title=title, price=parse_price(price_txt), location_text=loc,
                           description=c.get("description", "") or "",
                           images=[i for i in c.get("imgs", []) if i.startswith("http")][:1]))
    return out


def parse_detail(listing: Listing, page: dict[str, Any]) -> Listing:
    meta = page.get("meta", {})
    for raw in page.get("ld", []):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        for d in data if isinstance(data, list) else [data]:
            if not isinstance(d, dict) or d.get("@type") not in ("Product", "Offer", "IndividualProduct"):
                continue
            if d.get("description"):
                listing.description = d["description"]
            imgs = d.get("image")
            if isinstance(imgs, str):
                imgs = [imgs]
            if imgs and len(imgs) > len(listing.images):
                listing.images = [i for i in imgs if isinstance(i, str)]
            offers = d.get("offers") or {}
            if isinstance(offers, dict) and offers.get("price") and listing.price is None:
                listing.price = float(offers["price"])
    if not listing.description:
        listing.description = meta.get("og:description") or meta.get("description") or ""
    if not listing.images and meta.get("og:image"):
        listing.images = [meta["og:image"]]
    pc = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?)\b", meta.get("og:locality", "") + " " + listing.location_text)
    if pc and not listing.postcode:
        listing.postcode = pc.group(1)
    listing.detail_fetched = True
    return listing


GONE = re.compile(r"(no longer available|this ad has (been )?(removed|expired)|ad not found|has been sold)", re.I)


class GumtreeAdapter:
    name = "gumtree"
    max_queries_per_product = 1   # fewer page loads: Gumtree's bot protection kicks in after a burst of searches

    def __init__(self, profile_dir: Path, distance_miles: int = 30, category: str = "home-garden", headless: bool = True):
        # The browser opens on first use, so only the site being searched has a window open
        self._browser_args = dict(profile_dir=profile_dir, headless=headless, min_delay=10, max_delay=20)
        self._b = None
        self.debug_dir: Path | None = None   # set by the CLI; the first empty search saves a snapshot there
        self._snapshot_saved = False
        self.distance = distance_miles
        self.category = category
        self._consented = False

    def _consent(self) -> None:
        if not self._consented:
            self.b.click_if_present("#onetrust-reject-all-handler", "button:has-text('Reject all')",
                                    "button:has-text('Reject All')", "#onetrust-accept-btn-handler")
            self._consented = True

    def _challenged(self) -> bool:
        """Gumtree's bot protection serves an empty page whose script checks the browser, then reloads."""
        try:
            return bool(self.b.page.evaluate(
                "() => !!window.rbzns || (!!document.querySelector('script[src*=\"ac_v2\"]') && document.body.innerText.trim().length < 50)"))
        except Exception:
            return False

    def _get(self, url: str) -> None:
        self.b.goto(url, wait_selector="a[href*='/p/']")
        for wait_s in (25, 45):
            if not self._challenged():
                self.challenges = 0
                return
            # Give the check time to finish and reload the page; if it doesn't, rest and try once more
            try:
                self.b.page.wait_for_selector("a[href*='/p/']", timeout=wait_s * 1000)
                self.challenges = 0
                return
            except Exception:
                pass
            if wait_s == 25:
                import time
                time.sleep(30)
                self.b.goto(url, wait_selector="a[href*='/p/']")
        self.challenges = getattr(self, "challenges", 0) + 1
        if self.challenges >= 1:
            from .browser import BrowserGone
            raise BrowserGone("Gumtree's bot check didn't clear")

    def search(self, product: Product, query: str, area: Area) -> list[Listing]:
        self._get(search_url(query, area, self.distance, self.category, product))
        self._consent()
        self.b.scroll_until_stable("a[href*='/p/']", max_rounds=4)
        cards = self.b.cards("a[href*='/p/']")
        self.last_cards = cards
        self._maybe_snapshot(cards, query, area)
        if not cards:
            try:
                text = self.b.meta().get("text", "")[:3000]
            except Exception:
                text = ""
            if BLOCK.search(text):
                from .browser import BrowserGone
                raise BrowserGone("Gumtree is showing a robot check instead of results")
        return parse_cards(cards)

    def details(self, listing: Listing) -> Listing:
        if getattr(self, "gone", False):
            return listing
        self.b.goto(listing.url)
        self._consent()
        return parse_detail(listing, self.b.meta())

    def is_available(self, listing: Listing) -> bool | None:
        if getattr(self, "gone", False):
            return None
        status = self.b.goto(listing.url)
        if status in (404, 410):
            return False
        page = self.b.meta()
        if GONE.search(page.get("text", "")) or "/p/" not in page.get("url", ""):
            return False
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
