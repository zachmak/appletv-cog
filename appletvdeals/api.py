"""Thin async client for Apple's public iTunes Search / Lookup API.

Apple TV purchase prices for movies, movie bundles (box sets) and TV seasons are
exposed through https://itunes.apple.com/{search,lookup}. No API key is needed,
but Apple rate-limits to roughly 20 requests/minute per IP, so lookups are batched.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

import aiohttp

BASE = "https://itunes.apple.com"
LOOKUP_BATCH = 150  # Apple accepts many comma-separated ids; stay well under URL limits

# What users type -> iTunes "entity" value
ENTITIES = {
    "movie": "movie",
    "bundle": "movieBundle",
    "boxset": "movieBundle",
    "tv": "tvSeason",
    "season": "tvSeason",
}

_ID_RE = re.compile(r"(?:/id|[?&]id=)(\d+)")


class AppleAPIError(Exception):
    pass


@dataclass
class Item:
    id: int
    country: str
    title: str
    kind: str  # "Movie", "Movie Bundle", "TV Season"
    url: Optional[str]
    artwork: Optional[str]
    currency: str
    sd_price: Optional[float]
    hd_price: Optional[float]

    def price(self, quality: str) -> Optional[float]:
        if quality == "hd":
            return self.hd_price if self.hd_price is not None else self.sd_price
        return self.sd_price if self.sd_price is not None else self.hd_price

    @classmethod
    def from_json(cls, data: dict, country: str) -> Optional["Item"]:
        wrapper = data.get("wrapperType")
        if wrapper == "track" and data.get("kind") == "feature-movie":
            # For tracks, collectionPrice belongs to some unrelated bundle — use trackPrice.
            return cls(
                id=data["trackId"],
                country=country,
                title=data.get("trackName", "Unknown"),
                kind="Movie",
                url=data.get("trackViewUrl"),
                artwork=_big_art(data.get("artworkUrl100")),
                currency=data.get("currency", "USD"),
                sd_price=_price(data.get("trackPrice")),
                hd_price=_price(data.get("trackHdPrice")),
            )
        if wrapper == "collection" and data.get("collectionType") in ("Movie Bundle", "TV Season"):
            return cls(
                id=data["collectionId"],
                country=country,
                title=data.get("collectionName", "Unknown"),
                kind=data["collectionType"],
                url=data.get("collectionViewUrl"),
                artwork=_big_art(data.get("artworkUrl100")),
                currency=data.get("currency", "USD"),
                sd_price=_price(data.get("collectionPrice")),
                hd_price=_price(data.get("collectionHdPrice")),
            )
        return None


def _price(v) -> Optional[float]:
    # Apple returns negative or missing prices for items not currently for sale.
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f >= 0 else None


def _big_art(url: Optional[str]) -> Optional[str]:
    return url.replace("100x100bb", "600x600bb") if url else None


def parse_id(text: str) -> Optional[int]:
    text = text.strip("<> ")
    if text.isdigit():
        return int(text)
    m = _ID_RE.search(text)
    return int(m.group(1)) if m else None


class AppleClient:
    def __init__(self) -> None:
        self._session: Optional[aiohttp.ClientSession] = None
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _get(self, path: str, params: dict) -> dict:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=20),
                headers={"User-Agent": "Red-DiscordBot AppleTVDeals cog"},
            )
        # Serialise requests and space them out to respect Apple's rate limit.
        async with self._lock:
            try:
                async with self._session.get(f"{BASE}/{path}", params=params) as resp:
                    if resp.status in (403, 429):
                        raise AppleAPIError("Apple is rate limiting requests; try again in a minute.")
                    if resp.status != 200:
                        raise AppleAPIError(f"Apple API returned HTTP {resp.status}.")
                    # Apple serves JSON as text/javascript.
                    data = await resp.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise AppleAPIError(f"Could not reach Apple: {e}") from e
            finally:
                await asyncio.sleep(3)
        return data

    async def search(self, query: str, entity: str, country: str, limit: int = 10) -> List[Item]:
        data = await self._get(
            "search",
            {"term": query, "media": "movie" if entity != "tvSeason" else "tvShow",
             "entity": entity, "country": country, "limit": limit},
        )
        items = (Item.from_json(r, country) for r in data.get("results", []))
        return [i for i in items if i]

    async def lookup(self, ids: Iterable[int], country: str) -> Dict[int, Item]:
        ids = list(dict.fromkeys(ids))
        out: Dict[int, Item] = {}
        for i in range(0, len(ids), LOOKUP_BATCH):
            chunk = ids[i : i + LOOKUP_BATCH]
            data = await self._get("lookup", {"id": ",".join(map(str, chunk)), "country": country})
            for r in data.get("results", []):
                item = Item.from_json(r, country)
                if item:
                    out[item.id] = item
        return out
