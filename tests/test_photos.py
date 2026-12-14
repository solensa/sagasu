from pathlib import Path

from sagasu import config as config_mod
from sagasu import photos as photos_mod
from sagasu import taste
from sagasu.db import DB
from sagasu.models import Listing
from sagasu.pipeline import report_payload, run

ROOT = Path(__file__).resolve().parents[1]
LOOKS = {"oak": [1.0, 0.2, 0.0], "teak": [0.9, 0.3, 0.1], "white": [0.0, 0.2, 1.0], "glass": [0.1, 0.1, 0.9]}


class FakeEmbed:
    """Stands in for CLIP: the 'photo' bytes name how the item looks."""
    def __init__(self):
        self.calls = 0

    def __call__(self, images):
        self.calls += len(images)
        return [LOOKS[b.decode().split("-")[0]] for b in images]


def fetch(url):
    return url.rsplit("/", 1)[-1].split(".")[0].encode()


def L(i, look, title="Side table", product="Side table", place="Brockenhurst"):
    return Listing("facebook", str(i), f"https://fb/{i}", title, 30, place, images=[f"https://img/{look}-{i}.jpg"],
                   product=product)


def swiped(db, likes, nopes):
    for l in likes + nopes:
        db.upsert(l)
    taste.record(db, {l.id: "shortlisted" for l in likes} | {l.id: "dismissed" for l in nopes})


def test_looks_like_your_likes_ranks_up_per_product(tmp_path):
    db = DB(tmp_path / "s.db")
    emb = FakeEmbed()
    p = photos_mod.Photos(db, emb, fetch)
    swiped(db, [L(1, "oak"), L(2, "oak"), L(3, "teak")], [L(4, "white"), L(5, "glass"), L(6, "white")])
    p.learn(taste.labels(db))
    assert p.ready("Side table") and not p.ready("Shoe rack")
    new = [L(10, "teak"), L(11, "glass"), L(12, "oak", product="Shoe rack")]
    p.fingerprint(new)
    assert p.judge(new[0]) > 3 and p.judge(new[1]) < -3
    assert p.judge(new[2]) is None                      # no taste yet for shoe racks
    calls = emb.calls
    p.fingerprint(new)                                  # each photo is read once
    assert emb.calls == calls
    assert p.poor_products(new, min_good=1) == []
    assert p.poor_products(new, min_good=2) == ["Side table"]


def test_not_enough_swipes_means_no_photo_taste(tmp_path):
    db = DB(tmp_path / "s.db")
    p = photos_mod.Photos(db, FakeEmbed(), fetch)
    swiped(db, [L(1, "oak"), L(2, "oak")], [L(4, "white"), L(5, "glass"), L(6, "white")])
    p.learn(taste.labels(db))
    assert not p.ready("Side table") and p.judge(L(10, "oak")) is None


class Adapter:
    name, max_queries_per_product = "facebook", 1

    def __init__(self, first, more):
        self.first, self.more, self.deeper_calls = first, more, 0

    def search(self, product, query, area):
        return [Listing.from_dict(l.to_dict()) for l in self.first if product.name == "Side table" and area.name == "Lymington"]

    def search_more(self, product, query, area):
        self.deeper_calls += 1
        return [Listing.from_dict(l.to_dict()) for l in self.more if area.name == "Lymington"]

    def details(self, l):
        return l

    def is_available(self, l):
        return True

    def close(self):
        pass


class Geo:
    def locate(self, postcode="", place=""):
        return (50.8167, -1.5733) if "brockenhurst" in place.lower() else None


def test_poor_matches_trigger_a_deeper_search_and_good_ones_rise(tmp_path):
    cfg = config_mod.load(ROOT / "config.yaml")
    db = DB(tmp_path / "s.db")
    swiped(db, [L(1, "oak"), L(2, "oak"), L(3, "teak")], [L(4, "white"), L(5, "glass"), L(6, "white")])
    ad = Adapter(first=[L(20, "white"), L(21, "glass")], more=[L(30, "teak", title="Teak side table")])
    p = photos_mod.Photos(db, FakeEmbed(), fetch)
    todays, _ = run(cfg, db, [ad], Geo(), lookup=None, photos=p)
    assert ad.deeper_calls >= 1
    assert todays[0].id == "facebook:30"                 # the find that looks like your likes comes first
    payload = report_payload(db, cfg, todays, _, "2026-12-14", photos=p)
    assert payload["taste"]["photos"]["Side table"]["ready"] is True


def test_good_matches_mean_no_deeper_search(tmp_path):
    cfg = config_mod.load(ROOT / "config.yaml")
    cfg.raw["photos"] = {"min_good_matches": 1}
    db = DB(tmp_path / "s.db")
    swiped(db, [L(1, "oak"), L(2, "oak"), L(3, "teak")], [L(4, "white"), L(5, "glass"), L(6, "white")])
    ad = Adapter(first=[L(20, "oak")], more=[])
    run(cfg, db, [ad], Geo(), lookup=None, photos=photos_mod.Photos(db, FakeEmbed(), fetch))
    assert ad.deeper_calls == 0


def test_photo_model_failure_does_not_stop_the_run(tmp_path):
    cfg = config_mod.load(ROOT / "config.yaml")
    db = DB(tmp_path / "s.db")
    swiped(db, [L(1, "oak"), L(2, "oak"), L(3, "teak")], [L(4, "white"), L(5, "glass"), L(6, "white")])

    class Broken:
        _failed = "no model"

        def __call__(self, images):
            raise RuntimeError("no model")

    todays, stats = run(cfg, db, [Adapter(first=[L(20, "oak")], more=[])], Geo(), lookup=None,
                        photos=photos_mod.Photos(db, Broken(), fetch))
    assert [l.id for l in todays] == ["facebook:20"] and "photos" in stats.errors
