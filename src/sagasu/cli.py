"""Command line: `sagasu run`, `sagasu facebook-login`, `sagasu demo`."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from . import config as config_mod
from .db import DB
from .geo import Geocoder
from .pipeline import report_payload, run
from .publish import Worker, notify, usage_summary, write_local

HOME = Path(os.environ.get("SAGASU_HOME", Path.home() / ".sagasu"))
log = logging.getLogger("sagasu")


def build_adapters(cfg: config_mod.Config, headless: bool, fb_profile: str = "public",
                   errors: dict[str, str] | None = None) -> list:
    """Start each enabled marketplace. One that fails to start is skipped and reported, not fatal."""
    adapters = []
    src = cfg.sources

    def start(name: str, make) -> None:
        try:
            adapters.append(make())
        except Exception as e:
            log.error("%s couldn't start: %s", name, e)
            if errors is not None:
                errors[name] = f"couldn't start: {str(e)[:200]}"

    if src.get("ebay", {}).get("enabled", True):
        cid, secret = os.environ.get("EBAY_CLIENT_ID"), os.environ.get("EBAY_CLIENT_SECRET")
        if cid and secret:
            from .adapters.ebay import EbayAdapter
            start("ebay", lambda: EbayAdapter(cid, secret, str(src.get("ebay", {}).get("category_ids", "3197"))))
        else:
            log.warning("eBay skipped: set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET in .env")
    if src.get("gumtree", {}).get("enabled", True):
        from .adapters.gumtree import GumtreeAdapter
        g = src.get("gumtree", {})
        start("gumtree", lambda: GumtreeAdapter(HOME / "profiles" / "public", int(g.get("distance_miles", 30)),
                                                g.get("category", "home-garden"), headless=headless))
    if src.get("facebook", {}).get("enabled", True):
        from .adapters.facebook import FacebookAdapter
        f = src.get("facebook", {})
        start("facebook", lambda: FacebookAdapter(HOME / "profiles" / f"facebook-{fb_profile}",
                                                  int(f.get("radius_km", 50)), headless=headless))
    for a in adapters:
        if hasattr(a, "debug_dir"):
            a.debug_dir = HOME / "debug"
    return adapters


def cmd_run(args: argparse.Namespace) -> int:
    cfg = config_mod.load(args.config)
    tz = ZoneInfo(cfg.report.get("timezone", "Europe/London"))
    today = datetime.now(tz).strftime("%Y-%m-%d")
    HOME.mkdir(parents=True, exist_ok=True)
    db = DB(HOME / "sagasu.db")

    worker = None
    statuses = None
    if os.environ.get("SAGASU_WORKER_URL") and os.environ.get("SAGASU_TOKEN"):
        worker = Worker(os.environ["SAGASU_WORKER_URL"], os.environ["SAGASU_TOKEN"])
        try:
            remote = worker.sync()
            cfg = config_mod.merge_remote(cfg, remote.get("searches"))
            statuses = remote.get("statuses")
        except Exception as e:
            log.warning("couldn't read changes from the phone: %s", e)

    lookup = None
    if cfg.retail.get("claude_lookup", {}).get("enabled") and not args.no_claude:
        try:
            from .retail import ClaudeLookup
            c = cfg.retail["claude_lookup"]
            lookup = ClaudeLookup(db, c.get("model", "claude-opus-5-5"), int(c.get("max_lookups_per_run", 8)))
        except Exception as e:
            log.warning("retail lookups off: %s", e)

    # Fill in coordinates for areas added on the phone
    geocoder = Geocoder(db)
    for a in cfg.areas:
        if a.lat is None:
            loc = geocoder.locate(postcode=a.postcode, place=a.name)
            if loc:
                a.lat, a.lon = loc

    start_errors: dict[str, str] = {}
    adapters = build_adapters(cfg, headless=not args.show_browser, errors=start_errors)
    photos = None
    try:
        seen_since = datetime.now(timezone.utc).isoformat(timespec="seconds")
        from .photos import setup as photos_setup
        photos = photos_setup(cfg, db, HOME)
        todays, stats = run(cfg, db, adapters, geocoder, lookup, statuses=statuses, photos=photos)
        stats.errors.update(start_errors)
        fb = cfg.sources.get("facebook", {})
        fb_count = stats.searched.get("facebook", 0)
        if (fb.get("enabled", True) and fb.get("use_login_fallback")
                and fb_count < int(fb.get("min_results_logged_out", 5))
                and (HOME / "profiles" / "facebook-account").exists()):
            log.info("Facebook logged out returned %d; retrying with your saved login", fb_count)
            for a in adapters:
                if a.name == "facebook":
                    a.close()
            fb_cfg = config_mod.from_raw(cfg.raw)
            fb_cfg.products, fb_cfg.areas = cfg.products, cfg.areas
            fb_cfg.raw["sources"] = {"facebook": dict(fb, enabled=True), "ebay": {"enabled": False},
                                     "gumtree": {"enabled": False}}
            fb_adapters = build_adapters(fb_cfg, headless=not args.show_browser, fb_profile="account")
            adapters = [a for a in adapters if a.name != "facebook"] + fb_adapters
            more, stats2 = run(fb_cfg, db, fb_adapters, geocoder, lookup, photos=photos)
            stats.searched["facebook (signed in)"] = stats2.searched.get("facebook", 0)
            stats.new += stats2.new
            stats.price_drops += stats2.price_drops
            stats.retail += stats2.retail
            seen = {l.id for l in todays}
            todays = (todays + [l for l in more if l.id not in seen])[: int(cfg.report.get("max_listings", 30))]
    finally:
        for a in adapters:
            try:
                a.close()
            except Exception:
                pass

    # Claude price-check spend: today's run and the month so far
    spent = lookup.spent_usd if lookup else 0.0
    month_key = f"claude_spend:{today[:7]}"
    month = (db.kv_get(month_key) or (0.0, ""))[0] + spent
    db.kv_put(month_key, month)
    claude = {"today": spent, "month": month}

    payload = report_payload(db, cfg, todays, stats, today, seen_since=seen_since, photos=photos)
    payload["usage"] = usage_summary(None, claude)
    db.mark_reported([l.id for l in todays], today)
    db.commit()

    link = ""
    if worker:
        try:
            store = worker.usage().get("photo_store", "r2")
            worker.upload_photos(payload, store)
            try:
                payload["usage"] = usage_summary(worker.usage(), claude)
            except Exception as e:
                log.warning("couldn't read storage usage: %s", e)
            worker.ingest(payload)
            link = os.environ["SAGASU_WORKER_URL"].rstrip("/") + "/"
        except Exception as e:
            log.error("publishing to the Worker failed: %s", e)
    local = write_local(payload, HOME / "reports")
    log.info("local report: %s", local)
    link = link or str(local)
    for w in payload["usage"]["warnings"]:
        log.warning("usage: %s", w)

    topic = os.environ.get("NTFY_TOPIC")
    if topic and not args.no_notify:
        at = cfg.report.get("notify_at")
        if at and not args.now:
            h, m = map(int, at.split(":"))
            target = datetime.now(tz).replace(hour=h, minute=m, second=0, microsecond=0)
            wait = (target - datetime.now(tz)).total_seconds()
            if 0 < wait < 3 * 3600:
                log.info("waiting %.0f s to send the alert at %s", wait, at)
                time.sleep(wait)
        try:
            notify(topic, payload, link)
        except Exception as e:
            log.error("alert failed: %s", e)
    print(f"\n{len(todays)} listings in today's report.")
    for name in sorted(set(stats.searched) | set(stats.errors)):
        err = stats.errors.get(name)
        line = f"  {name}: {stats.searched.get(name, 0)} results"
        print(line + (f"  (error: {err.splitlines()[0][:120]})" if err else ""))
    return 0


def cmd_facebook_login(args: argparse.Namespace) -> int:
    """Open a browser window so you can sign in to Facebook once; the login is kept for fallback runs.

    On a Mac this opens your normal Google Chrome (not one controlled by Sagasu) with Sagasu's own profile,
    because Facebook's sign-in puzzle won't respond in a browser that a program is driving.
    """
    import subprocess
    profile = HOME / "profiles" / "facebook-account"
    profile.mkdir(parents=True, exist_ok=True)
    chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if sys.platform == "darwin" and Path(chrome).exists():
        proc = subprocess.Popen([chrome, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                                 "--new-window", "https://www.facebook.com/marketplace/"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        input("A separate Chrome window opened. Sign in to Facebook there (puzzles and codes work as normal),\n"
              "then quit that window (Cmd+Q while it's in front) and press Enter here... ")
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    else:
        from .adapters.browser import Browser
        b = Browser(profile, headless=False)
        b.page.goto("https://www.facebook.com/marketplace/")
        input("Sign in to Facebook in the window that opened, then press Enter here to save the login... ")
        b.close()
    print("Saved. Sagasu will use this login only when the logged-out search returns too few listings.")
    return 0


def cmd_debug(args: argparse.Namespace) -> int:
    """Run one search on one site in a visible browser and save what it saw."""
    cfg = config_mod.load(args.config)
    product = (args.product and cfg.product(args.product)) or cfg.products[0]
    area = next((a for a in cfg.areas if a.name.lower() == (args.area or "").lower()), cfg.areas[0])
    query = args.query or product.queries[0]
    if args.site == "gumtree":
        from .adapters.gumtree import GumtreeAdapter
        ad = GumtreeAdapter(HOME / "profiles" / "public", headless=args.headless)
    else:
        from .adapters.facebook import FacebookAdapter
        ad = FacebookAdapter(HOME / "profiles" / "facebook-public", headless=args.headless)
    ad.debug_dir = HOME / "debug"
    print(f"Searching {args.site} for {query!r} near {area.name}...")
    results, error = [], None
    try:
        results = ad.search(product, query, area)
    except Exception as e:
        error = e
    try:
        if results or error or not ad._snapshot_saved:
            ad._maybe_snapshot([], query, area, force=True)   # uses the cards the search saw
    except Exception as e:
        print(f"Couldn't save a snapshot: {e}")
    folder = (sorted((HOME / "debug").glob(f"{args.site}-*")) or [None])[-1]
    ad.close()
    if error:
        print(f"The search failed: {str(error).splitlines()[0]}")
    print(f"Found {len(results)} listings.")
    for l in results[:5]:
        print(f"  £{l.price}  {l.title}  ({l.location_text})")
    print(f"\nSaved a screenshot, the page's HTML and notes to:\n  {folder}\n"
          "If something looks wrong, send the screenshot.png and info.json from that folder.")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """Write a report from sample data, to check the page on your phone without searching."""
    from .demo import demo_payload
    path = write_local(demo_payload(), HOME / "reports")
    print(path)
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv(Path.cwd() / ".env")
    load_dotenv(HOME / ".env")
    p = argparse.ArgumentParser(prog="sagasu")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="search, build and send today's report")
    r.add_argument("--config", default=os.environ.get("SAGASU_CONFIG", "config.yaml"))
    r.add_argument("--show-browser", action="store_true", help="show the browser window while searching")
    r.add_argument("--now", action="store_true", help="send the alert straight away")
    r.add_argument("--no-notify", action="store_true")
    r.add_argument("--no-claude", action="store_true", help="skip paid retail-price lookups")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("facebook-login", help="save a Facebook login for the fallback").set_defaults(fn=cmd_facebook_login)
    sub.add_parser("demo", help="write a sample report").set_defaults(fn=cmd_demo)
    d = sub.add_parser("debug", help="run one search on one site and save what the browser saw")
    d.add_argument("site", choices=["gumtree", "facebook"])
    d.add_argument("--query")
    d.add_argument("--product")
    d.add_argument("--area")
    d.add_argument("--config", default=os.environ.get("SAGASU_CONFIG", "config.yaml"))
    d.add_argument("--headless", action="store_true", help="no visible window")
    d.set_defaults(fn=cmd_debug)
    args = p.parse_args(argv)
    HOME.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(sys.stderr), logging.FileHandler(HOME / "sagasu.log")])
    if not args.verbose:
        for noisy in ("httpx", "httpcore", "anthropic"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
