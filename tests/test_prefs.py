"""Per-product search settings: site filters, extra word searches, checks from the ad, suggestions."""
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from sagasu import config as config_mod
from sagasu import extract, prefs, taste
from sagasu.adapters import ebay, facebook, gumtree
from sagasu.config import merge_remote
from sagasu.db import DB
from sagasu.models import Listing
from sagasu.pipeline import match_and_place, report_payload, RunStats, searches

ROOT = Path(__file__).resolve().parents[1]


def shelf(**settings):
    cfg = config_mod.load(ROOT / "config.yaml")
    blank = {k: [] for k in config_mod.WORD_FIELDS}       # start from no words, whatever config.yaml has
    cfg = merge_remote(cfg, {"products": [dict(name="Ladder shelf", **{**blank, **settings})]})
    return cfg, cfg.product("Ladder shelf")


def L(i, title, price=30, desc="", **kw):
    return Listing(source="gumtree", source_id=str(i), url=f"https://x/{i}", title=title, price=price,
                   description=desc, product="Ladder shelf", **kw)


def test_settings_from_phone_are_typed_words_and_kept_per_product():
    cfg, p = shelf(want_material="oak, teak, Oak", avoid_material=["pine", "MDF"], condition="like_new",
                   min_price=10, max_price=60, max_height=100)
    assert p.want_material == ["oak", "teak"] and p.avoid_material == ["pine", "MDF"]
    assert p.condition == "like_new" and p.min_price == 10 and p.max_height == 100
    assert cfg.product("Console table").condition == "any"         # nothing shared across products
    cfg = merge_remote(cfg, {"products": [{"name": "Ladder shelf", "max_price": 45}]})
    assert cfg.product("Ladder shelf").want_material == ["oak", "teak"]   # other settings kept


def test_wanted_words_become_extra_searches_up_to_three():
    _, p = shelf(want_material="oak, teak", want_style="mid-century", want_brand="habitat, muji")
    qs = searches(p, 1)
    assert qs[0] == "ladder shelf" and len(qs) == 4
    assert qs[1:] == ["habitat ladder shelf", "oak ladder shelf", "mid-century ladder shelf"]


def test_price_and_condition_go_into_each_sites_search():
    _, p = shelf(min_price=10, max_price=60, condition="like_new")
    area = config_mod.Area("London", facebook="london", gumtree="London", postcode="WC2N 5DU")
    fb = parse_qs(urlparse(facebook.search_url("oak ladder shelf", area, 50, p)).query)
    assert fb["minPrice"] == ["10"] and fb["maxPrice"] == ["60"] and fb["itemCondition"] == ["new,used_like_new"]
    gt = parse_qs(urlparse(gumtree.search_url("oak ladder shelf", area, 30, product=p)).query)
    assert gt["min_price"] == ["10"] and gt["max_price"] == ["60"]
    f = ebay.EbayAdapter("id", "s").filters(p, area)
    assert "price:[10..60]" in f and "conditionIds:{1000|1500|2500|3000}" in f


def test_ebay_runs_its_brand_material_style_boxes_alongside_the_plain_search():
    calls = []

    def handler(req):
        calls.append(req)
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "T", "expires_in": 7200})
        return httpx.Response(200, json={"itemSummaries": []})

    _, p = shelf(want_material="oak", want_brand="ercol")
    ad = ebay.EbayAdapter("id", "s", client=httpx.Client(base_url=ebay.API, transport=httpx.MockTransport(handler)))
    ad.search(p, p.queries[0], config_mod.Area("Lymington", postcode="SO41 9AZ"))
    aspects = [dict(c.url.params).get("aspect_filter") for c in calls if "aspect_filter" in str(c.url)]
    assert aspects == ["categoryId:3197,Brand:{Ercol}", "categoryId:3197,Material:{Oak}"]


def test_avoid_words_drop_ads_but_not_when_the_ad_says_not():
    cfg, p = shelf(avoid_material="pine, MDF")
    here = dict(lat=cfg.areas[0].lat, lon=cfg.areas[0].lon)
    kept, _ = match_and_place(cfg, [L(1, "Pine ladder shelf", **here), L(2, "Oak ladder shelf", desc="Solid oak, not MDF", **here),
                                    L(3, "MDF ladder shelf", **here)], None)
    assert [l.source_id for l in kept] == ["2"]


def test_size_and_condition_checked_from_the_ad():
    _, p = shelf(max_height=100, condition="like_new")
    tall = L(1, "Ladder shelf", desc="Height 150cm, like new")
    fits = L(2, "Ladder shelf", desc="H 90 x W 40 cm. Immaculate")
    unknown = L(3, "Ladder shelf", desc="Lovely shelf")
    scratched = L(4, "Ladder shelf", desc="H 90cm, a few scratches")
    assert prefs.check(tall, p)[0] is False
    ok, nudge_fit, _ = prefs.check(fits, p)
    ok2, nudge_unknown, _ = prefs.check(unknown, p)
    assert ok and ok2 and nudge_fit > nudge_unknown                 # ads that don't say are kept, lower down
    assert prefs.check(scratched, p)[0] is False
    _, p = shelf(condition="good")
    assert prefs.check(scratched, p)[0] is True
    assert prefs.check(L(5, "Ladder shelf", desc="needs TLC"), p)[0] is False


def test_size_only_counts_when_the_ad_says_which_is_which():
    assert extract.size_cm("H120 x W40 x D30cm") == {"H": 120, "W": 40, "D": 30}
    assert extract.size_cm("Height 47\" tall")["H"] == 119.4
    assert extract.size_cm("120 x 40 x 30 cm") == {}
    assert extract.size_cm("H 120 in London") == {}


def test_per_product_areas_and_radius():
    cfg, p = shelf(areas={"London": {"off": True}, "Lymington": {"radius_km": 10}})
    names = {a.name: a.radius_km for a in cfg.areas_for(p)}
    assert "London" not in names and names["Lymington"] == 10
    assert len(cfg.areas_for(cfg.product("Console table"))) == len(cfg.areas)


def swiped(db, likes, nopes):
    for l in likes + nopes:
        db.upsert(l)
    taste.record(db, {l.id: "shortlisted" for l in likes} | {l.id: "dismissed" for l in nopes})


def test_no_suggestions_until_twenty_swipes_for_that_product(tmp_path):
    cfg, _ = shelf()
    db = DB(tmp_path / "s.db")
    swiped(db, [L(i, "Oak ladder shelf", 25) for i in range(4)], [L(10 + i, "Pine ladder shelf", 90) for i in range(10)])
    assert prefs.suggestions(cfg, prefs.swiped_by_product(db, taste.labels(db))) == {}


def test_suggestions_from_swipes(tmp_path):
    cfg, _ = shelf()
    db = DB(tmp_path / "s.db")
    likes = [L(i, "Oak ladder shelf", 20 + i, desc="Height 90cm. Like new") for i in range(6)]
    nopes = [L(10 + i, "Pine ladder shelf", 80 + i, desc="Height 160cm") for i in range(16)]
    swiped(db, likes, nopes)
    sug = prefs.suggestions(cfg, prefs.swiped_by_product(db, taste.labels(db)))["Ladder shelf"]
    got = {(s["field"], s["value"]) for s in sug}
    assert ("max_price", 25) in got and ("want_material", "oak") in got
    assert any(f == "max_height" for f, _ in got) or ("avoid_material", "pine") in got
    assert "Console table" not in prefs.suggestions(cfg, prefs.swiped_by_product(db, taste.labels(db)))
    payload = report_payload(db, cfg, [], RunStats(), "2026-12-20")
    assert payload["suggestions"]["Ladder shelf"]
    shelf_settings = next(p for p in payload["searches"]["products"] if p["name"] == "Ladder shelf")
    assert "want_material" in shelf_settings and "condition" in shelf_settings
