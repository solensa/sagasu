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


def shrink(data: bytes) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im = im.convert("RGB")
    if im.width > PHOTO_WIDTH:
        im = im.resize((PHOTO_WIDTH, round(im.height * PHOTO_WIDTH / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80, optimize=True, progressive=True)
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

    def upload_photos(self, payload: dict[str, Any]) -> None:
        """Copy seller photos to the Worker, because marketplace image links expire."""
        for card in payload["today"] + payload["shortlist"]:
            hosted = []
            for url in card.get("images", [])[:MAX_PHOTOS]:
                if url.startswith("/img/"):
                    hosted.append(url)
                    continue
                key = hashlib.sha1(url.split("?")[0].encode()).hexdigest()[:20] + ".jpg"
                try:
                    head = self.http.head(f"{self.base}/img/{key}")
                    if head.status_code != 200:
                        img = self.fetcher.get(url)
                        img.raise_for_status()
                        r = self.http.put(f"{self.base}/api/img/{key}", content=shrink(img.content),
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
    httpx.post(f"https://ntfy.sh/{topic}", content=body.encode(),
               headers={"Title": title, "Click": link, "Tags": "mag"}, timeout=20)
