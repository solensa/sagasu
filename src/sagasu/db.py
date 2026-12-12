"""SQLite store of every listing seen, its price history and its status."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  data TEXT NOT NULL,             -- Listing JSON
  price REAL,
  first_price REAL,
  status TEXT NOT NULL DEFAULT 'new',   -- new | reported | shortlisted | dismissed | sold | duplicate
  duplicate_of TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  last_reported TEXT
);
CREATE TABLE IF NOT EXISTS price_history (
  listing_id TEXT NOT NULL,
  price REAL,
  seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ph_listing ON price_history(listing_id);
CREATE TABLE IF NOT EXISTS geocache (
  key TEXT PRIMARY KEY, lat REAL, lon REAL
);
CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY, value TEXT, updated_at TEXT
);
"""

ACTIVE = ("new", "reported", "shortlisted")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---- listings -------------------------------------------------------
    def get(self, listing_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()

    def listing(self, listing_id: str) -> Listing | None:
        row = self.get(listing_id)
        return Listing.from_dict(json.loads(row["data"])) if row else None

    def upsert(self, l: Listing) -> dict[str, Any]:
        """Store a listing. Returns {"new": bool, "price_drop_from": float|None, "status": str}."""
        ts = now_iso()
        row = self.get(l.id)
        if row is None:
            self.conn.execute(
                "INSERT INTO listings(id, source, data, price, first_price, status, first_seen, last_seen)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (l.id, l.source, json.dumps(l.to_dict()), l.price, l.price, "new", ts, ts))
            self.conn.execute("INSERT INTO price_history VALUES (?,?,?)", (l.id, l.price, ts))
            return {"new": True, "price_drop_from": None, "status": "new"}
        old = Listing.from_dict(json.loads(row["data"]))
        drop = None
        if l.price is not None and row["price"] is not None and l.price < row["price"] - 0.5:
            drop = row["price"]
        if l.price != row["price"]:
            self.conn.execute("INSERT INTO price_history VALUES (?,?,?)", (l.id, l.price, ts))
        # keep details we fetched earlier if this sighting is thinner
        for f in ("description", "dims", "condition_issues", "brand", "brand_kind", "seller_stated", "retail",
                  "postcode", "lat", "lon", "condition_label"):
            if not getattr(l, f) and getattr(old, f):
                setattr(l, f, getattr(old, f))
        if len(old.images) > len(l.images):
            l.images = old.images
        l.detail_fetched = l.detail_fetched or old.detail_fetched
        status = row["status"]
        if status == "sold":            # it came back
            status = "reported" if row["last_reported"] else "new"
        self.conn.execute("UPDATE listings SET data=?, price=?, last_seen=?, status=? WHERE id=?",
                          (json.dumps(l.to_dict()), l.price, ts, status, l.id))
        return {"new": False, "price_drop_from": drop, "status": status}

    def save(self, l: Listing) -> None:
        self.conn.execute("UPDATE listings SET data=? WHERE id=?", (json.dumps(l.to_dict()), l.id))

    def set_status(self, listing_id: str, status: str, duplicate_of: str | None = None) -> None:
        self.conn.execute("UPDATE listings SET status=?, duplicate_of=COALESCE(?, duplicate_of) WHERE id=?",
                          (status, duplicate_of, listing_id))

    def mark_reported(self, ids: Iterable[str], date: str) -> None:
        self.conn.executemany(
            "UPDATE listings SET last_reported=?, status=CASE WHEN status='new' THEN 'reported' ELSE status END WHERE id=?",
            [(date, i) for i in ids])

    def by_status(self, *statuses: str) -> list[Listing]:
        q = "SELECT data FROM listings WHERE status IN (%s)" % ",".join("?" * len(statuses))
        return [Listing.from_dict(json.loads(r["data"])) for r in self.conn.execute(q, statuses)]

    def active_since(self, iso: str) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM listings WHERE status IN ('new','reported','shortlisted') AND last_seen >= ?", (iso,)))

    def price_history(self, listing_id: str) -> list[tuple[float, str]]:
        return [(r["price"], r["seen_at"]) for r in self.conn.execute(
            "SELECT price, seen_at FROM price_history WHERE listing_id=? ORDER BY seen_at", (listing_id,))]

    # ---- geocache -------------------------------------------------------
    def geo_get(self, key: str) -> tuple[float | None, float | None] | None:
        r = self.conn.execute("SELECT lat, lon FROM geocache WHERE key=?", (key,)).fetchone()
        return (r["lat"], r["lon"]) if r else None

    def geo_put(self, key: str, val: tuple[float, float] | None) -> None:
        lat, lon = val if val else (None, None)
        self.conn.execute("INSERT OR REPLACE INTO geocache VALUES (?,?,?)", (key, lat, lon))

    # ---- key/value (retail cache, run state) ---------------------------
    def kv_get(self, key: str) -> tuple[Any, str] | None:
        r = self.conn.execute("SELECT value, updated_at FROM kv WHERE key=?", (key,)).fetchone()
        return (json.loads(r["value"]), r["updated_at"]) if r else None

    def kv_put(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?,?)", (key, json.dumps(value), now_iso()))

    def commit(self) -> None:
        self.conn.commit()
