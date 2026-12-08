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

# What users type -> search kind
ENTITIES = {
    "movie": "movie",
    "movies": "movie",
    "bundle": "bundle",
    "boxset": "bundle",
    "series": "bundle",
    "tv": "tv",
    "season": "tv",
}

_ID_RE = re.compile(r"(?:/id|[?&]id=)(\d+)")
_MULTI_SEASON_RE = re.compile(
    r"seasons?\s*\d+\s*(?:-|–|to|&)\s*(?:season\s*)?\d+|complete|collection|box\s*set", re.I
)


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

    @property
    def is_multi_season(self) -> bool:
        return self.kind == "TV Season" and bool(_MULTI_SEASON_RE.search(self.title))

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

    async def _search_raw(self, query: str, entity: str, country: str, limit: int) -> List[dict]:
        data = await self._get(
            "search",
            {"term": query, "media": "tvShow" if entity.startswith("tv") else "movie",
             "entity": entity, "country": country, "limit": limit},
        )
        return data.get("results", [])

    async def search_tv(self, query: str, country: str) -> List[Item]:
        """TV seasons and multi-season box sets.

        Apple's tvSeason search omits many collections (e.g. "Show, Season 1 - Season 9"
        complete-series sets), so we also search episodes and look up their parent
        collections.
        """
        found: Dict[int, Item] = {}
        for r in await self._search_raw(query, "tvSeason", country, 25):
            item = Item.from_json(r, country)
            if item:
                found[item.id] = item
        episode_parents = [
            r["collectionId"]
            for r in await self._search_raw(query, "tvEpisode", country, 200)
            if r.get("collectionId") and r["collectionId"] not in found
        ]
        if episode_parents:
            found.update(await self.lookup(episode_parents, country))
        return list(found.values())

    async def search(self, query: str, kind: str, country: str, limit: int = 15) -> List[Item]:
        """kind: "movie", "tv" (seasons + series sets) or "bundle" (movie and TV box sets)."""
        if kind == "movie":
            rows = await self._search_raw(query, "movie", country, limit)
            items = [i for i in (Item.from_json(r, country) for r in rows) if i]
        elif kind == "tv":
            items = sorted(await self.search_tv(query, country), key=lambda i: (not i.is_multi_season, i.title))
        else:  # bundle
            rows = await self._search_raw(query, "movieBundle", country, limit)
            movies = [i for i in (Item.from_json(r, country) for r in rows) if i]
            tv = await self.search_tv(query, country)
            # Complete-series / multi-season sets first, then any other TV seasons.
            tv.sort(key=lambda i: (not i.is_multi_season, i.title))
            items = [i for i in tv if i.is_multi_season] + movies + [i for i in tv if not i.is_multi_season]
        return items[:limit]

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
