from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from typing import Dict, Literal, Optional, Tuple

import discord
from redbot.core import Config, commands
from redbot.core.bot import Red
from redbot.core.utils.chat_formatting import box, pagify
from redbot.core.utils.menus import DEFAULT_CONTROLS, menu

from .api import ENTITIES, AppleAPIError, AppleClient, Item, parse_id

log = logging.getLogger("red.appletvdeals")

MAX_WATCHES_PER_USER = 50
MIN_INTERVAL_MIN = 30


def money(value: Optional[float], currency: str) -> str:
    if value is None:
        return "not for sale"
    return f"{value:,.2f} {currency}"


def watch_key(country: str, item_id: int, guild_id: Optional[int]) -> str:
    return f"{country}:{item_id}:{guild_id or 'dm'}"


class AppleTVDeals(commands.Cog):
    """Watch Apple TV (iTunes) movies, box sets and TV seasons for price drops."""

    __version__ = "1.1.0"

    def __init__(self, bot: Red) -> None:
        self.bot = bot
        self.api = AppleClient()
        self.config = Config.get_conf(self, identifier=0xA77E7D5A1E, force_registration=True)
        self.config.register_global(interval=360, last_run=0, schema_version=1)
        self.config.register_guild(channel=None)
        # watches: {"<country>:<id>:<guild_id or 'dm'>": {...}} — one watch per item per destination
        self.config.register_user(country="us", watches={})
        self._task: Optional[asyncio.Task] = None
        self._check_lock = asyncio.Lock()

    async def cog_load(self) -> None:
        await self._migrate()
        self._task = asyncio.create_task(self._loop())

    async def _migrate(self) -> None:
        if await self.config.schema_version() >= 2:
            return
        # v1 keyed watches by "<country>:<id>" and had a per-user prefer_dm override.
        for user_id, data in (await self.config.all_users()).items():
            prefer_dm = data.get("prefer_dm", False)
            new = {}
            for w in data.get("watches", {}).values():
                if prefer_dm:
                    w["guild_id"] = None
                new[watch_key(w["country"], w["id"], w.get("guild_id"))] = w
            group = self.config.user_from_id(user_id)
            await group.watches.set(new)
            await group.clear_raw("prefer_dm")
        await self.config.schema_version.set(2)

    def _where(self, guild_id: Optional[int]) -> str:
        if guild_id is None:
            return "DM"
        guild = self.bot.get_guild(guild_id)
        return guild.name if guild else f"server {guild_id}"

    async def cog_unload(self) -> None:
        if self._task:
            self._task.cancel()
        await self.api.close()

    def format_help_for_context(self, ctx: commands.Context) -> str:
        return f"{super().format_help_for_context(ctx)}\n\nVersion: {self.__version__}"

    async def red_delete_data_for_user(self, *, requester, user_id: int) -> None:
        await self.config.user_from_id(user_id).clear()

    # ------------------------------------------------------------------ loop

    async def _loop(self) -> None:
        await self.bot.wait_until_red_ready()
        while True:
            try:
                interval = await self.config.interval() * 60
                wait = max(0, await self.config.last_run() + interval - time.time())
                await asyncio.sleep(wait)
                await self.run_checks()
                await self.config.last_run.set(int(time.time()))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Apple TV price check failed")
                await asyncio.sleep(300)

    async def run_checks(self, only_user: Optional[int] = None) -> int:
        """Fetch current prices for all watches and send alerts. Returns alerts sent."""
        async with self._check_lock:
            all_users = await self.config.all_users()
            if only_user is not None:
                all_users = {only_user: all_users.get(only_user, {})}

            by_country: Dict[str, set] = defaultdict(set)
            for data in all_users.values():
                for w in data.get("watches", {}).values():
                    by_country[w["country"]].add(w["id"])

            prices: Dict[Tuple[str, int], Item] = {}
            for country, ids in by_country.items():
                try:
                    found = await self.api.lookup(ids, country)
                except AppleAPIError as e:
                    log.warning("Lookup for %s failed: %s", country, e)
                    continue
                for item_id, item in found.items():
                    prices[(country, item_id)] = item

            sent = 0
            for user_id, data in all_users.items():
                watches = data.get("watches", {})
                if not watches:
                    continue
                changed = False
                for key, w in watches.items():
                    item = prices.get((w["country"], w["id"]))
                    if item is None:
                        continue
                    price = item.price(w["quality"])
                    w["title"] = item.title
                    w["last_price"] = price
                    w["last_checked"] = int(time.time())
                    changed = True
                    if price is None:
                        continue
                    if w.get("high") is None or price > w["high"]:
                        w["high"] = price
                    if w.get("low") is None or price < w["low"]:
                        w["low"] = price

                    if self._is_hit(w, price):
                        if w.get("alerted_at") is None or price < w["alerted_at"]:
                            if await self._send_alert(user_id, data, w, item, price):
                                w["alerted_at"] = price
                                sent += 1
                    else:
                        w["alerted_at"] = None  # re-arm once it goes back up
                if changed:
                    await self.config.user_from_id(user_id).watches.set(watches)
            return sent

    @staticmethod
    def _is_hit(w: dict, price: float) -> bool:
        if w.get("target") is not None:
            return price <= w["target"]
        # "sale" mode: any price below the highest price we've seen
        return w.get("high") is not None and price < w["high"]

    async def _send_alert(self, user_id: int, udata: dict, w: dict, item: Item, price: float) -> bool:
        user = self.bot.get_user(user_id)
        if user is None:
            try:
                user = await self.bot.fetch_user(user_id)
            except discord.HTTPException:
                return False

        high = w.get("high")
        desc = f"Now **{money(price, item.currency)}** ({w['quality'].upper()})"
        if high and high > price:
            desc += f" — {round((1 - price / high) * 100)}% off the {money(high, item.currency)} seen before"
        embed = discord.Embed(
            title=f"\N{CLAPPER BOARD} Price drop: {item.title}",
            url=item.url,
            description=desc,
            colour=discord.Colour.green(),
        )
        embed.add_field(name="Your target", value=money(w.get("target"), item.currency) if w.get("target") is not None else "any sale")
        embed.add_field(name="Type", value=item.kind)
        embed.add_field(name="Store", value=item.country.upper())
        if item.artwork:
            embed.set_thumbnail(url=item.artwork)
        # Server watches go to that server's alert channel; DM watches go to DMs.
        # If a server watch can't be posted (no alert channel set, channel deleted,
        # user left the server), fall back to DM so the alert isn't lost.
        channel = None
        guild_id = w.get("guild_id")
        if guild_id:
            guild = self.bot.get_guild(guild_id)
            if guild and guild.get_member(user_id):
                cid = await self.config.guild(guild).channel()
                channel = guild.get_channel(cid) if cid else None
        where = self._where(guild_id)
        if guild_id and channel is None:
            embed.set_footer(text=f"ID {item.id} • watch from {where} (no alert channel there, sent by DM) • "
                                  f"remove with appletv unwatch {item.id} in that server")
        else:
            embed.set_footer(text=f"ID {item.id} • remove with appletv unwatch {item.id}"
                                  + ("" if guild_id is None else " in this server"))
        try:
            if channel:
                await channel.send(content=user.mention, embed=embed,
                                   allowed_mentions=discord.AllowedMentions(users=True))
            else:
                await user.send(embed=embed)
            return True
        except discord.HTTPException as e:
            log.info("Could not deliver alert to %s: %s", user_id, e)
            return False

    # -------------------------------------------------------------- helpers

    async def _resolve(self, ctx: commands.Context, item_ref: str, country: str) -> Optional[Item]:
        if "tv.apple.com" in item_ref:
            await ctx.send(
                "tv.apple.com links use IDs Apple doesn't expose publicly. Use "
                f"`{ctx.clean_prefix}appletv search` to find the item, or paste an "
                "itunes.apple.com link."
            )
            return None
        item_id = parse_id(item_ref)
        if item_id is None:
            await ctx.send("Give me a numeric iTunes ID or an itunes.apple.com link.")
            return None
        try:
            found = await self.api.lookup([item_id], country)
        except AppleAPIError as e:
            await ctx.send(str(e))
            return None
        item = found.get(item_id)
        if item is None:
            await ctx.send(f"No movie, bundle or TV season with ID `{item_id}` in the {country.upper()} store.")
        return item

    def _item_embed(self, item: Item) -> discord.Embed:
        e = discord.Embed(title=item.title, url=item.url, colour=discord.Colour.dark_grey())
        e.add_field(name="SD", value=money(item.sd_price, item.currency))
        e.add_field(name="HD / 4K", value=money(item.hd_price, item.currency))
        e.add_field(name="Type", value=item.kind)
        e.set_footer(text=f"ID {item.id} • {item.country.upper()} store")
        if item.artwork:
            e.set_thumbnail(url=item.artwork)
        return e

    # ------------------------------------------------------------- commands

    @commands.group(aliases=["atv"])
    async def appletv(self, ctx: commands.Context) -> None:
        """Track Apple TV movie, box set and TV season prices."""

    @appletv.command()
    async def search(self, ctx: commands.Context, kind: str, *, query: str) -> None:
        """Search the store.

        `kind` is one of: movie, tv (seasons and full-series sets),
        bundle (movie box sets and multi-season TV sets, listed first).
        Examples: `[p]appletv search bundle lord of the rings`, `[p]appletv search bundle rick and morty`
        """
        entity = ENTITIES.get(kind.lower())
        if entity is None:
            await ctx.send_help()
            return
        country = await self.config.user(ctx.author).country()
        async with ctx.typing():
            try:
                items = await self.api.search(query, entity, country)
            except AppleAPIError as e:
                await ctx.send(str(e))
                return
        if not items:
            await ctx.send("Nothing found. Apple's search can be flaky — try different wording.")
            return
        pages = []
        for n, item in enumerate(items, 1):
            e = self._item_embed(item)
            e.set_author(name=f"Result {n}/{len(items)}")
            e.description = f"Watch it with `{ctx.clean_prefix}appletv watch {item.id} <price>`"
            pages.append(e)
        await menu(ctx, pages, DEFAULT_CONTROLS)

    @appletv.command()
    async def price(self, ctx: commands.Context, item: str) -> None:
        """Show the current price of an item by ID or itunes.apple.com link."""
        country = await self.config.user(ctx.author).country()
        async with ctx.typing():
            found = await self._resolve(ctx, item, country)
        if found:
            await ctx.send(embed=self._item_embed(found))

    @appletv.command()
    async def watch(
        self, ctx: commands.Context, item: str, target: str, quality: Literal["hd", "sd"] = "hd"
    ) -> None:
        """Get alerted when an item hits a price.

        `target` is a price like `9.99`, or `sale` to be alerted on any drop below
        the highest price seen. `quality` is `hd` (default, includes 4K) or `sd`.

        Examples:
        `[p]appletv watch 1537502630 9.99`
        `[p]appletv watch https://itunes.apple.com/us/tv-season/.../id192599752 sale sd`
        """
        if target.lower() in ("sale", "any"):
            target_price = None
        else:
            try:
                target_price = float(target.lstrip("$£€¥"))
            except ValueError:
                await ctx.send("Target must be a number like `9.99` or the word `sale`.")
                return
            if target_price < 0:
                await ctx.send("Target can't be negative.")
                return

        conf = self.config.user(ctx.author)
        country = await conf.country()
        async with ctx.typing():
            found = await self._resolve(ctx, item, country)
        if not found:
            return
        current = found.price(quality)

        guild_id = ctx.guild.id if ctx.guild else None
        key = watch_key(country, found.id, guild_id)
        async with conf.watches() as watches:
            if key not in watches and len(watches) >= MAX_WATCHES_PER_USER:
                await ctx.send(f"You can watch up to {MAX_WATCHES_PER_USER} items.")
                return
            watches[key] = {
                "id": found.id,
                "country": country,
                "title": found.title,
                "kind": found.kind,
                "quality": quality,
                "target": target_price,
                "guild_id": guild_id,
                "last_price": current,
                "high": current,
                "low": current,
                "alerted_at": None,
                "last_checked": int(time.time()),
            }

        msg = (
            f"Watching **{found.title}** ({quality.upper()}, {country.upper()} store). "
            f"Current price: **{money(current, found.currency)}**. "
        )
        if target_price is None:
            msg += "I'll alert you when it goes on sale."
        elif current is not None and current <= target_price:
            msg += f"It's already at or below your target of {money(target_price, found.currency)}!"
            async with conf.watches() as watches:
                watches[key]["alerted_at"] = current
        else:
            msg += f"I'll alert you at {money(target_price, found.currency)} or less."
        if ctx.guild is None:
            msg += "\nAlerts for this watch will come by DM — make sure your DMs are open."
        else:
            cid = await self.config.guild(ctx.guild).channel()
            channel = ctx.guild.get_channel(cid) if cid else None
            if channel:
                msg += f"\nAlerts for this watch will be posted in {channel.mention}."
            else:
                msg += ("\nThis server has no alert channel yet, so alerts for this watch will come by DM "
                        f"until an admin runs `{ctx.clean_prefix}appletvset channel #channel`.")
        await ctx.send(msg)

    @appletv.command(aliases=["remove", "delete"])
    async def unwatch(self, ctx: commands.Context, item: str, scope: Optional[Literal["all"]] = None) -> None:
        """Stop watching an item (ID or link).

        Removes the watch for where you run it: this server, or your DMs.
        Add `all` to remove it everywhere, e.g. `[p]appletv unwatch 6778886927 all`.
        """
        item_id = parse_id(item)
        guild_id = ctx.guild.id if ctx.guild else None
        async with self.config.user(ctx.author).watches() as watches:
            matching = {k: w for k, w in watches.items() if w["id"] == item_id}
            to_remove = [k for k, w in matching.items() if scope == "all" or w.get("guild_id") == guild_id]
            for k in to_remove:
                del watches[k]
        if to_remove:
            await ctx.send(f"Removed {len(to_remove)} watch(es).")
        elif matching:
            places = ", ".join(sorted({self._where(w.get("guild_id")) for w in matching.values()}))
            await ctx.send(
                f"You don't have that watch here — it's set up in: {places}. "
                f"Run this there, or use `{ctx.clean_prefix}appletv unwatch {item_id} all`."
            )
        else:
            await ctx.send("You aren't watching that.")

    @appletv.command(name="list")
    async def _list(self, ctx: commands.Context) -> None:
        """List the items you're watching.

        In a server this shows only that server's watches; in DMs it shows all of them.
        """
        watches = list((await self.config.user(ctx.author).watches()).values())
        if ctx.guild:
            watches = [w for w in watches if w.get("guild_id") == ctx.guild.id]
        if not watches:
            await ctx.send(
                ("You aren't watching anything in this server. " if ctx.guild else "You aren't watching anything. ")
                + f"Try `{ctx.clean_prefix}appletv search`."
            )
            return
        lines = []
        for w in sorted(watches, key=lambda w: (w["title"].lower(), w.get("guild_id") or 0)):
            tgt = "sale" if w.get("target") is None else f"{w['target']:.2f}"
            now = "n/a" if w.get("last_price") is None else f"{w['last_price']:.2f}"
            low = "n/a" if w.get("low") is None else f"{w['low']:.2f}"
            where = "" if ctx.guild else f" | alerts: {self._where(w.get('guild_id'))[:25]}"
            lines.append(
                f"{w['title'][:40]}\n  id {w['id']} | {w['country'].upper()} {w['quality'].upper()} "
                f"| now {now} | low {low} | target {tgt}{where}"
            )
        for page in pagify("\n".join(lines), delims=["\n\n", "\n"], page_length=1900):
            await ctx.send(box(page))

    @appletv.command()
    @commands.cooldown(1, 300, commands.BucketType.user)
    async def check(self, ctx: commands.Context) -> None:
        """Check your watched items right now."""
        async with ctx.typing():
            sent = await self.run_checks(only_user=ctx.author.id)
        await ctx.send(f"Checked. {sent} new alert(s) sent." if sent else "Checked — nothing new at your targets.")

    @appletv.command()
    async def country(self, ctx: commands.Context, code: str) -> None:
        """Set your store country (two-letter code, e.g. us, gb, ca, au).

        Affects new searches and watches; existing watches keep their store.
        """
        code = code.lower()
        if len(code) != 2 or not code.isalpha():
            await ctx.send("Use a two-letter country code like `us` or `gb`.")
            return
        await self.config.user(ctx.author).country.set(code)
        await ctx.send(f"Store set to {code.upper()}.")

    # ---------------------------------------------------------------- admin

    @commands.group()
    async def appletvset(self, ctx: commands.Context) -> None:
        """Configure Apple TV price alerts."""

    @appletvset.command()
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def channel(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None) -> None:
        """Set the channel for alerts on watches created in this server.

        Leave empty to unset it; those watches' alerts then fall back to DMs.
        Watches people create in DMs with the bot are unaffected.
        """
        await self.config.guild(ctx.guild).channel.set(channel.id if channel else None)
        await ctx.send(
            f"Alerts for watches created in this server will be posted in {channel.mention}."
            if channel else "Alert channel unset; alerts for this server's watches will be sent by DM."
        )

    @appletvset.command()
    @commands.is_owner()
    async def interval(self, ctx: commands.Context, minutes: int) -> None:
        """How often to check prices (minutes, minimum 30)."""
        minutes = max(MIN_INTERVAL_MIN, minutes)
        await self.config.interval.set(minutes)
        if self._task:
            self._task.cancel()
        self._task = asyncio.create_task(self._loop())
        await ctx.send(f"Prices will be checked every {minutes} minutes.")

    @appletvset.command()
    @commands.is_owner()
    async def stats(self, ctx: commands.Context) -> None:
        """Show how many items are being watched."""
        users = await self.config.all_users()
        total = sum(len(d.get("watches", {})) for d in users.values())
        unique = {(w["country"], w["id"]) for d in users.values() for w in d.get("watches", {}).values()}
        interval = await self.config.interval()
        await ctx.send(
            f"{total} watches from {sum(1 for d in users.values() if d.get('watches'))} users "
            f"({len(unique)} unique items). Checking every {interval} minutes."
        )
