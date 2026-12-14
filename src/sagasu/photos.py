"""Photo taste: learn what you like the look of, one item (product) at a time.

Each find's first photo becomes a "fingerprint" (a CLIP image embedding: shape, wood
tone, proportions, style). Your likes and nopes for an item teach Sagasu which
fingerprints you go for, across every area, and new finds that look like your likes
move up the report. Free: the model (about 350 MB, downloaded once) runs on the Mac.
Each photo is read once and its fingerprint kept in the local database.
"""
from __future__ import annotations

import hashlib
import io
import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import httpx

from .models import Listing

log = logging.getLogger(__name__)

MODEL = "Qdrant/clip-ViT-B-32-vision"
MIN_EACH = 3        # likes and nopes needed for an item before its photo taste counts
K = 3               # compare with this many of the most similar liked / noped photos
SPREAD = 0.04       # a similarity gap this big is a strong signal for CLIP photos
MAX_NUDGE = 6.0
GOOD = 0.5          # a nudge above this counts as a good match when deciding to dig deeper

SCHEMA = """CREATE TABLE IF NOT EXISTS photo_vecs (
  id TEXT PRIMARY KEY, url TEXT, vec BLOB NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)"""


def _pack(v: Sequence[float]) -> bytes:
    import array
    return array.array("f", v).tobytes()


def _unpack(b: bytes) -> list[float]:
    import array
    a = array.array("f")
    a.frombytes(b)
    return a.tolist()


def _unit(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class ClipEmbedder:
    """CLIP image model via fastembed (ONNX, no PyTorch). Loads on first use."""

    def __init__(self, cache_dir: Path, model: str = MODEL):
        self.cache_dir, self.model_name, self._m, self._failed = cache_dir, model, None, None

    def __call__(self, images: list[bytes]) -> list[list[float]]:
        from PIL import Image
        if self._failed:
            raise RuntimeError(self._failed)
        if self._m is None:
            from fastembed import ImageEmbedding
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            log.info("loading the photo model (downloads about 350 MB the first time)")
            try:
                self._m = ImageEmbedding(model_name=self.model_name, cache_dir=str(self.cache_dir))
            except Exception as e:
                self._failed = f"photo model couldn't load: {e}"
                raise
        pics = [Image.open(io.BytesIO(b)).convert("RGB") for b in images]
        return [list(map(float, v)) for v in self._m.embed(pics, batch_size=16)]


class Photos:
    def __init__(self, db, embed: Callable[[list[bytes]], list[list[float]]],
                 fetch: Callable[[str], bytes | None] | None = None, min_each: int = MIN_EACH):
        self.db, self.embed, self.min_each = db, embed, min_each
        self.fetch = fetch or default_fetcher()
        db.conn.execute(SCHEMA)
        self.taste: dict[str, tuple[list[list[float]], list[list[float]]]] = {}

    # ---- fingerprints -----------------------------------------------------
    def vec(self, listing_id: str) -> list[float] | None:
        r = self.db.conn.execute("SELECT vec FROM photo_vecs WHERE id=?", (listing_id,)).fetchone()
        return _unpack(r["vec"]) if r else None

    def fingerprint(self, listings: Iterable[Listing]) -> int:
        """Read the first photo of each find that has no fingerprint yet. Returns how many were added."""
        todo = [l for l in listings if l.images and self.vec(l.id) is None]
        todo = list({l.id: l for l in todo}.values())
        if not todo:
            return 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            blobs = list(pool.map(lambda l: self.fetch(l.images[0]), todo))
        pairs = [(l, b) for l, b in zip(todo, blobs) if b]
        added = 0
        for i in range(0, len(pairs), 32):
            chunk = pairs[i:i + 32]
            try:
                vecs = self.embed([b for _, b in chunk])
            except Exception as e:
                if getattr(self.embed, "_failed", None):
                    raise
                # One unreadable photo shouldn't lose the batch: retry one at a time
                vecs = []
                for _, b in chunk:
                    try:
                        vecs.append(self.embed([b])[0])
                    except Exception:
                        vecs.append(None)
                log.debug("photo batch failed (%s); retried one by one", e)
            for (l, _), v in zip(chunk, vecs):
                if v is None:
                    continue
                self.db.conn.execute("INSERT OR REPLACE INTO photo_vecs(id, url, vec) VALUES (?,?,?)",
                                     (l.id, l.images[0], _pack(_unit(v))))
                added += 1
        self.db.commit()
        log.info("photo fingerprints: %d new (%d photos couldn't be fetched)", added, len(todo) - len(pairs))
        return added

    # ---- taste ------------------------------------------------------------
    def learn(self, labels: dict[str, str]) -> None:
        """Group liked and noped fingerprints by item. labels: listing id -> like | dislike."""
        labelled = [l for l in (self.db.listing(i) for i in labels) if l]
        self.fingerprint(labelled)       # swipes from before photo taste existed
        self.taste = {}
        for l in labelled:
            v = self.vec(l.id)
            if v is None or not l.product:
                continue
            likes, nopes = self.taste.setdefault(l.product, ([], []))
            (likes if labels[l.id] == "like" else nopes).append(v)

    def ready(self, product: str) -> bool:
        likes, nopes = self.taste.get(product, ([], []))
        return len(likes) >= self.min_each and len(nopes) >= self.min_each

    def judge(self, l: Listing) -> float | None:
        """Ranking nudge (+ looks like your likes for this item, - looks like your nopes), or None if unknown."""
        if not self.ready(l.product):
            return None
        v = self.vec(l.id)
        if v is None:
            return None
        likes, nopes = self.taste[l.product]

        def near(vs: list[list[float]]) -> float:
            sims = sorted((_dot(v, u) for u in vs), reverse=True)[:K]
            return sum(sims) / len(sims)

        gap = near(likes) - near(nopes)
        return round(MAX_NUDGE * math.tanh(gap / SPREAD), 2)

    def poor_products(self, listings: Iterable[Listing], min_good: int) -> list[str]:
        """Items with a photo taste where today's finds include fewer than min_good good-looking matches."""
        good: dict[str, int] = {}
        for l in listings:
            n = self.judge(l)
            if n is not None:
                good[l.product] = good.get(l.product, 0) + (n > GOOD)
        return [p for p in self.taste if self.ready(p) and good.get(p, 0) < min_good]


def default_fetcher() -> Callable[[str], bytes | None]:
    """Fetch a photo; if the site's link has expired, try the copy the report site keeps."""
    http = httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Macintosh)"})
    base, token = os.environ.get("SAGASU_WORKER_URL", "").rstrip("/"), os.environ.get("SAGASU_TOKEN", "")

    def fetch(url: str) -> bytes | None:
        try:
            if url.startswith("http"):
                r = http.get(url)
                if r.status_code == 200 and r.content:
                    return r.content
            if base and token:
                key = url if url.startswith("/img/") else "/img/" + hashlib.sha1(url.split("?")[0].encode()).hexdigest()[:20] + ".jpg"
                r = http.get(base + key, headers={"Authorization": f"Bearer {token}"})
                if r.status_code == 200 and r.content:
                    return r.content
        except Exception as e:
            log.debug("photo fetch failed for %s: %s", url[:80], e)
        return None

    return fetch


def setup(cfg, db, home: Path) -> Photos | None:
    """Photo taste, if switched on and installed. Never stops the run."""
    pc = cfg.raw.get("photos", {}) or {}
    if not pc.get("enabled", True):
        return None
    try:
        import fastembed  # noqa: F401
    except ImportError:
        log.warning("photo taste is off: run ./scripts/install_mac.sh again to install the photo model library")
        return None
    return Photos(db, ClipEmbedder(home / "models", pc.get("model", MODEL)), min_each=int(pc.get("min_each", MIN_EACH)))


def stats_for(photos: Photos | None) -> dict[str, Any] | None:
    if not photos:
        return None
    return {p: {"liked": len(a), "noped": len(b), "ready": photos.ready(p)} for p, (a, b) in photos.taste.items()}
