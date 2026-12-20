from __future__ import annotations

import copy
import dataclasses
from itertools import zip_longest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class Area:
    name: str
    lat: float | None = None
    lon: float | None = None
    radius_km: float = 30
    postcode: str = ""
    facebook: str = ""
    gumtree: str = ""


@dataclass
class Product:
    name: str
    queries: list[str]
    must: list[str]
    prefer: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    max_price: float | None = None   # listings above this (GBP) are left out
    # Set per product on the phone's Searches screen. Price and condition go into each site's own search
    # where it has that filter; size is checked from the ad; wanted words become extra searches.
    min_price: float | None = None
    condition: str = "any"           # any | good (good or better) | like_new
    max_height: float | None = None  # cm
    min_width: float | None = None
    max_width: float | None = None
    want_material: list[str] = field(default_factory=list)
    avoid_material: list[str] = field(default_factory=list)
    want_style: list[str] = field(default_factory=list)
    avoid_style: list[str] = field(default_factory=list)
    want_brand: list[str] = field(default_factory=list)
    avoid_brand: list[str] = field(default_factory=list)
    # Per-area overrides for this product: {"London": {"off": true}, "Lymington": {"radius_km": 15}}
    areas: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def wanted(self) -> list[str]:
        """Wanted words in turn from brands, materials and styles, so a few extra searches cover each kind."""
        out: list[str] = []
        for group in zip_longest(self.want_brand, self.want_material, self.want_style):
            for w in group:
                if w and w.lower() not in (o.lower() for o in out):
                    out.append(w)
        return out

    @property
    def avoided(self) -> list[str]:
        return self.avoid_material + self.avoid_style + self.avoid_brand

    def search_words(self, limit: int = 3) -> list[str]:
        """Wanted words that each get their own search, alongside the plain one."""
        return self.wanted[:limit]


def _price(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def _words(v: Any) -> list[str]:
    """A typed list ("oak, teak") or a YAML list, as clean words."""
    if isinstance(v, str):
        v = v.split(",")
    out: list[str] = []
    for w in v or []:
        w = " ".join(str(w).split())[:40]
        if w and w.lower() not in (o.lower() for o in out):
            out.append(w)
    return out[:12]


CONDITIONS = ("any", "good", "like_new")
WORD_FIELDS = ("want_material", "avoid_material", "want_style", "avoid_style", "want_brand", "avoid_brand")
NUMBER_FIELDS = ("min_price", "max_price", "max_height", "min_width", "max_width")


def apply_settings(p: "Product", d: dict[str, Any]) -> None:
    """Copy the per-product settings that d carries onto p; fields it leaves out are kept."""
    for k in NUMBER_FIELDS:
        if k in d:
            setattr(p, k, _price(d[k]))
    for k in WORD_FIELDS:
        if k in d:
            setattr(p, k, _words(d[k]))
    if d.get("condition") in CONDITIONS:
        p.condition = d["condition"]
    if isinstance(d.get("areas"), dict):
        p.areas = {str(k): dict(v) for k, v in d["areas"].items() if isinstance(v, dict)}


@dataclass
class Config:
    raw: dict[str, Any]
    areas: list[Area]
    products: list[Product]

    @property
    def report(self) -> dict[str, Any]:
        return self.raw.get("report", {})

    @property
    def sources(self) -> dict[str, Any]:
        return self.raw.get("sources", {})

    @property
    def global_exclude(self) -> list[str]:
        return self.raw.get("global_exclude", [])

    @property
    def brands(self) -> dict[str, list[str]]:
        return self.raw.get("brands", {"current": [], "vintage": []})

    @property
    def retail(self) -> dict[str, Any]:
        return self.raw.get("retail", {})

    def areas_for(self, product: Product) -> list[Area]:
        """The areas this product is searched in, with its own radius where set."""
        out = []
        for a in self.areas:
            o = product.areas.get(a.name) or {}
            if o.get("off"):
                continue
            out.append(dataclasses.replace(a, radius_km=float(o["radius_km"])) if o.get("radius_km") else a)
        return out

    def product(self, name: str) -> Product | None:
        return next((p for p in self.products if p.name.lower() == name.lower()), None)


def product_from_dict(d: dict[str, Any]) -> Product:
    name = d["name"].strip()
    queries = d.get("queries") or [name]
    must = d.get("must") or [q for q in queries]
    p = Product(name=name, queries=list(queries), must=list(must),
                prefer=list(d.get("prefer") or []), exclude=list(d.get("exclude") or []))
    apply_settings(p, d)
    return p


def area_from_dict(d: dict[str, Any]) -> Area:
    name = d["name"].strip()
    return Area(name=name, lat=d.get("lat"), lon=d.get("lon"), radius_km=float(d.get("radius_km") or 30),
                postcode=d.get("postcode", ""), facebook=str(d.get("facebook") or name.lower().replace(" ", "")),
                gumtree=d.get("gumtree") or name)


def load(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text())
    return from_raw(raw)


def from_raw(raw: dict[str, Any]) -> Config:
    raw = copy.deepcopy(raw)
    return Config(raw=raw,
                  areas=[area_from_dict(a) for a in raw.get("areas", [])],
                  products=[product_from_dict(p) for p in raw.get("products", [])])


def merge_remote(cfg: Config, remote: dict[str, Any] | None) -> Config:
    """Apply searches added or removed on the phone.

    remote = {"products": [{name, queries?, prefer?, removed?, plus any per-product setting}],
              "areas": [{name, radius_km?, removed?}]}
    A remote entry with removed=true drops the item of that name; any other entry
    adds it if missing, or overrides the fields it carries.
    """
    if not remote:
        return cfg
    products = {p.name.lower(): p for p in cfg.products}
    for rp in remote.get("products", []):
        key = rp["name"].strip().lower()
        if rp.get("removed"):
            products.pop(key, None)
        elif key in products:
            p = products[key]
            if rp.get("prefer") is not None:
                p.prefer = list(rp["prefer"])
            apply_settings(p, rp)
            if rp.get("queries"):
                p.queries = list(rp["queries"])
                p.must = list(rp.get("must") or rp["queries"])
        else:
            products[key] = product_from_dict(rp)
    areas = {a.name.lower(): a for a in cfg.areas}
    for ra in remote.get("areas", []):
        key = ra["name"].strip().lower()
        if ra.get("removed"):
            areas.pop(key, None)
        elif key in areas:
            if ra.get("radius_km"):
                areas[key].radius_km = float(ra["radius_km"])
        else:
            areas[key] = area_from_dict(ra)
    cfg.products = list(products.values())
    cfg.areas = list(areas.values())
    return cfg
