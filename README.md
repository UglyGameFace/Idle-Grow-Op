# 🌿 Stoney Baloney — Idle Grow Op

An endless idle growing game that lives entirely inside Discord — there is no finish line: levels and prestige stack forever, and every milestone ladder always has a next rung. Plant seeds, watch them grow in real time while you're away, harvest, process concentrates in the lab, and sell into a live market where every strain's price moves on its own. No typing commands in the dark — the whole game runs from one button-driven panel: `/idle`.

**[➕ Add Stoney Baloney to your server](INVITE_LINK_HERE)**
<!-- Server owners: replace INVITE_LINK_HERE with your bot's invite URL
     (Discord Developer Portal → your application → OAuth2 → URL Generator,
     scopes: bot + applications.commands). -->

## How it plays

1. **`/idle`** — the only command there is. It opens the panel, and the panel is the whole game: every action is a button.
2. **`/idle`** — your home panel. Plant, harvest, sell, cook, gamble, and manage your crew from buttons.
3. **Grow** — 15 strains from 5-minute Schwag to the 15-hour Durban Poison. Plants mature on real timestamps, so your crop is ready when you come back — and the game tells you what finished while you were gone.
4. **Sell smart** — every strain has its own street price that drifts, surges, and crashes every 15 minutes (the panel's Market page). Sell into a surge; plant what's climbing.
5. **Level up** — XP, daily quests, a daily reward with streaks, and 38 achievements across ladders that climb into the years (Prestige 50, $1B earned, Level 200). At level 50, **prestige**: reset for a permanent +5% per prestige level on sales and lab payouts — uncapped, stacking forever.
6. **Go hands-free** — the Grow Crew (level 25) harvests, replants, and collects the lab for you.
7. **Get rich or get robbed** — dirty cash from crime needs laundering, rivals can steal from you, and the casino is always open.

## Features

- **Farming** — 15 strains, pots and yield gear, weather that changes growth and prices
- **Lab** — turn flower into wax, shatter, rosin, live resin, and diamonds; the product is worth what the flower was — top-shelf flower makes top-shelf concentrates
- **Live market** — per-strain prices with surges and crashes, market-wide boom/crash events, world announcements when something big moves
- **Economy** — clean & dirty cash, laundering, player auctions with full escrow, transfers
- **Progression** — levels, daily quests, daily streaks, 38 achievements, prestige, Grow Crew automation
- **Seasons** — four themed seasons a year (Spring Grow-Off, Summer Blaze, Harvest Fest, Winter Frost Grow), each with a spotlight strain selling at +25% and its own goals and rewards; a returning season can be earned again every year
- **Crews & turf** — crew bank, crew heists, raids, and district turf wars decided by crew power (levels, not headcount)
- **Crime** — stealing with real defenses (guard dog, cameras), solo & crew heists, heat and jail
- **Casino** — blackjack, slots, roulette, wheel, crash, dice, coinflip, hi-lo, keno, cups, and rock-paper-scissors, with leaderboards
- **Pager DMs** — get pinged when plants are ready or lab batches finish (you control the alerts)
- **Welcome back** — return after a break and the panel opens with what grew, finished, and is waiting

## For server owners

**Zero setup required.** A new server starts in **Solo Grow** mode: every player gets a private save and the full game works immediately — no configuration, no shared economy to moderate.

When you're ready, open **`/idle` → Settings → Server Setup** to pick a game channel and an announcement channel, and choose a world mode:

| Mode | What it means |
| --- | --- |
| 🔒 **Solo Grow** | Private per-player saves. No stealing, no shared economy. (Default for new servers.) |
| 🏙️ **Server World** | One shared economy for your server: auctions, crews, turf wars, stealing. |
| 🌍 **Open World** | Your players join the cross-server shared economy. |
| 🔀 **Player Choice** | Each player picks Solo or Open for themselves (7-day cooldown to switch). |

The bot needs only four channel permissions: **View Channel, Send Messages, Embed Links, Read Message History**. Server Setup includes a permission health check that tells you if anything is missing.

Existing servers from before world modes keep their shared Server World automatically — nobody's save moves or resets.

## Spread the word

Posting about the game somewhere? Here's a ready-made blurb:

> 🌿 **Stoney Baloney — Idle Grow Op** 🌿
> A full idle growing game inside Discord. Plant 15 strains, harvest in real time, cook concentrates, and sell into a live market where prices surge and crash every 15 minutes. Run a crew, hold your turf, rob your rivals, launder the cash, and prestige at level 50 — all from one button panel, no command spam.
> Works solo with zero setup, or flip your server to a shared world and compete. One command — `/idle` — and buttons for everything else.

## Under the hood

Python 3.11 · discord.py · guild-scoped PostgreSQL (Neon) with atomic saves · per-scope locking · 520+ automated tests covering the economy, PvP settlement, auctions, casino escrow, and persistence contracts. Every change ships through CI and is verified live before it's called done.
