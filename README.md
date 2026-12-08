# AppleTVDeals — Red-DiscordBot cog

Watches Apple TV (iTunes Store) **purchase** prices for movies, movie bundles / box sets, TV seasons and complete-series TV sets, and alerts you when one goes on sale or drops to your target price.

Prices come from Apple's public iTunes Lookup API (no key needed). Apple TV and iTunes share the same storefront and prices.

## Install

```
[p]addpath C:\Users\Zach\Development\appletv-cog
[p]load appletvdeals
```
(Or push this repo somewhere and use `[p]repo add` / `[p]cog install`.)

## Usage

| Command | What it does |
|---|---|
| `[p]appletv search <movie\|bundle\|tv> <query>` | Search the store; each result shows its ID and SD/HD prices. `bundle` covers movie box sets **and** complete-series TV sets (Apple files those as TV seasons, e.g. "Rick and Morty, Season 1 - Season 9") |
| `[p]appletv price <id or link>` | Current price of one item |
| `[p]appletv watch <id or link> <price\|sale> [hd\|sd]` | Alert at or below `price`, or on any drop (`sale`). Quality defaults to HD (includes 4K) |
| `[p]appletv list` | Your watches with current price, lowest price seen and target. In a server: that server's watches. In DMs: all of them, with where each one alerts |
| `[p]appletv unwatch <id> [all]` | Stop watching here (this server or your DMs); `all` removes it everywhere |
| `[p]appletv check` | Check your watches now (5-minute cooldown) |
| `[p]appletv country <cc>` | Your store country (`us`, `gb`, `ca`, …) |
| `[p]appletvset channel [#channel]` | *(Admin)* Channel for alerts on watches created in this server; pings the user |
| `[p]appletvset interval <minutes>` | *(Owner)* How often to check; default 360, minimum 30 |
| `[p]appletvset stats` | *(Owner)* Watch counts |

Example:
```
[p]appletv search bundle lord of the rings
[p]appletv watch 1537502630 9.99
```

## Where alerts go

Each watch alerts where it was created:

- **Watch created in a server** → posted in that server's alert channel, pinging you. If the server has no alert channel set, the channel was deleted, or you've left the server, the alert comes by DM instead so it isn't lost.
- **Watch created in a DM with the bot** → sent by DM.

You can watch the same item in several places at once (e.g. in your DMs and in two servers); each is a separate watch with its own target.

## How alerts work

- Each check looks up all watched items in batches (one request per ~150 items per country).
- You get one alert when the price reaches your target. You get another only if the price drops further, or if it goes back above target and then drops again.
- `sale` mode alerts when the price falls below the highest price seen since you started watching.

## Limitations

- `tv.apple.com` links use internal IDs that the public API doesn't accept. Use `search` or an `itunes.apple.com/.../id123` link instead.
- Apple's search endpoint is sometimes flaky for single movies. Lookups by ID are reliable.
- Only purchase prices are tracked, not rentals or Apple TV+ subscription content.
