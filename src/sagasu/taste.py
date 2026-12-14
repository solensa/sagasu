"""Learn what you like from your swipes (right = shortlist, left = dismiss).

Free and local: counts which words turn up in the titles and descriptions of finds
you liked versus ones you dismissed, then nudges new finds up or down the report.
Only choices made on the phone count; listings the pipeline itself throws out don't.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Iterable

from .models import Listing

MIN_EACH = 3          # need at least this many likes and this many dismissals before ranking changes
MIN_SEEN = 2          # a word must appear in this many swiped finds to count
MAX_NUDGE = 6.0       # most a find can move up or down in the ranking

STOP = set("""
a about above after again all also am an and any are as at available be been before being below between both but by
can cash collect collection collected come comes could did do does done each easy few for from get gets good great
had has have having here how i if in inc includes including into is it its just like look looking lovely make many may
me message more most much my need new nice no not now of off offer offers on once one only or other our out over own
pick picked please price quick quickly ready really sale see sell selling set smoke so some still such than that the
their them then there these they this those through to too under up us use used very want was we well were what when
where which while who why will with would you your yes item items condition comes free pet home house cm mm inches
inch approx approximately size measures measurement measurements height width depth wide high deep tall long uk
""".split())


def words(text: str) -> set[str]:
    """Distinct words and two-word phrases in a piece of text (mid-century and mid century are the same)."""
    t = re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("-", " ").replace("’", "'"))
    toks = [w for w in t.split() if len(w) >= 3 and not w.isdigit() and not re.fullmatch(r"\d+[a-z]{0,2}", w)]
    out = {w for w in toks if w not in STOP}
    out |= {f"{a} {b}" for a, b in zip(toks, toks[1:]) if a not in STOP and b not in STOP}
    return out


def listing_words(l: Listing) -> set[str]:
    return words(l.title + " " + l.description)


class Taste:
    def __init__(self, liked: Iterable[Listing], disliked: Iterable[Listing]):
        liked, disliked = list(liked), list(disliked)
        self.n_like, self.n_dislike = len(liked), len(disliked)
        self.like = Counter(w for l in liked for w in listing_words(l))
        self.dislike = Counter(w for l in disliked for w in listing_words(l))
        self.weights: dict[str, float] = {}
        if not self.ready:
            return
        a = 1.0
        for w in set(self.like) | set(self.dislike):
            lc, dc = self.like[w], self.dislike[w]
            if lc + dc < MIN_SEEN:
                continue
            # log-odds of the word appearing in a liked find versus a dismissed one, smoothed
            self.weights[w] = math.log((lc + a) / (self.n_like + 2 * a)) - math.log((dc + a) / (self.n_dislike + 2 * a))

    @property
    def ready(self) -> bool:
        return self.n_like >= MIN_EACH and self.n_dislike >= MIN_EACH

    def judge(self, l: Listing) -> dict[str, Any] | None:
        """How much a find fits what you've liked: a nudge for the ranking and the words behind it."""
        if not self.weights:
            return None
        hits = [(w, self.weights[w]) for w in listing_words(l) if w in self.weights]
        if not hits:
            return None
        total = sum(v for _, v in hits)
        nudge = max(-MAX_NUDGE, min(MAX_NUDGE, total))
        strong = sorted(hits, key=lambda x: -abs(x[1]))
        return {"nudge": round(nudge, 2),
                "likes": [w for w, v in strong if v >= 0.7][:3],
                "avoids": [w for w, v in strong if v <= -0.7][:3]}

    def summary(self, n: int = 12) -> dict[str, Any]:
        """Words to look for and words to avoid, for the Searches page."""
        ranked = sorted(self.weights.items(), key=lambda x: x[1])
        # Prefer single words over phrases that just repeat them
        def pick(items: list[tuple[str, float]]) -> list[str]:
            out: list[str] = []
            for w, _ in items:
                if any(w in o.split() or o in w.split() for o in out):
                    continue
                out.append(w)
                if len(out) == n:
                    break
            return out
        return {"liked": self.n_like, "dismissed": self.n_dislike, "ready": self.ready,
                "need": MIN_EACH,
                "look_for": pick([x for x in reversed(ranked) if x[1] >= 0.7]),
                "avoid": pick([x for x in ranked if x[1] <= -0.7])}


LABELS_KEY = "swipe_labels"


def record(db, statuses: dict[str, str]) -> None:
    """Remember the phone's shortlist / dismiss choices as likes and dislikes."""
    got = db.kv_get(LABELS_KEY)
    labels: dict[str, str] = dict(got[0]) if got else {}
    for lid, st in statuses.items():
        if st == "shortlisted":
            labels[lid] = "like"
        elif st == "dismissed":
            labels[lid] = "dislike"
        elif st == "reported":
            labels.pop(lid, None)        # undone on the phone
    db.kv_put(LABELS_KEY, labels)


def labels(db) -> dict[str, str]:
    got = db.kv_get(LABELS_KEY)
    return dict(got[0]) if got else {}


def from_db(db) -> Taste:
    labels_ = labels(db)
    liked, disliked = [], []
    for lid, lab in labels_.items():
        l = db.listing(lid)
        if l:
            (liked if lab == "like" else disliked).append(l)
    return Taste(liked, disliked)
