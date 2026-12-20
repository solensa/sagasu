"""The morning run: collect, match, clean up, enrich, report."""
from __future__ import annotations
import json

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from . import dedupe, extract, matcher, prefs
from . import photos as photos_mod
from . import taste as taste_mod
from .config import Area, Config, Product
from .db import DB
from .geo import Geocoder, haversine_km
from .models import Listing
from .retail import ClaudeLookup, compare

log = logging.getLogger(__name__)


# Facebook (logged out) also shows items that ship from anywhere in the UK, so a
# listing from it must have a location we can place inside one of your areas.
UNRESTRICTED_SOURCES = {"facebook"}


@dataclass
class RunStats:
    searched: dict[str, int] = field(default_factory=dict)      # source -> listings returned
    errors: dict[str, str] = field(default_factory=dict)        # source -> last error
    matched: int = 0
    new: int = 0
    price_drops: int = 0
    duplicates: int = 0
    sold: int = 0
    retail: int = 0
    claude_usd: float = 0.0


def searches(product: Product, max_queries: int) -> list[str]:
    """The plain searches for a product, then one per wanted word (up to 3), e.g. "oak ladder shelf"."""
    plain = product.queries[:max_queries]
    base = product.queries[0]
    extra = [f"{w} {base}" for w in product.search_words(3) if not matcher.has(w, matcher.norm(base))]
    return list(dict.fromkeys(plain + extra))


def nearest_area(l: Listing, cfg: Config) -> tuple[str, float] | None:
    if l.lat is None or l.lon is None:
        return None
    best = None
    p = cfg.product(l.product) if l.product else None
    for a in (cfg.areas_for(p) if p else cfg.areas):
        if a.lat is None or a.lon is None:
            continue
        d = haversine_km(a.lat, a.lon, l.lat, l.lon)
        if d <= a.radius_km and (best is None or d < best[1]):
            best = (a.name, d)
    return best


def collect(cfg: Config, adapters: list[Any], stats: RunStats) -> list[Listing]:
    """Run every search on every adapter. Failures in one search don't stop the rest."""
    found: dict[str, Listing] = {}
    for ad in adapters:
        n = 0
        total = sum(len(searches(p, ad.max_queries_per_product)) * len(cfg.areas_for(p)) for p in cfg.products)
        log.info("%s: starting %d searches", ad.name, total)
        done = 0
        by_area: dict[str, dict[str, set[str]]] = {}
        empty_run = 0           # empty searches in a row
        # Per area: [searches whose results matched another area's, searches, that area]. A few matches are
        # normal (rare items get padded with the same nationwide listings); most of them means the site
        # is ignoring the location
        same_as: dict[str, list] = {}
        for product in cfg.products:
            for query in searches(product, ad.max_queries_per_product):
                for area in cfg.areas_for(product):
                    if getattr(ad, "gone", False):
                        break
                    try:
                        results = ad.search(product, query, area)
                    except Exception as e:
                        log.warning("%s search failed (%s, %s): %s", ad.name, query, area.name, e)
                        stats.errors[ad.name] = str(e)[:300]
                        if type(e).__name__ == "BrowserGone":
                            log.warning("%s: skipping its remaining searches today", ad.name)
                            ad.gone = True
                        continue
                    log.info("%s: %r near %s: %d listings", ad.name, query, area.name, len(results))
                    ids = {l.id for l in results}
                    tally = same_as.setdefault(area.name, [0, 0, ""])
                    tally[1] += 1
                    for other_area, other_ids in by_area.get(query, {}).items():
                        if ids and len(ids & other_ids) > 0.8 * len(ids):
                            tally[0] += 1
                            tally[2] = other_area
                            break
                    by_area.setdefault(query, {})[area.name] = ids
                    done += 1
                    empty_run = 0 if results else empty_run + 1
                    if hasattr(ad, "_b") and empty_run >= 6 and n > 0:
                        # It worked earlier in the run and then stopped: almost always a robot check
                        log.warning("%s: 6 empty searches in a row after earlier results; it has probably started "
                                    "blocking us, so skipping the rest today (see ~/.sagasu/debug)", ad.name)
                        stats.errors.setdefault(ad.name, "stopped returning results partway through (probably a robot check)")
                        if hasattr(ad, "_maybe_snapshot"):
                            try:
                                ad._maybe_snapshot([], query, area, force=True)
                            except Exception:
                                pass
                        ad.gone = True
                    if hasattr(ad, "_b") and n + len(results) == 0 and done >= 3:
                        # Three empty searches in a row from the start: the site is blocking us or its
                        # page has changed. Skip the rest rather than spend minutes on it.
                        log.warning("%s: nothing found in the first 3 searches; skipping it today "
                                    "(see ~/.sagasu/debug for what the browser saw)", ad.name)
                        stats.errors.setdefault(ad.name, "no listings found in the first 3 searches")
                        ad.gone = True
                    for l in results:
                        l.product = l.product or product.name   # the search that found it, as a hint
                        l.area = l.area or area.name
                        found.setdefault(l.id, l)
                    n += len(results)
        for area_name, (same, total_n, other) in same_as.items():
            if total_n >= 3 and same > total_n / 2:
                log.warning("%s: results near %s were almost the same as near %s in %d of %d searches, so the site "
                            "may be ignoring the location", ad.name, area_name, other, same, total_n)
                stats.errors.setdefault(f"{ad.name} location", f"results near {area_name} look the same as near "
                                        f"{other}; check that area's {ad.name} setting in config.yaml")
        stats.searched[ad.name] = n
        if hasattr(ad, "_b"):
            ad.close()   # close this site's browser window; it reopens if details are needed later
        log.info("%s: %d results", ad.name, n)
    return list(found.values())


def collect_more(cfg: Config, adapters: list[Any], products: list[str], stats: RunStats) -> list[Listing]:
    """A deeper search (more scrolling / the next page) for the given items, where the site supports it."""
    found: dict[str, Listing] = {}
    wanted = [p for p in cfg.products if p.name in products]
    for ad in adapters:
        if not hasattr(ad, "search_more") or getattr(ad, "gone", False) or getattr(ad, "blocked", False):
            continue
        for product in wanted:
            for query in searches(product, ad.max_queries_per_product):
                for area in cfg.areas_for(product):
                    try:
                        results = ad.search_more(product, query, area)
                    except Exception as e:
                        log.warning("%s deeper search failed (%s, %s): %s", ad.name, query, area.name, e)
                        continue
                    for l in results:
                        l.product = l.product or product.name
                        l.area = l.area or area.name
                        found.setdefault(l.id, l)
        if hasattr(ad, "_b"):
            ad.close()
    return list(found.values())


def _hidden(db: DB, listing_id: str) -> bool:
    row = db.get(listing_id)
    return bool(row) and row["status"] in ("dismissed", "duplicate")


def match_and_place(cfg: Config, raw: list[Listing], geocoder: Geocoder | None) -> tuple[list[Listing], int]:
    """Keyword match (title first; descriptions come later for survivors), then distance."""
    # Match on keywords (title first; descriptions come later for survivors)
    candidates: list[Listing] = []
    left_out: dict[str, int] = {}
    for l in raw:
        m = matcher.best_product(l, cfg, hint=l.product)
        if m:
            l.product, l.score = m
            # Settings the site couldn't filter (or ignored), checked from what the search page shows
            ok, _, why = prefs.check(l, cfg.product(l.product))
            if not ok:
                for w in why:
                    left_out[w] = left_out.get(w, 0) + 1
                continue
            candidates.append(l)
    if left_out:
        log.info("left out by your search settings: %s", ", ".join(f"{n} {w}" for w, n in left_out.items()))

    # 3. Distance: geocode the town or postcode, keep only listings inside an area's radius
    kept: list[Listing] = []
    dropped_far = 0
    for l in candidates:
        if geocoder and (l.lat is None or l.lon is None):
            loc = geocoder.locate(postcode=l.postcode, place=l.location_text)
            if loc:
                l.lat, l.lon = loc
        near = nearest_area(l, cfg)
        if near:
            l.area, l.distance_km = near[0], round(near[1], 1)
            kept.append(l)
        elif l.lat is None and l.source not in UNRESTRICTED_SOURCES:
            # Unknown location: keep it (the site's own search was radius-limited) but flag the distance as unknown
            l.distance_km = None
            kept.append(l)
        else:
            dropped_far += 1
    return kept, dropped_far


def run(cfg: Config, db: DB, adapters: list[Any], geocoder: Geocoder | None,
        lookup: ClaudeLookup | None, max_details: int = 60,
        statuses: dict[str, str] | None = None, progress: Callable[[str], None] = log.info,
        photos: "photos_mod.Photos | None" = None) -> tuple[list[Listing], RunStats]:
    stats = RunStats()
    by_name = {a.name: a for a in adapters}
    run_started = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # 0. Shortlist / dismiss choices made on the phone since the last run
    for lid, st in (statuses or {}).items():
        if db.get(lid) and st in ("shortlisted", "dismissed", "reported"):
            db.set_status(lid, st)
    taste_mod.record(db, statuses or {})
    taste_labels = taste_mod.labels(db)

    # 1. Collect
    progress("Collecting listings")
    raw = collect(cfg, adapters, stats)

    # 2-3. Match on keywords and keep only listings inside an area
    kept, dropped_far = match_and_place(cfg, raw, geocoder)
    if dropped_far:
        log.info("dropped %d listings outside your areas or with no usable location", dropped_far)
    per_area: dict[str, int] = {}
    for l in kept:
        per_area[l.area or "unknown"] = per_area.get(l.area or "unknown", 0) + 1
    # 3b. Photo taste: fingerprint the finds, and dig deeper for items whose finds today look like poor matches
    if photos:
        try:
            photos.learn(taste_labels)
            photos.fingerprint(l for l in kept if not _hidden(db, l.id))
            min_good = int((cfg.raw.get("photos") or {}).get("min_good_matches", 5))
            poor = photos.poor_products([l for l in kept if not _hidden(db, l.id)], min_good)
            if poor:
                progress("Looking further for " + ", ".join(poor))
                seen = {l.id for l in raw}
                more = [l for l in collect_more(cfg, adapters, poor, stats) if l.id not in seen]
                extra, _ = match_and_place(cfg, more, geocoder)
                photos.fingerprint(extra)
                log.info("deeper search for %s: %d more listings, %d matched", ", ".join(poor), len(more), len(extra))
                kept += extra

        except Exception as e:
            log.warning("photo taste skipped today: %s", e)
            stats.errors["photos"] = str(e)[:300]
            photos = None

    log.info("matching listings by area: %s", ", ".join(f"{a} {n}" for a, n in sorted(per_area.items())) or "none")
    stats.matched = len(kept)

    # 4. Store, spot new listings and price drops; skip dismissed, sold and duplicates
    todays: list[Listing] = []
    for l in kept:
        site_drop = l.price_drop_from
        res = db.upsert(l)
        if res["status"] in ("dismissed", "duplicate"):
            continue
        l.price_drop_from = res["price_drop_from"] or (site_drop if res["new"] else None)
        if res["new"]:
            stats.new += 1
        if l.price_drop_from:
            stats.price_drops += 1
        if res["new"] or l.price_drop_from or res["status"] == "new":
            todays.append(l)

    # 5. Cross-site duplicates among today's items and recent ones
    dupes = dedupe.find_duplicates(todays)
    for dup_id, keep_id in dupes.items():
        db.set_status(dup_id, "duplicate", duplicate_of=keep_id)
    stats.duplicates = len(dupes)
    todays = [l for l in todays if l.id not in dupes]

    # 6. Details for the best new items: description, more photos, then dimensions, condition, brand, prices
    def appeal(l: Listing) -> float:
        """How well a find fits its product's settings (unknown size or condition sits lower), and how much
        it looks like the finds you've liked for that product."""
        p = cfg.product(l.product)
        a = prefs.check(l, p)[1] if p else 0.0
        if photos:
            a += photos.judge(l) or 0
        return a

    # Price drops first, then the finds most likely to appeal: they get the detail reads
    todays.sort(key=lambda l: (bool(l.price_drop_from), l.score + appeal(l)), reverse=True)
    progress(f"Reading details for up to {max_details} listings")
    fetched = 0
    survivors: list[Listing] = []
    for l in todays:
        ad = by_name.get(l.source)
        if ad and not l.detail_fetched and fetched < max_details:
            try:
                ad.details(l)
                fetched += 1
            except Exception as e:
                log.warning("details failed for %s: %s", l.id, e)
        # Re-check with the description: exclusions in the description now count
        m = matcher.best_product(l, cfg, hint=l.product)
        if not m:
            db.set_status(l.id, "dismissed")
            continue
        l.product, l.score = m
        text = l.title + "\n" + l.description
        l.dims = extract.dimensions(text)
        l.condition_issues = extract.condition_issues(text)
        ok, _, why = prefs.check(l, cfg.product(l.product))
        if not ok:
            # Fails a setting now the full ad is read (size, condition, an avoid word). Not dismissed, so a
            # change of settings can bring it back
            log.info("left out %s: %s", l.id, ", ".join(why))
            db.save(l)
            continue
        l.brand, l.brand_kind = extract.brand(text, cfg.brands)
        l.seller_stated = extract.seller_stated_price(text)
        if geocoder and l.postcode and l.distance_km is None:
            loc = geocoder.locate(postcode=l.postcode)
            if loc:
                l.lat, l.lon = loc
                near = nearest_area(l, cfg)
                if near:
                    l.area, l.distance_km = near[0], round(near[1], 1)
        if compare(l, cfg.retail, lookup):
            stats.retail += 1
        db.save(l)
        survivors.append(l)

    # 7. Shortlisted items: still available?
    progress("Checking shortlisted listings")
    for l in db.by_status("shortlisted"):
        ad = by_name.get(l.source)
        if not ad:
            continue
        try:
            ok = ad.is_available(l)
        except Exception as e:
            log.warning("availability check failed for %s: %s", l.id, e)
            ok = None
        if ok is False:
            db.set_status(l.id, "sold")
            stats.sold += 1

    # 8. Rank for the report: price drops and retail savings get a lift
    def rank(l: Listing) -> float:
        s = l.score
        if l.price_drop_from:
            s += 4
        if l.retail and l.retail.get("saving_pct"):
            s += min(l.retail["saving_pct"] / 10, 6)
        if l.distance_km is not None:
            s -= l.distance_km / 15
        s += min(len(l.images), 4) * 0.5
        return s + appeal(l)

    survivors.sort(key=rank, reverse=True)
    if lookup is not None:
        stats.claude_usd = lookup.spent_usd
    db.commit()
    log.info("run finished: %s", stats)
    return pick_for_report(survivors, cfg, int(cfg.report.get("max_listings", 30))), stats


def pick_for_report(ranked: list[Listing], cfg: Config, limit: int) -> list[Listing]:
    """Best listings first, but give every area and every site a fair share, so one busy area or a site
    that returns lots (eBay) can't crowd the others out."""
    if len(ranked) <= limit or not cfg.areas:
        return ranked[:limit]
    picked: list[Listing] = []
    ids: set[str] = set()

    def reserve(group: list[Listing], n: int) -> None:
        for l in group:
            if n <= 0 or len(picked) >= limit:
                return
            if l.id not in ids:
                picked.append(l)
                ids.add(l.id)
                n -= 1

    sources = list(dict.fromkeys(l.source for l in ranked))
    for src in sources:
        reserve([l for l in ranked if l.source == src], max(1, limit // (3 * len(sources))))
    for area in cfg.areas:
        reserve([l for l in ranked if l.area == area.name], max(1, limit // (3 * len(cfg.areas))))
    picked += [l for l in ranked if l.id not in ids][: limit - len(picked)]
    order = {l.id: i for i, l in enumerate(ranked)}
    return sorted(picked, key=lambda l: order[l.id])


def report_payload(db: DB, cfg: Config, todays: list[Listing], stats: RunStats, date: str,
                   seen_since: str | None = None, max_earlier: int = 60,
                   photos: "photos_mod.Photos | None" = None) -> dict[str, Any]:
    """Everything the phone page needs, as JSON."""
    shortlisted = db.by_status("shortlisted")
    # Finds from earlier days that this run saw again, so they are still listed
    earlier: list[Listing] = []
    if seen_since:
        today_ids = {l.id for l in todays}
        areas = {a.name for a in cfg.areas}
        for row in db.active_since(seen_since):
            if row["status"] != "reported" or row["id"] in today_ids:
                continue
            l = Listing.from_dict(json.loads(row["data"]))
            if l.area in areas:
                earlier.append(l)
        # Settings the finds still fit (they may have changed since), nearest first, nudged by photo taste
        def still_fits(l: Listing) -> bool:
            p = cfg.product(l.product)
            return p is not None and prefs.check(l, p)[0]
        earlier = [l for l in earlier if still_fits(l)]
        earlier.sort(key=lambda l: (l.distance_km is None,
                                    (l.distance_km or 0) / 15 - ((photos.judge(l) if photos else None) or 0)))
        earlier = pick_for_report(earlier, cfg, max_earlier)
    # Only shortlisted listings are ever marked sold, so these are former shortlist items
    sold = db.by_status("sold")[-10:]

    def card(l: Listing, status: str) -> dict[str, Any]:
        d = l.to_dict()
        d["status"] = status
        d.pop("description", None)
        return d

    return {
        "date": date,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {"new": stats.new, "price_drops": stats.price_drops, "retail": stats.retail,
                    "shown": len(todays), "searched": stats.searched, "errors": stats.errors},
        "today": [card(l, "new") for l in todays],
        "earlier": [card(l, "reported") for l in earlier],
        "shortlist": [card(l, "shortlisted") for l in shortlisted] + [card(l, "sold") for l in sold],
        "taste": {"photos": photos_mod.stats_for(photos)},
        "suggestions": prefs.suggestions(cfg, prefs.swiped_by_product(db, taste_mod.labels(db))),
        "searches": {
            "products": [product_settings(p) for p in cfg.products],
            "areas": [{"name": a.name, "radius_km": a.radius_km} for a in cfg.areas],
        },
    }


def product_settings(p: Product) -> dict[str, Any]:
    """A product's settings for the Searches screen."""
    from .config import NUMBER_FIELDS, WORD_FIELDS
    d: dict[str, Any] = {"name": p.name, "queries": p.queries, "condition": p.condition, "areas": p.areas}
    d.update({k: getattr(p, k) for k in NUMBER_FIELDS})
    d.update({k: getattr(p, k) for k in WORD_FIELDS})
    return d
