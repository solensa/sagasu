"""A slow, real browser for the sites that have no API (Playwright)."""
from __future__ import annotations

import random
import sys
import time
from pathlib import Path
from typing import Any

# Runs in the page: for every link matching `selector`, return its href, its
# visible text and the image URLs inside it (or inside its card container).
CARD_JS = """
(selector) => {
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll(selector)) {
    const href = a.href;
    if (!href || seen.has(href)) continue;
    seen.add(href);
    const card = a.closest('article, li, [data-q="search-result"]') || a;
    const imgs = [...card.querySelectorAll('img')].map(i => i.currentSrc || i.src || i.dataset.src || '')
      .filter(s => s && !s.startsWith('data:'));
    const q = (k) => { const el = card.querySelector(`[data-q="${k}"]`); return el ? el.innerText.trim() : ''; };
    out.push({href, text: (card.innerText || a.innerText || '').trim(), imgs,
              title: q('tile-title'), price: q('tile-price'), location: q('tile-location'),
              description: q('tile-description'),
              // Gumtree adds "Results from outside your search" below the real ones
              nearby: !!a.closest('[data-q="nearby-results"]'),
              aria: a.getAttribute('aria-label') || ''});
  }
  return out;
}
"""

META_JS = """
() => {
  const m = {};
  for (const el of document.querySelectorAll('meta[property], meta[name]')) {
    const k = el.getAttribute('property') || el.getAttribute('name');
    if (!(k in m)) m[k] = el.getAttribute('content') || '';
  }
  const ld = [...document.querySelectorAll('script[type="application/ld+json"]')].map(s => s.textContent);
  return {meta: m, ld, text: document.body ? document.body.innerText.slice(0, 20000) : '', url: location.href};
}
"""


# Playwright's sync API allows one running instance per thread, so every
# Browser shares it; it stops when the last Browser closes.
_pw = None
_pw_users = 0


def _playwright():
    global _pw, _pw_users
    if _pw is None:
        from playwright.sync_api import sync_playwright
        _pw = sync_playwright().start()
    _pw_users += 1
    return _pw


def _release() -> None:
    global _pw, _pw_users
    _pw_users -= 1
    if _pw_users <= 0 and _pw is not None:
        _pw.stop()
        _pw, _pw_users = None, 0


class BrowserGone(RuntimeError):
    """The browser window kept closing (crashed, or closed by hand). The site is skipped for this run."""


class Browser:
    """One persistent browser profile. Each profile keeps its own cookies."""

    MAX_RELAUNCHES = 2

    def __init__(self, profile_dir: Path, headless: bool = True, min_delay: float = 4, max_delay: float = 9):
        self.min_delay, self.max_delay = min_delay, max_delay
        profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = _playwright()
        self._kwargs: dict[str, Any] = dict(headless=headless, locale="en-GB", timezone_id="Europe/London",
                                            viewport={"width": 1280, "height": 900},
                                            # Playwright turns Chrome's sandbox off by default (needed in Linux
                                            # containers); on a Mac keep it on, which also drops the
                                            # "unsupported command-line flag: --no-sandbox" banner.
                                            chromium_sandbox=sys.platform == "darwin")
        self._profile = profile_dir
        if sys.platform == "darwin" and profile_dir.name == "facebook-account":
            # This profile is signed in through normal Chrome (sagasu facebook-login), which locks its cookies
            # with the Mac keychain; Playwright's default stand-in keychain couldn't read them
            self._kwargs["ignore_default_args"] = ["--use-mock-keychain"]
        self.relaunches = 0
        try:
            self._launch()
        except Exception:
            _release()
            self._pw = None
            raise
        self._last = 0.0

    def _launch(self) -> None:
        try:
            # The installed Google Chrome looks most like a normal visitor
            self.ctx = self._pw.chromium.launch_persistent_context(str(self._profile), channel="chrome", **self._kwargs)
        except Exception:
            self.ctx = self._pw.chromium.launch_persistent_context(str(self._profile), **self._kwargs)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def ensure(self) -> None:
        """Reopen the window if it closed. Gives up after a couple of tries so the run moves on."""
        try:
            if not self.page.is_closed():
                self.page.title()            # cheap round trip: fails if the browser has gone
                return
        except Exception:
            pass
        if self.relaunches >= self.MAX_RELAUNCHES:
            raise BrowserGone("the browser window closed repeatedly")
        self.relaunches += 1
        try:
            self.ctx.close()
        except Exception:
            pass
        try:
            self._launch()
        except Exception as e:
            raise BrowserGone(f"couldn't reopen the browser: {e}") from e

    def pause(self) -> None:
        wait = random.uniform(self.min_delay, self.max_delay) - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def goto(self, url: str, wait_selector: str | None = None, timeout: float = 25000) -> int | None:
        self.ensure()
        self.pause()
        resp = self.page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        if wait_selector:
            try:
                self.page.wait_for_selector(wait_selector, timeout=12000)
            except Exception:
                pass
        return resp.status if resp else None

    def click_if_present(self, *selectors: str) -> bool:
        for sel in selectors:
            try:
                el = self.page.locator(sel).first
                if el.is_visible(timeout=1500):
                    el.click(timeout=3000)
                    time.sleep(0.8)
                    return True
            except Exception:
                continue
        return False

    def scroll_until_stable(self, selector: str, max_rounds: int = 8) -> None:
        """Keep scrolling while more cards load, so a search returns more than its first screenful."""
        last = -1
        for _ in range(max_rounds):
            try:
                n = self.page.locator(selector).count()
            except Exception:
                return
            if n == last:
                return
            last = n
            self.scroll(1)

    def scroll(self, times: int = 3) -> None:
        for _ in range(times):
            try:
                self.page.mouse.wheel(0, random.randint(1400, 2200))
            except Exception:
                return          # page went away mid-scroll; read what loaded
            time.sleep(random.uniform(1.2, 2.4))

    def cards(self, selector: str) -> list[dict[str, Any]]:
        try:
            return self.page.evaluate(CARD_JS, selector)
        except Exception:
            self.ensure()       # raises BrowserGone if it can't come back
            return []

    def meta(self) -> dict[str, Any]:
        return self.page.evaluate(META_JS)

    def snapshot(self, folder: Path, cards: list[dict[str, Any]] | None = None, note: str = "") -> Path:
        """Save what the browser sees (screenshot, HTML, URL, cards found) for troubleshooting."""
        import json
        folder.mkdir(parents=True, exist_ok=True)
        info: dict[str, Any] = {"note": note}
        try:
            info["tabs"] = [pg.url for pg in self.ctx.pages]
        except Exception:
            pass
        try:
            info["url"] = self.page.url
            info["title"] = self.page.title()
            self.page.screenshot(path=str(folder / "screenshot.png"), full_page=True, timeout=15000)
        except Exception as e:
            info["screenshot_error"] = str(e)
        try:
            (folder / "page.html").write_text(self.page.content())
            info["text_start"] = self.page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''")
            info["links"] = self.page.evaluate(
                "() => [...document.querySelectorAll('a[href]')].slice(0, 80).map(a => a.getAttribute('href'))")
        except Exception as e:
            info["html_error"] = str(e)
        info["cards_found"] = len(cards or [])
        info["outside_search_skipped"] = sum(1 for c in (cards or []) if c.get("nearby"))
        info["first_cards"] = (cards or [])[:5]
        (folder / "info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
        return folder

    def close(self) -> None:
        if self._pw is None:
            return
        try:
            self.ctx.close()
        finally:
            self._pw = None
            _release()
