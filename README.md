# AppleTVDeals — Red-DiscordBot cog

Watches Apple TV (iTunes Store) **purchase** prices for movies, movie | `[p]appletv search <movie|bundle|tv> <query>` | Search the store; each result shows its ID and SD/HD prices. `bundle` covers movie box sets **and** complete-series TV sets (Apple files those as TV seasons, e.g. "Rick and Morty, Season 1 - Season 9") |s / box sets, and TV seasons, and alerts you when one goes on sale or drops to your target price.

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
| `[p]appletv search <movie|bundle|tv> <query>` | Search the store; each result shows its ID and SD/HD prices. `bundle` covers movie box sets **and** complete-series TV sets (Apple files those as TV seasons, e.g. "Rick and Morty, Season 1 - Season 9") |\|bundle\|tv> <query>` | Search the store; each result shows its ID and SD/HD prices |
| `[p]appletv price <id or link>` | Current price of one item |
| `[p]appletv watch <id or link> <price\|sale> [hd\|sd]` | Alert at or below `price`, or on any drop (`sale`). Quality defaults to HD (includes 4K) |
| `[p]appletv list` | Your watches with current price, lowest price seen and target |
| `[p]appletv unwatch <id>` | Stop watching |
| `[p]appletv check` | Check your watches now (5-minute cooldown) |
| `[p]appletv country <cc>` | Your store country (`us`, `gb`, `ca`, …) |
| `[p]appletv dm <true\|false>` | Always get alerts by DM |
| `[p]appletvset channel [#channel]` | *(Admin)* Post alerts for this server in a channel, pinging the user |
| `[p]appletvset interval <minutes>` | *(Owner)* How often to check; default 360, minimum 30 |
| `[p]appletvset stats` | *(Owner)* Watch counts |

Example:
```
[p]appletv search | `[p]appletv search <movie|bundle|tv> <query>` | Search the store; each result shows its ID and SD/HD prices. `bundle` covers movie box sets **and** complete-series TV sets (Apple files those as TV seasons, e.g. "Rick and Morty, Season 1 - Season 9") | lord of the rings
[p]appletv watch 1537502630 9.99
```

## How alerts work

- Each check looks up all watched items in batches (one request per ~150 items per country).
- You get one alert when the price reaches your target. You get another only if the price drops further, or if it goes back above target and then drops again.
- `sale` mode alerts when the price falls below the highest price seen since you started watching.

## Limitations

- `tv.apple.com` links use internal IDs that the public API doesn't accept. Use `search` or an `itunes.apple.com/.../id123` link instead.
- Apple's search endpoint is sometimes flaky for single movies. Lookups by ID are reliable.
- Only purchase prices are tracked, not rentals or Apple TV+ subscription content.
