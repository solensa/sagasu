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
