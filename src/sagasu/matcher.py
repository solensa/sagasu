"""Keyword matching: decides whether a listing fits a product, and how well."""
from __future__ import annotations

import re

from .config import Config, Product
from .models import Listing


def norm(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9&'.\- ]+", " ", text)
    return " " + re.sub(r"\s+", " ", text).strip() + " "


def has(term: str, text_n: str) -> bool:
    """Whole-word(ish) match of a term in normalised text."""
    t = norm(term).strip()
    if not t:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", text_n) is not None


def score(listing: Listing, product: Product, global_exclude: list[str]) -> float | None:
    """Return a score (higher is better) or None if the listing doesn't fit."""
    title_n = norm(listing.title)
    all_n = norm(listing.title + " " + listing.description)
    if any(has(x, all_n) for x in product.exclude + global_exclude):
        return None
    must_title = [m for m in product.must if has(m, title_n)]
    must_any = must_title or [m for m in product.must if has(m, all_n)]
    if not must_any:
        return None
    s = 10.0 if must_title else 4.0
    seen = set()
    for p in product.prefer:
        key = norm(p).replace("-", " ").strip()
        if key in seen:
            continue
        if has(p, title_n):
            s += 3
            seen.add(key)
        elif has(p, all_n):
            s += 1
            seen.add(key)
    if listing.images:
        s += 1
    return s


def best_product(listing: Listing, cfg: Config, hint: str | None = None) -> tuple[str, float] | None:
    """Pick the product a listing fits best. The search that found it gets a small tie-break."""
    best: tuple[str, float] | None = None
    for p in cfg.products:
        s = score(listing, p, cfg.global_exclude)
        if s is None:
            continue
        if hint and p.name == hint:
            s += 0.5
        if best is None or s > best[1]:
            best = (p.name, s)
    return best
