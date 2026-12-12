"""Compare asking prices with current retail prices.

Order of preference:
1. Your own price table in config.yaml (free, exact).
2. A Claude lookup with web search, for listings that name a current brand
   (pennies per listing; cached for 30 days; capped per run).
3. A price the seller states ("RRP £250", "paid £180"), shown as "seller says".
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import DB
from .matcher import has, norm
from .models import Listing

log = logging.getLogger(__name__)
CACHE_DAYS = 30
# List prices used to estimate spend (USD). Claude Opus 5.5: $4 / $20 per million tokens; web search $10 per 1,000.
PRICE_IN, PRICE_OUT, PRICE_SEARCH = 4 / 1e6, 20 / 1e6, 10 / 1e3


def cost_of(usage: Any) -> float:
    if usage is None:
        return 0.0
    g = lambda k: getattr(usage, k, 0) or 0
    tokens_in = g("input_tokens") + g("cache_creation_input_tokens") + g("cache_read_input_tokens")
    searches = getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0
    return tokens_in * PRICE_IN + g("output_tokens") * PRICE_OUT + searches * PRICE_SEARCH

SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "product_name": {"type": "string"},
        "retailer": {"type": "string"},
        "price_gbp": {"type": "number"},
        "url": {"type": "string"},
        "match": {"type": "string", "enum": ["exact", "equivalent", "none"]},
    },
    "required": ["found", "product_name", "retailer", "price_gbp", "url", "match"],
    "additionalProperties": False,
}

PROMPT = """A second-hand listing on a UK marketplace reads:

Title: {title}
Brand: {brand}
Description: {desc}

Find the current new retail price in the UK for this exact product (same brand, model, size and finish), \
from the brand's own website or a major UK retailer. If the exact product is discontinued, give the closest \
current equivalent from the same brand and set match to "equivalent". If you can't identify the product with \
confidence, set found to false, match to "none", price_gbp to 0 and the strings to "".
Give the price in pounds as a number."""


def from_table(listing: Listing, table: list[dict[str, Any]]) -> dict[str, Any] | None:
    text = norm(listing.title + " " + listing.description)
    for row in table:
        if row.get("brand") and not has(row["brand"], text):
            continue
        if all(has(w, text) for w in row.get("match", [])):
            return {"price": float(row["price"]), "name": row.get("name", ""), "url": row.get("url", ""),
                    "retailer": row.get("brand", ""), "kind": "table", "match": "exact"}
    return None


def cache_key(listing: Listing) -> str:
    words = re.findall(r"[a-z0-9]+", listing.title.lower())
    return "retail:" + listing.brand.lower() + ":" + " ".join(sorted(set(words)))[:200]


class ClaudeLookup:
    def __init__(self, db: DB, model: str = "claude-opus-5-5", max_lookups: int = 8):
        import anthropic
        self.client = anthropic.Anthropic()
        self.db, self.model, self.remaining = db, model, max_lookups
        self.spent_usd = 0.0
        self.lookups = 0

    def lookup(self, listing: Listing) -> dict[str, Any] | None:
        key = cache_key(listing)
        hit = self.db.kv_get(key)
        if hit:
            val, at = hit
            if datetime.fromisoformat(at) > datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS):
                return val
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        self.lookups += 1
        try:
            result = self._ask(listing)
        except Exception as e:  # network, auth, refusal: skip, don't fail the run
            if "authentication" in str(e).lower() or type(e).__name__ in ("AuthenticationError", "PermissionDeniedError"):
                log.info("Retail price lookups are off: no Claude API key or sign-in found "
                         "(set ANTHROPIC_API_KEY in .env, or run `ant auth login`).")
                self.remaining = 0
                self.lookups -= 1
            else:
                log.warning("retail lookup failed for %s: %s", listing.id, e)
            return None
        self.db.kv_put(key, result)
        return result

    def _ask(self, listing: Listing) -> dict[str, Any] | None:
        messages: list[dict[str, Any]] = [{"role": "user", "content": PROMPT.format(
            title=listing.title, brand=listing.brand, desc=listing.description[:1500] or "(none)")}]
        for _ in range(4):
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
                tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": 3,
                        "user_location": {"type": "approximate", "country": "GB"}}],
                messages=messages,
            )
            self.spent_usd += cost_of(getattr(resp, "usage", None))
            if resp.stop_reason == "pause_turn":
                messages = messages + [{"role": "assistant", "content": resp.content}]
                continue
            if resp.stop_reason == "refusal":
                return None
            text = next((b.text for b in resp.content if b.type == "text"), "")
            d = json.loads(text)
            if not d.get("found") or d.get("match") == "none" or not d.get("price_gbp"):
                return None
            return {"price": float(d["price_gbp"]), "name": d["product_name"], "url": d["url"],
                    "retailer": d["retailer"], "kind": "lookup", "match": d["match"]}
        return None


def compare(listing: Listing, retail_cfg: dict[str, Any], lookup: ClaudeLookup | None) -> dict[str, Any] | None:
    """Fill listing.retail with {price, name, url, retailer, kind, match, saving, saving_pct} when possible."""
    r = from_table(listing, retail_cfg.get("table", []))
    if r is None and lookup is not None and listing.brand and listing.brand_kind == "current":
        r = lookup.lookup(listing)
    if r is None and listing.seller_stated:
        r = {"price": listing.seller_stated, "name": "", "url": "", "retailer": "", "kind": "seller", "match": "seller"}
    if r and listing.price is not None and r["price"] > listing.price:
        r = dict(r)
        r["saving"] = round(r["price"] - listing.price)
        r["saving_pct"] = round(100 * (r["price"] - listing.price) / r["price"])
    elif r:
        r = dict(r, saving=None, saving_pct=None)
    listing.retail = r
    return r
