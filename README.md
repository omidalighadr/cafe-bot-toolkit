<div align="center">

# ☕ Cafe Bot Toolkit

**A configurable Persian Telegram bot for cafe customer relationships and loyalty.**

Customer records · Orders · Anonymous feedback · Discounts · Messaging

</div>

Use the toolkit as a starting point for your own cafe or integrate the reusable
Python modules into an existing application. The demonstration configuration
contains fictional menu entries and prices. Each deployment supplies its own
business details, Telegram bot credentials and administrator IDs.

## What you can build

| Feature | Behavior |
| --- | --- |
| Customer records | Register and find customers by name or normalized phone number. |
| Visits and orders | Record visit dates, order descriptions, quantities and total amounts. |
| Loyalty | Rank customers and define eligibility by visits within a configurable period. |
| Feedback | Receive suggestions and anonymous messages, close conversations and send replies. |
| Discounts | Issue percentage or fixed-amount codes with expiry and redemption limits. |
| Messaging | Preview individual or selected group messages, confirm delivery and track outcomes. |
| Customer club | Link a Telegram account using its shared contact and manage message preferences. |
| Menu | Render configurable categories, descriptions and prices in Persian. |
| Backups | Use SQLite backups with integrity checks and remove anonymous routing IDs from backup copies. |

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
| `menu` | Section keys, titles, list of named items and prices, optional section note |

## Reuse the implementation

| Module | Responsibility |
| --- | --- |
| `bot.py` | Telegram interaction, administrator authorization and feature workflows |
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
| Messaging | `selection`, `preview`, `deliver`, `campaign_detail` | `Store.draft_campaign`, campaigns, deliveries |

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
before relying on them.

## Development

```sh
python -B -m unittest discover -s tests -v
```

The tests use synthetic customer records and a fake Telegram adapter. They do
not contact Telegram or require real credentials.

Released under the [MIT License](LICENSE).
