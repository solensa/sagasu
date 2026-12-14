from sagasu import taste
from sagasu.db import DB
from sagasu.models import Listing


def L(i, title, desc=""):
    return Listing(source="ebay", source_id=str(i), url="https://x/" + str(i), title=title, price=20, description=desc)


LIKED = [L(1, "Solid oak ladder shelf", "mid-century style"), L(2, "Oak 3 tier shelf"), L(3, "Teak mid century side table", "solid oak top")]
DISLIKED = [L(4, "Pine ladder shelf", "painted white"), L(5, "White pine shoe rack"), L(6, "Glass side table white")]


def test_words_join_hyphenated_and_drop_filler():
    w = taste.words("Mid-century OAK shelf, collection only, 120cm")
    assert {"mid", "century", "mid century", "oak", "shelf"} <= w
    assert "collection" not in w and "120cm" not in w


def test_not_ready_until_enough_swipes():
    t = taste.Taste(LIKED[:2], DISLIKED)
    assert not t.ready and t.judge(L(9, "Oak shelf")) is None


def test_likes_rank_up_and_dislikes_down():
    t = taste.Taste(LIKED, DISLIKED)
    good, bad = t.judge(L(7, "Oak shelf", "solid wood")), t.judge(L(8, "White pine shelf"))
    assert good["nudge"] > 0 and "oak" in good["likes"]
    assert bad["nudge"] < 0 and {"pine", "white"} & set(bad["avoids"])
    s = t.summary()
    assert "oak" in s["look_for"] and "white" in s["avoid"] and s["ready"]


def test_labels_follow_phone_choices_and_undo(tmp_path):
    db = DB(tmp_path / "s.db")
    for l in LIKED + DISLIKED:
        db.upsert(l)
    taste.record(db, {l.id: "shortlisted" for l in LIKED} | {l.id: "dismissed" for l in DISLIKED})
    assert taste.from_db(db).ready
    taste.record(db, {LIKED[0].id: "reported"})          # undone on the phone
    t = taste.from_db(db)
    assert t.n_like == 2 and not t.ready
