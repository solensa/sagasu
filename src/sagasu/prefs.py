"""Per-product settings checked from the ad, and suggestions for them from your swipes.

Price, condition and wanted words go into each site's own search (see the adapters). What a
site can't filter is checked here from the ad: size always, condition on Gumtree and for
"like new" on eBay. Ads that clearly fail are left out; ads that don't say are kept, lower down.
"""
from __future__ import annotations

import math
from typing import Any

from . import extract
from .config import Config, Product
from .matcher import mentions, norm
from .models import Listing


def check(l: Listing, p: Product) -> tuple[bool, float, list[str]]:
    """(keep, ranking nudge, reasons it was left out) for a find against its product's settings."""
    text = l.title + "\n" + l.description
    why: list[str] = []
    nudge = 0.0
    if l.price is not None:
        if p.max_price and l.price > p.max_price:
            why.append("over your max price")
        if p.min_price and 0 < l.price < p.min_price:
            why.append("under your min price")
    grade = extract.condition_grade(text, l.condition_label, l.condition_issues if l.detail_fetched else None)
    fit = extract.fits_condition(p.condition, grade)
    if fit is False:
        why.append("condition")
    elif fit is None:
        nudge -= 1.5                     # doesn't say: kept, lower down
    if grade == "like_new" and p.condition != "any":
        nudge += 1.5
    if p.max_height or p.min_width or p.max_width:
        size = extract.size_cm(text)
        h, w = size.get("H"), size.get("W")
        if h is not None and p.max_height and h > p.max_height * 1.05:
            why.append("too tall")
        if w is not None and p.max_width and w > p.max_width * 1.05:
            why.append("too wide")
        if w is not None and p.min_width and w < p.min_width * 0.95:
            why.append("too narrow")
        if (p.max_height and h is None) or ((p.min_width or p.max_width) and w is None):
            nudge -= 2.0                 # no measurements: kept, lower down
    return not why, nudge, why


# ---- suggestions from your swipes -------------------------------------------------------------

MIN_SWIPES = 20       # likes plus nopes for a product before it suggests anything
MIN_EACH = 3          # and at least this many of each

# Words Sagasu looks out for when suggesting; you never pick from these, you only see a suggestion
# when your likes and nopes clearly split on one of them.
MATERIALS = ["oak", "teak", "walnut", "beech", "pine", "birch", "plywood", "bamboo", "rattan", "cane", "wicker",
             "metal", "steel", "chrome", "brass", "glass", "marble", "mdf", "chipboard", "veneer", "laminate",
             "painted", "white", "black", "solid wood", "reclaimed"]
STYLES = ["mid-century", "mid century", "retro", "vintage", "danish", "scandi", "scandinavian", "minimal", "modern",
          "industrial", "rustic", "farmhouse", "shabby chic", "art deco", "antique", "victorian", "japandi"]


def _round_up(x: float, step: int = 5) -> int:
    return int(math.ceil(x / step) * step)


def suggestions(cfg: Config, swiped: dict[str, list[tuple[Listing, bool]]]) -> dict[str, list[dict[str, Any]]]:
    """Per product: [{text, button, field, value}] where value is what to set (a word is added to its list)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for p in cfg.products:
        rows = swiped.get(p.name, [])
        likes = [l for l, liked in rows if liked]
        nopes = [l for l, liked in rows if not liked]
        if len(rows) < MIN_SWIPES or len(likes) < MIN_EACH or len(nopes) < MIN_EACH:
            continue
        sug: list[dict[str, Any]] = []
        noun = p.name.lower()

        # Price: every like under a line that a good share of nopes are over
        lp = [l.price for l in likes if l.price]
        np_ = [l.price for l in nopes if l.price]
        if len(lp) >= MIN_EACH and np_:
            top = _round_up(max(lp))
            over = sum(1 for x in np_ if x > top)
            if over >= max(3, len(np_) // 4) and (not p.max_price or top < p.max_price):
                sug.append({"text": f"Every {noun} you liked was £{top} or less, and you noped {over} that cost more",
                            "button": f"Set max £{top}", "field": "max_price", "value": top})

        # Height: the same idea, from ads that give it
        lh = [extract.size_cm(l.title + " " + l.description).get("H") for l in likes]
        nh = [extract.size_cm(l.title + " " + l.description).get("H") for l in nopes]
        lh, nh = [x for x in lh if x], [x for x in nh if x]
        if len(lh) >= MIN_EACH and nh:
            top = _round_up(max(lh))
            over = sum(1 for x in nh if x > top)
            if over >= 3 and (not p.max_height or top < p.max_height):
                sug.append({"text": f"Every {noun} you liked that gave a height was {top} cm or less",
                            "button": f"Max height {top} cm", "field": "max_height", "value": top})

        # Condition: you only ever liked ones in like-new condition
        if p.condition != "like_new":
            grades = [extract.condition_grade(l.title + " " + l.description, l.condition_label) for l in likes]
            known = [g for g in grades if g]
            if len(known) >= MIN_EACH and all(g == "like_new" for g in known):
                sug.append({"text": f"Every {noun} you liked that said its condition was like new",
                            "button": "Like new only", "field": "condition", "value": "like_new"})

        # Materials and styles: liked often and never noped, or noped often and never liked
        have = {w.lower() for w in p.want_material + p.avoid_material + p.want_style + p.avoid_style}
        for words, kind in ((MATERIALS, "material"), (STYLES, "style")):
            for w in words:
                if w in have or w.replace("-", " ") in have or w.replace(" ", "-") in have:
                    continue
                lc = sum(1 for l in likes if mentions(w, norm(l.title + " " + l.description)))
                nc = sum(1 for l in nopes if mentions(w, norm(l.title + " " + l.description)))
                if lc >= 3 and lc >= 0.4 * len(likes) and nc <= 0.1 * len(nopes):
                    sug.append({"text": f"You liked {lc} {w} ones and noped {nc or 'none'}",
                                "button": f"Want {w}", "field": f"want_{kind}", "value": w})
                elif nc >= 4 and lc == 0:
                    sug.append({"text": f"You noped all {nc} {w} ones",
                                "button": f"Avoid {w}", "field": f"avoid_{kind}", "value": w})
        if sug:
            out[p.name] = sug[:4]
    return out


def swiped_by_product(db, labels: dict[str, str]) -> dict[str, list[tuple[Listing, bool]]]:
    out: dict[str, list[tuple[Listing, bool]]] = {}
    for lid, lab in labels.items():
        l = db.listing(lid)
        if l and l.product:
            out.setdefault(l.product, []).append((l, lab == "like"))
    return out
