from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class Listing:
    """One marketplace listing, as an adapter found it, plus what the pipeline adds."""

    source: str                 # ebay | gumtree | facebook
    source_id: str
    url: str
    title: str
    price: float | None         # GBP
    location_text: str = ""
    images: list[str] = field(default_factory=list)
    description: str = ""
    lat: float | None = None
    lon: float | None = None
    postcode: str = ""          # full or outward code, when the source gives one
    condition_label: str = ""   # the site's own condition field, when it has one
    # Added by the pipeline
    product: str = ""
    area: str = ""
    distance_km: float | None = None
    score: float = 0.0
    dims: str = ""
    condition_issues: list[str] = field(default_factory=list)
    brand: str = ""
    brand_kind: str = ""        # current | vintage
    seller_stated: float | None = None
    retail: dict[str, Any] | None = None
    price_drop_from: float | None = None
    detail_fetched: bool = False

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["id"] = self.id
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Listing":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})
