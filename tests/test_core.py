from pathlib import Path

import pytest

from sagasu import config as config_mod
from sagasu import dedupe, extract, matcher
from sagasu.db import DB
from sagasu.models import Listing

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg():
    return config_mod.load(ROOT / "config.yaml")


def L(title, desc="", source="gumtree", sid="1", price=50.0, **kw):
    return Listing(source=source, source_id=sid, url="https://example.com", title=title, price=price,
                   description=desc, **kw)


# ---- matching -----------------------------------------------------------
@pytest.mark.parametrize("title,expected", [
    ("Oak ladder shelf 3 tier", "Ladder shelf"),
    ("MUJI oak stacking shelf", "MUJI"),
    ("Mid century teak console table", "Console table"),
    ("Retro G Plan side table", "Side table"),
    ("Tall oak shoe rack", "Shoe rack"),
])
def test_matches_products(cfg, title, expected):
    assert matcher.best_product(L(title), cfg)[0] == expected


@pytest.mark.parametrize("title,desc", [
    ("PS4 games console table bundle", ""),
    ("Aluminium step ladder", ""),
    ("WANTED: mid century console table", ""),
    ("Ladder shelf", "Great plant stand for the garden"),
    ("MUJI aroma diffuser", ""),
])
def test_rejects_non_matches(cfg, title, desc):
    assert matcher.best_product(L(title, desc), cfg) is None


def test_preferred_terms_rank_higher(cfg):
    p = cfg.product("Console table")
    plain = matcher.score(L("Console table white gloss"), p, cfg.global_exclude)
    good = matcher.score(L("Mid-century teak console table"), p, cfg.global_exclude)
    assert good > plain


def test_must_term_in_description_counts_less(cfg):
    p = cfg.product("Side table")
    in_title = matcher.score(L("Teak side table"), p, [])
    in_desc = matcher.score(L("Teak table", "a lovely side table"), p, [])
    assert in_title > in_desc > 0


# ---- extraction ---------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("Size H120 x W40 x D30cm", "H 120 × W 40 × D 30 cm"),
    ("Height 76cm, width 110cm, depth 35cm", "H 76 × W 110 × D 35 cm"),
    ("measures 45 x 30 cm", "45 × 30 cm"),
    ("Dimensions: 121 x 42 x 28", "121 × 42 × 28 cm"),
    ("Lovely shelf, collection only", ""),
])
def test_dimensions(text, expected):
    assert extract.dimensions(text) == expected


def test_condition_issues_with_negation():
    assert extract.condition_issues("Some light scratches and a ring mark on top") == ["scratches", "ring marks"]
    assert extract.condition_issues("No scratches, no chips, excellent condition") == []
    assert "wobbly" in extract.condition_issues("One leg is a bit wobbly")


def test_brand_prefers_vintage_and_longest(cfg):
    assert extract.brand("Old Colonial Ercol side table", cfg.brands) == ("Old Colonial Ercol", "vintage")
    assert extract.brand("Ercol Windsor table", cfg.brands) == ("Ercol", "current")
    assert extract.brand("MUJI oak shelf", cfg.brands) == ("MUJI", "current")
    assert extract.brand("Teak table", cfg.brands) == ("", "")


@pytest.mark.parametrize("text,expected", [
    ("RRP £250, selling as moving", 250.0),
    ("Paid £180 last year", 180.0),
    ("cost £300 new", 300.0),
    ("£120 new, barely used", 120.0),
    ("Selling for £40", None),
])
def test_seller_stated(text, expected):
    assert extract.seller_stated_price(text) == expected


# ---- database -----------------------------------------------------------
def test_price_drop_and_status(tmp_path):
    db = DB(tmp_path / "t.db")
    l = L("Teak side table", price=60)
    assert db.upsert(l)["new"] is True
    l2 = L("Teak side table", price=45)
    res = db.upsert(l2)
    assert res["new"] is False and res["price_drop_from"] == 60
    db.set_status(l.id, "dismissed")
    assert db.upsert(L("Teak side table", price=40))["status"] == "dismissed"
    assert [p for p, _ in db.price_history(l.id)] == [60, 45, 40]


def test_upsert_keeps_fetched_details(tmp_path):
    db = DB(tmp_path / "t.db")
    l = L("Teak side table", desc="Height 50cm", images=["a", "b"])
    l.dims = "H 50 cm"
    db.upsert(l)
    thin = L("Teak side table")
    db.upsert(thin)
    assert thin.description == "Height 50cm" and thin.images == ["a", "b"] and thin.dims == "H 50 cm"


# ---- duplicates ---------------------------------------------------------
def test_cross_site_duplicates():
    a = L("Mid century teak console table", source="facebook", sid="1", price=80, lat=50.81, lon=-1.57, images=["x", "y"])
    b = L("Teak console table mid century", source="gumtree", sid="2", price=85, lat=50.80, lon=-1.56)
    c = L("Teak console table", source="ebay", sid="3", price=300, lat=50.80, lon=-1.56)
    d = dedupe.find_duplicates([a, b, c])
    assert d == {b.id: a.id}


# ---- config merge -------------------------------------------------------
def test_merge_remote(cfg):
    merged = config_mod.merge_remote(cfg, {
        "products": [{"name": "Bedside table", "prefer": ["oak"]}, {"name": "MUJI", "removed": True}],
        "areas": [{"name": "Winchester", "radius_km": 20}, {"name": "London", "removed": True}],
    })
    names = [p.name for p in merged.products]
    assert "Bedside table" in names and "MUJI" not in names
    bedside = merged.product("Bedside table")
    assert bedside.queries == ["Bedside table"] and bedside.must == ["Bedside table"] and bedside.prefer == ["oak"]
    areas = {a.name: a for a in merged.areas}
    assert "London" not in areas and areas["Winchester"].radius_km == 20 and areas["Winchester"].lat is None


# ---- retail lookup (Claude client mocked) -------------------------------
def test_claude_lookup_parses_and_caches(tmp_path):
    from types import SimpleNamespace
    from sagasu import retail
    db = DB(tmp_path / "t.db")
    calls = []

    class FakeMessages:
        def create(self, **kw):
            calls.append(kw)
            usage = SimpleNamespace(input_tokens=10000, output_tokens=1000, cache_creation_input_tokens=0,
                                    cache_read_input_tokens=0, server_tool_use=SimpleNamespace(web_search_requests=2))
            return SimpleNamespace(stop_reason="end_turn", usage=usage, content=[SimpleNamespace(
                type="text", text='{"found": true, "product_name": "HAY Loop Stand", "retailer": "HAY", '
                                  '"price_gbp": 299, "url": "https://hay.com/x", "match": "exact"}')])

    lk = retail.ClaudeLookup.__new__(retail.ClaudeLookup)
    lk.client = SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages()))
    lk.db, lk.model, lk.remaining, lk.spent_usd, lk.lookups = db, "claude-opus-5-5", 2, 0.0, 0
    l = L("HAY Loop Stand console table", price=120, brand="Hay", brand_kind="current")
    r = retail.compare(l, {"table": []}, lk)
    assert r["price"] == 299 and r["saving"] == 179 and r["saving_pct"] == 60 and r["kind"] == "lookup"
    retail.compare(L("HAY Loop Stand console table", sid="2", price=100, brand="Hay", brand_kind="current"), {"table": []}, lk)
    assert len(calls) == 1                       # second identical title came from the cache
    assert calls[0]["model"] == "claude-opus-5-5" and calls[0]["fallbacks"] == "default"
    assert abs(lk.spent_usd - (10000 * 4 / 1e6 + 1000 * 20 / 1e6 + 2 * 0.01)) < 1e-9   # $0.08


def test_usage_warnings():
    from sagasu.publish import usage_summary
    quiet = usage_summary({"photo_store": "d1", "db_bytes": 90e6, "photos_count": 400,
                           "limits": {"d1_db_bytes": 500e6, "r2_bytes": 10e9}}, {"today": 0, "month": 0})
    assert quiet["pct"] == 18 and quiet["warnings"] == []
    loud = usage_summary({"photo_store": "r2", "photos_bytes": 6e9, "limits": {"r2_bytes": 10e9}},
                         {"today": 0.08, "month": 1.2})
    assert loud["pct"] == 60 and len(loud["warnings"]) == 2
    assert "60%" in loud["warnings"][0] and "$0.08 today" in loud["warnings"][1]
