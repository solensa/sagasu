"""Adapter parsing and a full pipeline run with fake marketplaces.

The card and API shapes here are written to match each site as documented or
as last seen; they are not captured from the live sites, which this test
environment can't reach. Re-check them on the first real run.
"""
import json
from pathlib import Path

import httpx

from sagasu import config as config_mod
from sagasu.adapters import ebay, facebook, gumtree
from sagasu.db import DB
from sagasu.models import Listing
from sagasu.pipeline import report_payload, run
from sagasu.publish import write_local

ROOT = Path(__file__).resolve().parents[1]


def test_facebook_cards():
    cards = [
        {"href": "https://www.facebook.com/marketplace/item/123456789/?ref=search", "imgs": ["https://scontent.x/1.jpg"],
         "text": "£80\n£110\nMid century teak console table\nBrockenhurst, United Kingdom"},
        {"href": "https://www.facebook.com/marketplace/item/222/", "imgs": [], "text": "Free\nOak ladder shelf\nLondon, United Kingdom"},
        {"href": "https://www.facebook.com/groups/1", "text": "not a listing"},
    ]
    out = facebook.parse_cards(cards)
    assert [l.source_id for l in out] == ["123456789", "222"]
    a, b = out
    assert a.price == 80 and a.price_drop_from == 110 and a.location_text == "Brockenhurst, United Kingdom"
    assert a.url == "https://www.facebook.com/marketplace/item/123456789/"
    assert b.price == 0 and b.title == "Oak ladder shelf"


def test_facebook_detail():
    l = Listing("facebook", "1", "u", "Teak side table", 40)
    page = {"meta": {"og:description": "short"}, "text":
            "Teak side table\n£40\nListed 2 hours ago in Lymington, United Kingdom\nDetails\nCondition\nUsed - good\n"
            "Seller's description\nLovely G Plan side table. H50 x W45 x D40cm. Small scratch on top.\nSee less\n"}
    facebook.parse_detail(l, page)
    assert "G Plan" in l.description and l.location_text == "Lymington, United Kingdom"
    assert l.condition_label == "Used - good"


def test_gumtree_cards_and_detail():
    cards = [{"href": "/p/tables/mid-century-teak-side-table/1490001234", "imgs": ["https://img.gumtree.com/a.jpg"],
              "title": "Mid century teak side table", "price": "£35", "location": "Cherry Hinton, Cambridgeshire", "text": ""},
             {"href": "/p/sofas/x/1490009999", "imgs": [], "title": "", "price": "", "location": "",
              "text": "2 days ago\nOak ladder shelf\nSouthampton, Hampshire\n£20"}]
    out = gumtree.parse_cards(cards)
    assert out[0].source_id == "1490001234" and out[0].price == 35
    assert out[0].url == "https://www.gumtree.com/p/tables/mid-century-teak-side-table/1490001234"
    assert out[1].title == "Oak ladder shelf" and out[1].location_text == "Southampton, Hampshire" and out[1].price == 20
    ld = json.dumps({"@type": "Product", "description": "RRP £250. Height 50cm, width 40cm",
                     "image": ["https://i/1.jpg", "https://i/2.jpg"], "offers": {"price": "35"}})
    gumtree.parse_detail(out[0], {"meta": {}, "ld": [ld]})
    assert out[0].images == ["https://i/1.jpg", "https://i/2.jpg"] and "RRP" in out[0].description


def test_gumtree_real_card_shape_and_nearby_results():
    # Shape taken from a real Gumtree results page (December 2026)
    card = {"href": "https://www.gumtree.com/p/other-wardrobes-shelving-storage/3-tier-ladder-shelf/1804308775",
            "text": "1/4\n3-Tier Ladder Shelf\nCollection only\nA 3-tier ladder shelf\nSouthville, Bristol\n£\n16",
            "imgs": ["https://img.gumtree.com/abc/86"], "title": "3-Tier Ladder Shelf", "price": "£\n16",
            "location": "Southville, Bristol", "description": "A 3-tier ladder shelf in fair condition.", "nearby": False}
    l = gumtree.parse_cards([card])[0]
    assert (l.source_id, l.title, l.price, l.location_text) == ("1804308775", "3-Tier Ladder Shelf", 16, "Southville, Bristol")
    assert l.description.startswith("A 3-tier") and l.url.startswith("https://www.gumtree.com/p/")
    assert gumtree.parse_cards([dict(card, nearby=True)]) == []      # "Results from outside your search"
    assert "search_category=home-garden" in gumtree.search_url("ladder shelf", config_mod.Area("Lymington"), 30)


def test_ebay_search_and_details():
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "T", "expires_in": 7200})
        if req.url.path.endswith("/item_summary/search"):
            return httpx.Response(200, json={"itemSummaries": [{
                "itemId": "v1|1234|0", "title": "Ercol Windsor side table", "price": {"value": "45.00", "currency": "GBP"},
                "image": {"imageUrl": "https://i.ebayimg.com/images/g/a/s-l225.jpg"},
                "additionalImages": [{"imageUrl": "https://i.ebayimg.com/images/g/b/s-l225.jpg"}],
                "itemLocation": {"postalCode": "SO41****", "country": "GB"}, "condition": "Used",
                "itemWebUrl": "https://www.ebay.co.uk/itm/1234"}]})
        if "/item/" in req.url.path:
            return httpx.Response(200, json={"description": "<p>Height 50cm<br>Width 45cm</p>",
                                             "itemLocation": {"city": "Lymington", "postalCode": "SO41****"}})
        return httpx.Response(404)

    client = httpx.Client(base_url=ebay.API, transport=httpx.MockTransport(handler))
    ad = ebay.EbayAdapter("id", "secret", client=client)
    cfg = config_mod.load(ROOT / "config.yaml")
    out = ad.search(cfg.products[0], "side table", cfg.areas[0])
    q = dict(calls[1].url.params)
    assert "pickupPostalCode:SO419AZ" in q["filter"] and "pickupRadiusUnit:km" in q["filter"]
    assert calls[1].headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_GB"
    l = out[0]
    assert l.price == 45 and l.images[0].endswith("s-l1600.jpg") and len(l.images) == 2
    ad.details(l)
    assert "Height 50cm" in l.description and l.location_text.startswith("Lymington")


class FakeAdapter:
    max_queries_per_product = 1

    def __init__(self, name, listings):
        self.name, self.listings = name, listings
        self.available = {}

    def search(self, product, query, area):
        return [Listing.from_dict(l.to_dict()) for l in self.listings if l.area in ("", area.name)]

    def details(self, l):
        l.detail_fetched = True
        return l

    def is_available(self, l):
        return self.available.get(l.id, True)

    def close(self):
        pass


class FakeGeo:
    PLACES = {"brockenhurst": (50.8167, -1.5733), "hackney": (51.545, -0.0553), "cherry hinton": (52.186, 0.176),
              "manchester": (53.48, -2.24)}

    def locate(self, postcode="", place=""):
        return self.PLACES.get(place.split(",")[0].strip().lower())


def test_pipeline_end_to_end(tmp_path):
    cfg = config_mod.load(ROOT / "config.yaml")
    fb = FakeAdapter("facebook", [
        Listing("facebook", "1", "https://fb/1", "Mid century teak console table", 80, "Brockenhurst",
                images=["https://img/1.jpg", "https://img/2.jpg"],
                description="H76 x W110 x D35cm, ring mark on top. RRP £400"),
        Listing("facebook", "2", "https://fb/2", "PS5 console", 300, "Hackney"),
        Listing("facebook", "3", "https://fb/3", "Teak side table", 30, "Manchester"),   # too far
    ])
    gt = FakeAdapter("gumtree", [
        Listing("gumtree", "9", "https://gt/9", "Teak console table mid century", 82, "Brockenhurst"),  # duplicate
        Listing("gumtree", "8", "https://gt/8", "MUJI oak stacking shelf 3 tier", 45, "Hackney"),
    ])
    db = DB(tmp_path / "s.db")
    todays, stats = run(cfg, db, [fb, gt], FakeGeo(), lookup=None)
    ids = [l.id for l in todays]
    assert set(ids) == {"facebook:1", "gumtree:8"}
    assert stats.duplicates == 1
    console = next(l for l in todays if l.id == "facebook:1")
    assert console.area == "Lymington" and 5 < console.distance_km < 10
    assert console.dims == "H 76 × W 110 × D 35 cm" and console.condition_issues == ["ring marks"]
    assert console.retail["kind"] == "seller" and console.retail["saving"] == 320
    muji = next(l for l in todays if l.id == "gumtree:8")
    assert muji.retail["kind"] == "table" and muji.retail["saving"] == 104 and muji.retail["saving_pct"] == 70

    payload = report_payload(db, cfg, todays, stats, "2026-12-13")
    db.mark_reported(ids, "2026-12-13")
    html = write_local(payload, tmp_path).read_text()
    assert "Mid century teak console table" in html and "/*__SAGASU_DATA__*/" not in html

    # Next morning: nothing new, but the console's price drops and the MUJI shelf is shortlisted then sold
    db.set_status("gumtree:8", "shortlisted")
    fb.listings[0].price = 65
    gt.available["gumtree:8"] = False
    gt.listings = [l for l in gt.listings if l.source_id != "8"]
    todays2, stats2 = run(cfg, db, [fb, gt], FakeGeo(), lookup=None)
    assert [l.id for l in todays2] == ["facebook:1"] and todays2[0].price_drop_from == 80
    assert stats2.new == 0 and stats2.sold == 1
    p2 = report_payload(db, cfg, todays2, stats2, "2026-12-14")
    assert [(c["id"], c["status"]) for c in p2["shortlist"]] == [("gumtree:8", "sold")]

    # Dismissed on the phone: never shown again, even after another drop
    fb.listings[0].price = 50
    todays3, _ = run(cfg, db, [fb, gt], FakeGeo(), lookup=None, statuses={"facebook:1": "dismissed"})
    assert todays3 == []


def test_facebook_listing_without_usable_location_is_dropped(tmp_path):
    cfg = config_mod.load(ROOT / "config.yaml")
    fb = FakeAdapter("facebook", [
        Listing("facebook", "50", "u", "Teak side table", 30, "Somewhere Unknown"),
        Listing("facebook", "51", "u", "Teak side table retro", 30, "Brockenhurst"),
    ])
    gt = FakeAdapter("gumtree", [Listing("gumtree", "60", "u", "Mid century console table", 90, "Nowhere")])
    todays, _ = run(cfg, DB(tmp_path / "s.db"), [fb, gt], FakeGeo(), lookup=None)
    assert sorted(l.id for l in todays) == ["facebook:51", "gumtree:60"]


def test_retail_lookup_switches_off_without_credentials(tmp_path, caplog):
    from types import SimpleNamespace
    from sagasu import retail

    class NoAuth:
        calls = 0

        def create(self, **kw):
            NoAuth.calls += 1
            raise TypeError("Could not resolve authentication method. Expected one of api_key")

    lk = retail.ClaudeLookup.__new__(retail.ClaudeLookup)
    lk.client = SimpleNamespace(beta=SimpleNamespace(messages=NoAuth()))
    lk.db, lk.model, lk.remaining, lk.spent_usd, lk.lookups = DB(tmp_path / "t.db"), "m", 8, 0.0, 0
    for i in range(3):
        l = Listing("ebay", str(i), "u", f"Habitat shelf {i}", 20, brand="Habitat", brand_kind="current")
        assert retail.compare(l, {"table": []}, lk) is None
    assert NoAuth.calls == 1 and lk.remaining == 0


def test_report_gives_each_area_a_share():
    from types import SimpleNamespace
    from sagasu.models import Listing
    from sagasu.pipeline import pick_for_report
    cfg = SimpleNamespace(areas=[SimpleNamespace(name=n) for n in ("Lymington", "London", "Cambridge")])
    ranked = [Listing(source="gumtree", source_id=f"l{i}", title="x", url="u", price=10, area="Lymington") for i in range(40)]
    ranked += [Listing(source="gumtree", source_id=f"c{i}", title="x", url="u", price=10, area="Cambridge") for i in range(3)]
    out = pick_for_report(ranked, cfg, 30)
    assert len(out) == 30
    assert sum(1 for l in out if l.area == "Cambridge") == 3


def test_payload_includes_earlier_finds_seen_again(tmp_path):
    from types import SimpleNamespace
    from sagasu.db import DB, now_iso
    from sagasu.models import Listing
    from sagasu.pipeline import RunStats, report_payload
    db = DB(tmp_path / "t.db")
    old = Listing(source="gumtree", source_id="old", title="oak ladder shelf", url="u", price=20, area="Cambridge",
                  product="Ladder shelf")
    gone = Listing(source="gumtree", source_id="gone", title="oak ladder shelf", url="u", price=20, area="Cambridge")
    db.upsert(gone)
    db.mark_reported([gone.id], "2026-12-12")
    import time; time.sleep(1.1)
    since = now_iso()
    db.upsert(old)
    db.mark_reported([old.id], "2026-12-12")
    cfg = config_mod.from_raw({"areas": [{"name": "Cambridge"}], "products": [{"name": "Ladder shelf"}]})
    p = report_payload(db, cfg, [], RunStats(), "2026-12-13", seen_since=since)
    assert [c["id"] for c in p["earlier"]] == [old.id]


def test_browser_site_skipped_when_it_stops_returning_results():
    from sagasu.pipeline import RunStats, collect
    cfg = config_mod.load(ROOT / "config.yaml")

    class Blocking(FakeAdapter):
        _b = object()
        calls = 0

        def search(self, product, query, area):
            self.calls += 1
            return [Listing(source="gumtree", source_id="x", url="u", title="oak ladder shelf", price=10)] if self.calls == 1 else []

    ad = Blocking("gumtree", [])
    stats = RunStats()
    collect(cfg, [ad], stats)
    assert ad.calls == 7 and getattr(ad, "gone", False)
    assert "robot" in stats.errors["gumtree"]


def test_report_gives_each_site_a_share():
    from types import SimpleNamespace
    from sagasu.pipeline import pick_for_report
    cfg = SimpleNamespace(areas=[SimpleNamespace(name="London")])
    ranked = [Listing(source="ebay", source_id=f"e{i}", title="x", url="u", price=10, area="London") for i in range(60)]
    ranked += [Listing(source="facebook", source_id=f"f{i}", title="x", url="u", price=10, area="London") for i in range(10)]
    out = pick_for_report(ranked, cfg, 30)
    assert len(out) == 30 and sum(l.source == "facebook" for l in out) >= 5


def test_price_limit_from_phone_and_filter():
    from sagasu.config import merge_remote
    from sagasu.pipeline import match_and_place
    cfg = config_mod.load(ROOT / "config.yaml")
    name = cfg.products[0].name
    cfg = merge_remote(cfg, {"products": [{"name": name, "max_price": 50}]})
    p = next(p for p in cfg.products if p.name == name)
    assert p.max_price == 50 and p.prefer   # other settings kept
    term = p.must[0]
    cheap = Listing(source="ebay", source_id="c", title=f"oak {term}", url="u", price=40, lat=cfg.areas[0].lat, lon=cfg.areas[0].lon)
    dear = Listing(source="ebay", source_id="d", title=f"oak {term}", url="u", price=90, lat=cfg.areas[0].lat, lon=cfg.areas[0].lon)
    kept, _ = match_and_place(cfg, [cheap, dear], None)
    assert [l.source_id for l in kept] == ["c"]
    cfg = merge_remote(cfg, {"products": [{"name": name, "max_price": None}]})
    assert next(p for p in cfg.products if p.name == name).max_price is None
