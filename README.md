# Stock Watchlist Bot

A Telegram bot that watches Flipkart and Amazon product pages and tells
you the moment something becomes available. The recommended setup runs
continuously on your own machine (a home PC, Raspberry Pi, or small VPS);
an optional GitHub Actions workflow can run it in the cloud instead.

## How it works

1. **You register a product by chatting with your own bot**: paste a
   Flipkart or Amazon product link, then send your delivery pincode in a
   follow-up message. The bot replies with a confirmation and starts
   tracking it.
2. A runner executes `monitor.py` once per interval (default **60
   seconds**), which:
   - Polls Telegram for any new messages and turns them into watchlist
     registrations or `/list` / `/remove` commands (see below).
   - Opens each tracked product in Playwright Chromium, tries to apply the
     saved pincode, and reads **general** stock/price from multiple
     signals (Buy Now / Add to Cart vs. Sold Out / Notify Me /
     Unavailable) — never a single fragile check. See "Pincode accuracy"
     below for what this does and doesn't confirm about your specific
     location.
   - Notifies you on Telegram only when a product's status or price
     actually changes, never on every run.
3. There is no server and no database. `watchlist.json` and
   `bot_state.json` (the Telegram offset + anything pending a pincode)
   hold all state. In local mode they are updated in place; the optional
   GitHub workflow commits them back to the repo after each run.

## Conversation flow

```
You:  https://www.flipkart.com/.../p/itmXXXX
Bot:  Got the link. Now send me your pincode for this product.
You:  201301
Bot:  Got it! Tracking this flipkart product at pincode 201301.
      I'll notify you here when it's available.
```

You can also send the link and pincode in one message. Sending a link
from an unsupported store gets an explicit rejection rather than silence.
Sending a pincode with nothing pending gets told to send a link first.
A pending link expires after 30 minutes if no pincode follows.

### Managing products from Telegram

| Command | What it does |
|---|---|
| send a product link | Starts tracking it (then send the pincode) |
| `/list` | Show every tracked product with its number, status, and price |
| `/remove 2` | Stop tracking product number 2 from the latest `/list` |
| `/remove <product-id>` or `/remove <url>` | Remove that specific product |
| `/remove all` | Remove everything |
| `/help` | Show the command list |

Example:

```
You:  /list
Bot:  1. HP OMEN 16 ... FLIPKART · OUT_OF_STOCK · ₹1,38,029
      2. Sony PlayStation Gift Card AMAZON · IN_STOCK · ₹3,999.00

You:  /remove 1
Bot:  Removed HP OMEN 16 ...
```

Using the bot is safer than editing `watchlist.json` by hand: it validates
the link, extracts the product id, and keeps the chat id consistent. If
you do edit the file manually, stop the watcher first (otherwise its next
save can overwrite your edit).

Only messages from the `CHAT_ID` configured below are processed — anyone
else messaging the bot is ignored.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
cp .env.example .env   # fill in BOT_TOKEN and CHAT_ID
```

### One-time login (local only, optional)

```bash
python login.py
```

Opens a real browser window against `profile/` (gitignored) so you can
log in to Flipkart/Amazon if you want a warmer session. Neither stock
nor price reading actually requires being logged in.

### Run a single check

```bash
python monitor.py
```

### Run continuously (recommended)

```bash
python run_forever.py
```

This starts one full cycle every `CHECK_INTERVAL` seconds (set to `60` in
`.env` for 1-minute checks). If a cycle takes longer than the interval,
the next one starts immediately after it instead of overlapping.

To keep it running in the background and restart it after crashes/login,
use a systemd **user** service:

```ini
# ~/.config/systemd/user/stockscout.service
[Unit]
Description=StockScout Telegram monitor
After=network-online.target

[Service]
Type=simple
WorkingDirectory=%h/StockScout
ExecStart=%h/StockScout/.venv/bin/python %h/StockScout/run_forever.py
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now stockscout
loginctl enable-linger "$USER"   # keep running when you are logged out
journalctl --user -u stockscout -f
```

Adjust `WorkingDirectory` / `ExecStart` if the repo is not at
`~/StockScout`.

## Configuration (`.env`)

| Variable | Purpose |
|---|---|
| `BOT_TOKEN` | Telegram bot token |
| `CHAT_ID` | The only chat the bot will accept registrations from |
| `CHECK_INTERVAL` | Seconds between cycles in local mode (default `60`) |
| `HEADLESS` | `true`/`false` — run Chromium headless |

Product links and pincodes are **not** environment variables anymore —
they're submitted via Telegram and stored in `watchlist.json`.

## Optional: GitHub Actions

Local mode is recommended: it is reliable, it can check every minute, and
a residential IP avoids most of Amazon's datacenter blocks. GitHub
Actions remains available as a **manual** fallback
(`workflow_dispatch`); it has no cron trigger so it cannot race the local
watcher. Do not run both at the same time — they would overwrite each
other's state and send duplicate notifications.

If you do want cloud checks:

- Make the repo **public** if you want unlimited Actions minutes. On a
  private repo, each Playwright run is billed as one or two minutes, so a
  5-minute schedule burns through the ~2000 free private minutes/month in
  a few days; even hourly is the practical limit.
- Add repository secrets `BOT_TOKEN` and `CHAT_ID`.
- Re-add a `schedule` trigger to `.github/workflows/monitor.yml`.
- Expect delays: GitHub's scheduled runs are **best-effort** and are
  frequently delayed by many minutes (sometimes hours) under load. A
  5-minute cron is not a guarantee of a 5-minute check.
- Amazon frequently returns CAPTCHA/block pages to GitHub-hosted runner
  IPs. The checker reports `UNKNOWN` for those runs instead of a false
  stock alert, so Amazon coverage in the cloud is spotty.

The workflow still commits `watchlist.json`/`bot_state.json` back to the
repo after each run (rebasing and retrying once if another run pushed in
between). On repeated per-product failures, a screenshot is uploaded as
a workflow artifact and a Telegram error is sent.

## Pincode accuracy: general availability only, not location-confirmed

You submit a pincode when registering a product, and the bot tries to
apply it (`apply_pincode`), but **Flipkart's guest address picker doesn't
work in an automated browser** — it's a map-search widget that never
returns location suggestions for a headless session, and there's no URL
parameter that bypasses it either. As a result, notifications reflect
**general product availability** (Buy Now/Add to Cart visible vs. Sold
Out/Notify Me/Unavailable) — not confirmed delivery to your exact
pincode.

Two important consequences of this:
- Flipkart shows a generic "Not deliverable at your location" message to
  *any* guest session with no confirmed address, regardless of whether
  the product would actually ship anywhere. The checker ignores this
  message unless `apply_pincode` actually confirmed it applied (tracked
  per-entry as `pincode_applied` in `watchlist.json`) — otherwise a
  perfectly in-stock product would falsely report `OUT_OF_STOCK` forever.
- If you want delivery confirmed to your real address, run `login.py`
  locally, log into your actual Flipkart account, and save your address.
  Local runs (on your own machine) will then reflect your real saved
  address. This does **not** carry over to GitHub Actions, since a
  logged-in browser profile can't be committed to the repo.

## Amazon is less reliable than Flipkart

Amazon aggressively rate-limits and CAPTCHAs automated traffic, especially
from shared datacenter IPs like GitHub-hosted runners. The Amazon checker
detects captcha/block pages and degrades to `UNKNOWN` (logged, never
notified as a false stock change) rather than guessing. Local/residential
runs work far better; from GitHub Actions expect frequent Amazon gaps.
Flipkart checks are steadier in both modes.

## Project layout

```
app/
  stores/
    base.py      StoreChecker interface (extract_product_id, apply_pincode, get_stock_status, validate)
    flipkart.py   Flipkart PID extraction + multi-signal stock/price detection
    amazon.py     Amazon ASIN extraction + captcha-aware stock/price detection
  browser.py      BrowserSession: one persistent Chromium context per run
  telegram.py     Telegram Bot API: sendMessage/getUpdates + notify_* helpers
  telegram_bot.py Chat flow: add via link+pincode, /list, /remove
  watchlist.py    Typed helpers over watchlist.json
  jsonstore.py    Generic JSON load/save
  config.py       Loads and validates .env
  logger.py       Shared structured logging
monitor.py        One cycle: poll Telegram -> check every entry -> notify -> save
run_forever.py    Local loop: run one cycle every CHECK_INTERVAL seconds
login.py          Optional one-time local helper to warm up the persistent profile
```
