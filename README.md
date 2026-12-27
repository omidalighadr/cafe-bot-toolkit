<div align="center">

# ☕ Cafe Bot Toolkit

**A configurable Persian Telegram bot for cafe customer relationships and loyalty.**

Customer records · Orders · Feedback · Discounts · Messaging

[![Toolkit checks](https://github.com/omidalighadr/cafe-bot-toolkit/actions/workflows/ci.yml/badge.svg)](https://github.com/omidalighadr/cafe-bot-toolkit/actions/workflows/ci.yml)

</div>

Use the toolkit as a starting point for your own cafe or integrate the reusable
Python modules into an existing application. The demonstration configuration
contains fictional menu entries and prices. Each deployment supplies its own
business details, Telegram bot credentials and administrator IDs.

![Offline preview of customer, loyalty and administrator screens using fictional data](docs/demo-preview.png)

The preview renders the toolkit’s actual message text and keyboard labels with synthetic data.

## What you can build

| Feature | Behavior |
| --- | --- |
| Customer records | Register, search and remove customer records after administrator confirmation. |
| Visits and orders | Record visit dates, order descriptions, quantities and total amounts. |
| Loyalty | Rank customers and define eligibility by visits within a configurable period. |
| Feedback | Receive suggestions and anonymous messages, close conversations and send replies. |
| Discounts | Issue percentage or fixed-amount codes with expiry and redemption limits. |
| Messaging | Preview and queue individual or group messages, process opt-outs between sends, retry rate-limited deliveries and track outcomes. |
| Customer club | Link a Telegram account using its shared contact and manage message preferences. |
| Menu | Render configurable categories, descriptions and prices in Persian. |
| Backups | Use SQLite backups with integrity checks, optional retention and removal of anonymous routing IDs from backup copies. |

## Requirements

- Python 3.10+ on macOS or Linux (the polling entry point uses POSIX file locking).
- A Telegram bot token from [BotFather](https://t.me/BotFather).
- Your own numeric Telegram administrator ID.
- SQLite, included with Python.

## Quick start

```sh
git clone https://github.com/omidalighadr/cafe-bot-toolkit.git
cd cafe-bot-toolkit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp config.example.json config.json
cp .env.example .env
chmod 600 .env config.json
```

Edit `config.json` with your own cafe name, menu, currency and loyalty policy.
Edit `.env` with the token for your own bot and a comma-separated list of
numeric administrator IDs. Then run:

```sh
source .env
python bot.py
```

Open your bot in Telegram and send `/start`. The administrator menu appears
only for configured administrator IDs in private chats. For another
configuration file, use `python bot.py --config path/to/config.json`.

## Customize your cafe

The supplied example uses Persian menus and Iran's Solar Hijri calendar.
Amounts are whole numbers in the currency specified in your configuration.
A price of `null` displays an invitation to ask for the current price.

| JSON field | Purpose |
| --- | --- |
| `cafe_name` | Cafe name in customer and administrator messages |
| `currency` | Display label for amounts |
| `loyalty_visits` | Minimum visits to qualify as loyal |
| `loyalty_days` | Rolling eligibility period in days |
| `backup_retention_days` | Age in days for automatic cleanup of toolkit backups. Zero or omitted disables cleanup. |
| `menu` | Section keys, titles, list of named items and prices, optional section note |

## Reuse the implementation

| Module | Responsibility |
| --- | --- |
| `bot.py` | Polling, update handling, public menus and bot composition |
| `handlers/router.py` | Callback validation and administrator routing |
| `handlers/customers.py` | Customer records, visits, orders and loyalty views |
| `handlers/discounts.py` | Discount creation, redemption and history |
| `handlers/campaigns.py` | Campaign queue, previews, consent checks and delivery |
| `handlers/feedback.py` | Suggestions, anonymous feedback and replies |
| `storage.py` | SQLite schema, transactions, customer search, rankings, discounts, campaigns and backups |
| `cafe_menu.py` | Menu rendering |
| `settings.py` | Business configuration validation |
| `calendar_fa.py` | Persian numbers and date conversion |
| `telegram_api.py` | Telegram API adapter with sanitized errors |

The workflows in `CafeBot` accept an API adapter and store. This lets you reuse
the persistence and domain operations separately or substitute a test adapter.
For instance, construct a store with your chosen eligibility settings:

```python
from pathlib import Path
from settings import load_settings
from storage import Store

settings = load_settings("config.json")
store = Store(
    Path("data") / "cafe.sqlite3",
    loyalty_visits=settings.loyalty_visits,
    loyalty_days=settings.loyalty_days,
)
try:
    for customer in store.rank(loyal=True):
        print(customer["id"])
finally:
    store.close()
```

### Feature entry points

| Feature | Workflow methods in `CafeBot` | Persistence |
| --- | --- | --- |
| Customer lookup and profiles | `customers`, `profile`, `admin_text` | `Store.customer`, `Store.rank`, customers |
| Visits and orders | `visits`, `visit`, `create_visit`, `admin_text` | visits, orders |
| Feedback | `feedback_text`, `feedback_card`, `admin_callback` | feedback, feedback_replies |
| Discounts | `discount_list`, `redeem_preview`, `admin_text` | `Store.discounts`, `Store.redeem` |
| Messaging | `selection`, `preview`, `deliver`, `process_campaign_delivery`, `campaign_detail` | `Store.draft_campaign`, campaigns, deliveries |

Use `CafeBot.handle(update)` as the normal Telegram entry point. The
workflow methods expect the associated session and authorization checks, so
integrations should either route through that entry point or enforce their
own administrator policy before using the underlying store.

See `tests/test_bot.py` for examples of customer registration, visit and
order recording, feedback, campaign confirmation and discount redemption using
an in-memory Telegram adapter and a temporary SQLite database.

## Privacy and operations

- Store customer information only with an appropriate basis and make
  messaging opt-in explicit. Promotional delivery checks the linked account
  and current consent. Customers can opt out from the club menu.
- Anonymous feedback hides sender identity from the administrator's Telegram
  message. The live database temporarily stores a routing ID to allow replies
  until the conversation is closed. Anonymous routing is removed from backups.
- Restrict access to local settings, databases, logs and backups. Keep them out
  of source control. The supplied ignore file excludes typical runtime files.
- Keep the bot process running for live responses. Stop it before running a
  manual backup or restoring data.

```sh
python bot.py --backup
```

Backups are stored locally under `backups/`. Automatic backups are created while
the bot is running. Copy backups to suitable private storage and verify a restore
before relying on them. The example configuration keeps 30 days of the
toolkit's dated backup files. The newest backup is always retained. Existing
configurations that omit the retention setting continue to keep their backups.

Administrators can delete a customer via the profile after confirming the
operation. The customer record, visits, orders, discounts, redemptions and
associated delivery records are removed. Existing backup copies age out
according to the configured retention policy. Independent feedback
conversations have their own lifecycle.

Feedback submissions are limited to three per chat within a rolling
five-minute window. The short-lived counter is held in memory and resets
when the process restarts.

## Campaign delivery

A confirmation queues a campaign in SQLite. The polling process handles
incoming updates and sends at most one recipient per polling iteration.
The linked account and marketing consent are checked before that send;
revoking consent skips subsequent queued deliveries. A delivery already in
flight may still arrive.

A Telegram 429 response is retried after its supplied delay. Pending
deliveries resume after a restart. A delivery interrupted while in flight is
recorded as unknown, avoiding an automatic duplicate send. Administrators
can cancel unsent recipients and view the campaign history.

## Run in Docker

Build the image locally, create private data and backup directories, and
export the same credentials as in the quick start. The host UID and GID
allow the non-root process to access your mounted files on Linux and macOS.

```sh
docker build -t cafe-bot-toolkit .
mkdir -p data backups
chmod 700 data backups
source .env
docker run --rm --user "$(id -u):$(id -g)" \
  --env TELEGRAM_BOT_TOKEN --env TELEGRAM_ADMIN_IDS \
  --mount "type=bind,src=$PWD/config.json,dst=/app/config.json,readonly" \
  --mount "type=bind,src=$PWD/data,dst=/app/data" \
  --mount "type=bind,src=$PWD/backups,dst=/app/backups" \
  cafe-bot-toolkit
```

Use a single polling process per bot and data directory.

## Development

```sh
python -m pip install -r requirements-dev.txt
ruff check .
ruff format --check .
python -B -m unittest discover -s tests -v
```

The GitHub Actions workflow runs lint, format and tests on Python 3.10 and
3.12, and builds and smoke-tests the Docker image.

The tests use synthetic customer records and a fake Telegram adapter. They do
not contact Telegram or require real credentials.

Released under the [MIT License](LICENSE).
