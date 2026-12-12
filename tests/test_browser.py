"""Real-browser tests. Skipped where no Chrome or Playwright browser is installed."""
import shutil

import pytest

from sagasu import cli
from sagasu import config as config_mod


def _have_browser() -> bool:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return bool(shutil.which("google-chrome") or shutil.which("chromium")
                or __import__("pathlib").Path("/Applications/Google Chrome.app").exists())


@pytest.mark.skipif(not _have_browser(), reason="no browser installed")
def test_two_browsers_in_one_run(tmp_path):
    # Gumtree and Facebook each open a browser; the second used to fail with
    # "Playwright Sync API inside the asyncio loop".
    from sagasu.adapters.browser import Browser
    a = Browser(tmp_path / "a")
    b = Browser(tmp_path / "b")
    page = tmp_path / "p.html"
    page.write_text('<a href="https://www.gumtree.com/p/x/y/1234567"><img src="x.jpg">Oak shelf £20</a>')
    b.page.goto(page.as_uri())
    assert b.cards("a[href*='/p/']")[0]["text"] == "Oak shelf £20"
    a.close()
    a.close()                       # closing twice is harmless
    b.page.goto(page.as_uri())      # still works after the other closed
    b.close()
    c = Browser(tmp_path / "c")     # and a fresh one starts after all closed
    c.close()


def test_adapter_that_fails_to_start_is_skipped(monkeypatch, tmp_path):
    import sagasu.adapters.facebook as fb

    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("no browser")

    monkeypatch.setattr(fb, "FacebookAdapter", Boom)
    cfg = config_mod.from_raw({"sources": {"ebay": {"enabled": False}, "gumtree": {"enabled": False},
                                           "facebook": {"enabled": True}}})
    errors = {}
    assert cli.build_adapters(cfg, headless=True, errors=errors) == []
    assert "facebook" in errors and "no browser" in errors["facebook"]


@pytest.mark.skipif(not _have_browser(), reason="no browser installed")
def test_closed_window_is_reopened_then_given_up(tmp_path):
    from sagasu.adapters.browser import Browser, BrowserGone
    page = tmp_path / "p.html"
    page.write_text("<p>hi</p>")
    b = Browser(tmp_path / "a")
    for _ in range(Browser.MAX_RELAUNCHES):
        b.ctx.close()                       # as if the window was closed by hand
        b.goto(page.as_uri())               # reopens and carries on
        assert b.page.title() == "" and "hi" in b.page.content()
    b.ctx.close()
    with pytest.raises(BrowserGone):
        b.goto(page.as_uri())
    b.close()


def test_collect_skips_a_site_whose_browser_is_gone():
    from sagasu.adapters.browser import BrowserGone
    from sagasu.pipeline import RunStats, collect

    class Dying:
        name, max_queries_per_product, calls = "gumtree", 2, 0

        def search(self, product, query, area):
            self.calls += 1
            raise BrowserGone("closed")

    cfg = config_mod.from_raw({"areas": [{"name": "A"}, {"name": "B"}],
                               "products": [{"name": "X", "queries": ["x", "y"]}]})
    ad, stats = Dying(), RunStats()
    collect(cfg, [ad], stats)
    assert ad.calls == 1 and "closed" in stats.errors["gumtree"]
