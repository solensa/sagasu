"""Send the report to the phone: photos and data to the Cloudflare Worker, a local copy, and an alert."""
from __future__ import annotations

import hashlib
import io
import json
import logging
from importlib import resources
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)
MAX_PHOTOS = 6
PHOTO_WIDTH = 1080
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")


def app_html() -> str:
    return resources.files("sagasu").joinpath("app.html").read_text()


def write_local(payload: dict[str, Any], out_dir: Path) -> Path:
    """A self-contained HTML copy of the report (no Shortlist sync), handy before Cloudflare is set up."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload).replace("</", "<\\/")
    html = app_html().replace("/*__SAGASU_DATA__*/null", data)
    path = out_dir / f"report-{payload['date']}.html"
    path.write_text(html)
    (out_dir / "latest.html").write_text(html)
    return path


def shrink(data: bytes, width: int = PHOTO_WIDTH, quality: int = 80) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im = im.convert("RGB")
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


class Worker:
    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None):
        self.base = base_url.rstrip("/")
        self.http = client or httpx.Client(timeout=60, headers={"Authorization": f"Bearer {token}"})
        self.fetcher = httpx.Client(timeout=30, headers={"User-Agent": UA}, follow_redirects=True)

    def sync(self) -> dict[str, Any]:
        """Phone-side changes: {"statuses": {id: status}, "searches": {"products": [...], "areas": [...]}}"""
        r = self.http.get(f"{self.base}/api/sync")
        r.raise_for_status()
        return r.json()

    def usage(self) -> dict[str, Any]:
        r = self.http.get(f"{self.base}/api/usage")
        r.raise_for_status()
        return r.json()

    def upload_photos(self, payload: dict[str, Any], store: str = "r2") -> None:
        """Copy seller photos to the Worker, because marketplace image links expire.

        Photos kept in the database (no R2) are smaller and fewer, to stay well inside its 500 MB.
        """
        max_photos, width, quality = (MAX_PHOTOS, PHOTO_WIDTH, 80) if store == "r2" else (4, 800, 72)
        for card in payload["today"] + payload.get("earlier", []) + payload["shortlist"]:
            hosted = []
            for url in card.get("images", [])[:max_photos]:
                if url.startswith("/img/"):
                    hosted.append(url)
                    continue
                key = hashlib.sha1(url.split("?")[0].encode()).hexdigest()[:20] + ".jpg"
                try:
                    head = self.http.head(f"{self.base}/img/{key}")
                    if head.status_code != 200:
                        img = self.fetcher.get(url)
                        img.raise_for_status()
                        r = self.http.put(f"{self.base}/api/img/{key}", content=shrink(img.content, width, quality),
                                          headers={"Content-Type": "image/jpeg", "X-Listing": card["id"]})
                        r.raise_for_status()
                    hosted.append(f"/img/{key}")
                except Exception as e:
                    log.warning("photo upload failed (%s): %s", card["id"], e)
                    hosted.append(url)
            card["images"] = hosted

    def ingest(self, payload: dict[str, Any]) -> None:
        r = self.http.post(f"{self.base}/api/ingest", json=payload)
        r.raise_for_status()


def usage_summary(store_usage: dict[str, Any] | None, claude: dict[str, float]) -> dict[str, Any]:
    """Figures for the phone page and any warnings for the alert."""
    out: dict[str, Any] = {"warnings": [], "claude_today_usd": round(claude.get("today", 0), 2),
                           "claude_month_usd": round(claude.get("month", 0), 2)}
    if store_usage:
        store = store_usage.get("photo_store", "r2")
        limits = store_usage.get("limits", {})
        if store == "r2":
            used, limit, label = store_usage.get("photos_bytes", 0), limits.get("r2_bytes", 10e9), "R2 photo storage"
        else:
            used = store_usage.get("db_bytes") or store_usage.get("photos_bytes", 0)
            limit, label = limits.get("d1_db_bytes", 500e6), "Database (incl. photos)"
        pct = round(100 * used / limit) if limit else 0
        out.update({"store": store, "label": label, "used_mb": round(used / 1e6, 1),
                    "limit_mb": round(limit / 1e6), "pct": pct, "photos": store_usage.get("photos_count", 0)})
        if pct >= 50:
            out["warnings"].append(f"⚠ {label} is {pct}% of the free allowance ({out['used_mb']:.0f} of {out['limit_mb']} MB)")
    if claude.get("today", 0) > 0:
        out["warnings"].append(f"Price checks cost ${claude['today']:.2f} today (${claude.get('month', 0):.2f} this month)")
    return out


def notify(topic: str, payload: dict[str, Any], link: str) -> None:
    """One push alert via ntfy.sh (free app on Android). No alert on an empty morning."""
    s = payload["summary"]
    if not payload["today"]:
        title, body = "Sagasu: nothing new today", "No new listings matched your searches."
    else:
        title = f"Sagasu: {s['shown']} finds this morning"
        bits = []
        if s.get("price_drops"):
            bits.append(f"{s['price_drops']} price drops")
        if s.get("retail"):
            bits.append(f"{s['retail']} with a retail comparison")
        body = ", ".join(bits) or "Tap to open the report."
    if s.get("errors"):
        body += f"\nCouldn't search: {', '.join(s['errors'])}"
    for w in (payload.get("usage") or {}).get("warnings", []):
        body += "\n" + w
    httpx.post(f"https://ntfy.sh/{topic}", content=body.encode(),
               headers={"Title": title, "Click": link, "Tags": "mag"}, timeout=20)
