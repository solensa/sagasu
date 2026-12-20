"""Your swipes (right = like, left = nope), remembered per listing.

They feed the photo taste for each product and the suggestions on its settings page.
Only choices made on the phone count; listings the pipeline itself leaves out don't.
"""
from __future__ import annotations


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
