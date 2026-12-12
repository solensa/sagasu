from __future__ import annotations

from typing import Protocol

from ..config import Area, Product
from ..models import Listing


class Adapter(Protocol):
    name: str
    max_queries_per_product: int

    def search(self, product: Product, query: str, area: Area) -> list[Listing]: ...

    def details(self, listing: Listing) -> Listing: ...

    def is_available(self, listing: Listing) -> bool | None:
        """True/False when known, None when the check couldn't be made."""
        ...

    def close(self) -> None: ...


def parse_price(text: str) -> float | None:
    import re
    t = (text or "").replace(",", "")
    if re.search(r"\bfree\b", t, re.I):
        return 0.0
    m = re.search(r"£\s?(\d+(?:\.\d{1,2})?)", t)
    return float(m.group(1)) if m else None
