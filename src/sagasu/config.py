from __future__ import annotations

import copy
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


def _price(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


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

    def product(self, name: str) -> Product | None:
        return next((p for p in self.products if p.name.lower() == name.lower()), None)


def product_from_dict(d: dict[str, Any]) -> Product:
    name = d["name"].strip()
    queries = d.get("queries") or [name]
    must = d.get("must") or [q for q in queries]
    return Product(name=name, queries=list(queries), must=list(must),
                   prefer=list(d.get("prefer") or []), exclude=list(d.get("exclude") or []),
                   max_price=_price(d.get("max_price")))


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

    remote = {"products": [{name, queries?, prefer?, max_price?, removed?}], "areas": [{name, radius_km?, removed?}]}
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
            if "max_price" in rp:
                p.max_price = _price(rp["max_price"])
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
