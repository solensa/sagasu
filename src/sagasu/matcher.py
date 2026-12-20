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


_NOT = re.compile(r"(?:\bno|\bnot|\bnon|\bwithout|\bisn't|\baren't|\bnever|\bfree from|\bfree of|\brather than|\binstead of)"
                  r"[ \-]+(?:[a-z]+ ){0,2}$")


def mentions(term: str, text_n: str) -> bool:
    """Like has(), but "solid oak, not MDF" doesn't count as mentioning MDF."""
    t = norm(term).strip()
    if not t:
        return False
    for m in re.finditer(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", text_n):
        if not _NOT.search(text_n[max(0, m.start() - 30):m.start()]):
            return True
    return False


def avoided(listing: Listing, product: Product) -> str:
    """The first of the product's avoid words that the ad mentions, if any."""
    all_n = norm(listing.title + " " + listing.description)
    return next((w for w in product.avoided if mentions(w, all_n)), "")


def score(listing: Listing, product: Product, global_exclude: list[str]) -> float | None:
    """Return a score (higher is better) or None if the listing doesn't fit."""
    title_n = norm(listing.title)
    all_n = norm(listing.title + " " + listing.description)
    if any(has(x, all_n) for x in product.exclude + global_exclude):
        return None
    if any(mentions(x, all_n) for x in product.avoided):
        return None
    must_title = [m for m in product.must if has(m, title_n)]
    must_any = must_title or [m for m in product.must if has(m, all_n)]
    if not must_any:
        return None
    s = 10.0 if must_title else 4.0
    seen = set()
    for w in product.wanted:            # words you typed in as wanted count for more
        if mentions(w, title_n):
            s += 4
        elif mentions(w, all_n):
            s += 2
        seen.add(norm(w).replace("-", " ").strip())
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
