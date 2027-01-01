"""Configurable Persian Telegram cafe management bot."""

import argparse
import fcntl
import logging
import os
import sqlite3
import time
from pathlib import Path

from cafe_menu import section_text
from handlers.campaigns import CampaignHandlers
from handlers.common import ADMIN, MENU, keyboard
from handlers.customers import CustomerHandlers
from handlers.discounts import DiscountHandlers
from handlers.feedback import FeedbackHandlers
from handlers.router import Router, callback_parts
from settings import load_settings
from storage import Store, normalize_phone, now
from telegram_api import Telegram, TelegramError

ROOT = Path(__file__).resolve().parent


class CafeBot(
    Router, CustomerHandlers, DiscountHandlers, CampaignHandlers, FeedbackHandlers
):
    def __init__(self, api, store, admins, settings):
        self.api = api
        self.store = store
        self.admins = set(admins)
        self.settings = settings
        self.update_id = 0
        self.feedback_attempts = {}

    def send(self, chat, text, *rows):
        self.api.send(chat, text, keyboard(*rows) if rows else None)

    def main(self, chat):
        self.store.clear_session(chat)
        rows = [
            [("📖 منوی کافه", "cafemenu")],
            [("💬 پیشنهادات", "suggest"), ("🤫 حرف ناشناس", "anonymous")],
            [("🎁 باشگاه مشتریان", "club")],
        ]
        if chat in self.admins:
            rows.append([("🔐 پنل مدیریت", "admin")])
        self.send(chat, self.settings.welcome, *rows)

    def cafe_menu(self, chat):
        self.store.clear_session(chat)
        buttons = [
            (section["title"], f"cafesection:{key}")
            for key, section in self.settings.menu.items()
        ]
        rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
        self.send(
            chat,
            f"📖 منوی {self.settings.cafe_name}\nقیمت‌ها به {self.settings.currency} است.",
            *rows,
            [MENU],
        )

    def cafe_section(self, chat, key):
        if key not in self.settings.menu:
            self.cafe_menu(chat)
            return
        self.store.clear_session(chat)
        self.send(
            chat,
            section_text(self.settings.menu[key], self.settings.currency),
            [("↩️ منوی کافه", "cafemenu"), MENU],
        )

    def admin(self, chat):
        self.store.clear_session(chat)
        self.send(
            chat,
            f"🔐 پنل مدیریت {self.settings.cafe_name}",
            [("➕ ثبت مشتری", "newcustomer"), ("🔍 جست‌وجوی مشتری", "search")],
            [("👥 فهرست مشتریان", "list:0"), ("💌 صندوق پیام‌ها", "feedback:0")],
            [("🎁 باشگاه مشتریان", "adminclub")],
            [MENU],
        )

    def club_admin(self, chat):
        self.store.clear_session(chat)
        self.send(
            chat,
            "🎁 مدیریت باشگاه مشتریان",
            [("🏆 رتبه‌بندی", "list:0"), ("⭐ مشتریان وفادار", "loyal:0")],
            [("📣 پیام گروهی", "select:0"), ("🎟 تأیید تخفیف", "redeemcode")],
            [("📜 تاریخچه پیام‌ها", "campaigns:0")],
            [ADMIN, MENU],
        )

    def prompt(self, chat, step, data, text, back=MENU):
        self.store.set_session(chat, step, data)
        self.send(chat, text, [back, MENU] if back != MENU else [MENU])

    def callback(self, chat, command, user):
        parts = callback_parts(command)
        action = parts[0]
        if action == "home":
            self.main(chat)
        elif action == "cafemenu":
            self.cafe_menu(chat)
        elif action == "cafesection":
            self.cafe_section(chat, parts[1] if len(parts) > 1 else "")
        elif action in ("suggest", "anonymous"):
            anonymous = action == "anonymous"
            notice = (
                "هویتت برای مدیر نمایش داده نمی‌شود. ربات برای رساندن پاسخ تا زمان بسته شدن گفتگو، شناسه را محرمانه نگه می‌دارد."
                if anonymous
                else "پیشنهادت همراه نام یا حساب تلگرامت برای مدیریت ارسال می‌شود."
            )
            self.prompt(chat, action, {}, notice + "\n\nحرفت رو به‌صورت متن بنویس. ☕")
        elif action == "club":
            self.public_club(chat)
        elif action == "link":
            self.store.set_session(chat, "link")
            self.api.send(
                chat,
                "برای اتصال حساب، شماره تلگرام خودت را با دکمه زیر به اشتراک بگذار.",
                {
                    "keyboard": [
                        [{"text": "📱 تأیید شماره من", "request_contact": True}],
                        [{"text": "🏠 منوی اصلی"}],
                    ],
                    "resize_keyboard": True,
                    "one_time_keyboard": True,
                },
            )
        elif action == "opt":
            value = int(parts[1])
            if value not in (0, 1):
                raise ValueError("گزینه نامعتبر است.")
            if not self.store.one("SELECT id FROM customers WHERE telegram_id=?", chat):
                self.public_club(chat)
                return
            self.store.write(
                "UPDATE customers SET marketing_opt_in=?,marketing_changed_at=? WHERE telegram_id=?",
                value,
                now(),
                chat,
            )
            self.send(
                chat,
                "✅ دریافت پیام‌های باشگاه " + ("فعال شد." if value else "لغو شد."),
                [("↩️ باشگاه", "club"), MENU],
            )
        elif action == "mydiscounts":
            c = self.store.one("SELECT * FROM customers WHERE telegram_id=?", chat)
            if not c:
                self.public_club(chat)
                return
            self.discount_list(
                chat, c["id"], True, int(parts[1]) if len(parts) > 1 else 0
            )
        elif chat not in self.admins:
            self.main(chat)
        else:
            self.admin_callback(chat, action, parts)

    def message(self, chat, user, message):
        step, data = self.store.session(chat)
        contact = message.get("contact")
        text = message.get("text", "").strip()
        if text.startswith("/start") or text in ("/menu", "🏠 منوی اصلی", "/cancel"):
            if step == "link":
                self.api.send(
                    chat, "به منوی اصلی برمی‌گردیم.", {"remove_keyboard": True}
                )
            self.main(chat)
            return
        if text == "/admin":
            if chat in self.admins:
                self.admin(chat)
            else:
                self.main(chat)
            return
        if text == "/cafe_menu":
            if step == "link":
                self.api.send(chat, "📖 منوی کافه", {"remove_keyboard": True})
            self.cafe_menu(chat)
            return
        if step == "link" and contact:
            if contact.get("user_id") != chat:
                raise ValueError("لطفاً شماره حساب خودت را با دکمه تأیید شماره بفرست.")
            self.store.connect_customer(
                normalize_phone(contact["phone_number"]), chat, user.get("username")
            )
            self.api.send(
                chat, "✅ حساب تلگرام به پرونده‌ات وصل شد.", {"remove_keyboard": True}
            )
            self.public_club(chat)
            return
        if not text:
            self.send(chat, "لطفاً متن را وارد کن یا به منوی اصلی برگرد.", [MENU])
            return
        if len(text) > 1500:
            raise ValueError("لطفاً متن را کوتاه‌تر از ۱۵۰۰ کاراکتر وارد کن.")
        if step in ("suggest", "anonymous"):
            self.check_feedback_limit(chat)
            self.feedback_text(chat, user, text, step == "anonymous")
        elif chat in self.admins and step:
            self.admin_text(chat, step, data, text)
        else:
            self.main(chat)

    def handle(self, update):
        self.update_id = update["update_id"]
        query = update.get("callback_query")
        message = query.get("message") if query else update.get("message")
        if not message or message["chat"]["type"] != "private":
            if query:
                self.api.answer(query["id"])
            return
        user = query["from"] if query else message.get("from", {})
        chat = message["chat"]["id"]
        if chat != user.get("id"):
            return
        try:
            if query:
                self.api.answer(query["id"])
                self.callback(chat, query.get("data", ""), user)
            else:
                self.message(chat, user, message)
        except ValueError as exc:
            self.send(chat, str(exc), [MENU])
        except sqlite3.IntegrityError:
            self.send(
                chat, "این اطلاعات قبلاً ثبت شده یا معتبر نیست. لطفاً اصلاح کن.", [MENU]
            )


def process_updates(bot, store, updates, offset):
    """Advance past invalid updates without allowing one update to stop polling."""
    for item in updates:
        update_id = item.get("update_id") if isinstance(item, dict) else None
        if type(update_id) is not int or update_id < offset:
            continue
        try:
            bot.handle(item)
        except sqlite3.OperationalError:
            # A temporarily unavailable database may still accept this update later.
            logging.warning("Temporary database error; retrying the update.")
            break
        except Exception as exc:
            # Exception messages and update payloads can contain private data.
            logging.error("Update processing failed (%s).", type(exc).__name__)
        offset = update_id + 1
        store.set_meta("offset", offset)
    return offset


def load_config():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN to your own BotFather token.")
    try:
        admins = [
            int(value.strip())
            for value in os.environ.get("TELEGRAM_ADMIN_IDS", "").split(",")
        ]
    except ValueError:
        raise SystemExit(
            "Set TELEGRAM_ADMIN_IDS to comma-separated numeric user IDs."
        ) from None
    if not admins or any(admin <= 0 for admin in admins):
        raise SystemExit("At least one positive administrator ID is required.")
    return token, list(dict.fromkeys(admins))


def main():
    parser = argparse.ArgumentParser(description="ربات مدیریت کافه")
    parser.add_argument("--backup", action="store_true", help="پشتیبان‌گیری و خروج")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    options = parser.parse_args()
    try:
        settings = load_settings(options.config)
    except (OSError, ValueError, TypeError) as error:
        raise SystemExit(f"Invalid cafe configuration: {error}") from None
    os.umask(0o077)
    data = ROOT / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    with open(data / "bot.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("نسخه دیگری از ربات در حال اجرا است.") from None
        store = Store(
            data / "cafe.sqlite3",
            loyalty_visits=settings.loyalty_visits,
            loyalty_days=settings.loyalty_days,
        )
        if options.backup:
            print("پشتیبان ذخیره شد:", store.backup(ROOT / "backups", manual=True))
            store.prune_backups(ROOT / "backups", settings.backup_retention_days)
            store.close()
            return
        token, admins = load_config()
        api = Telegram(token)
        bot = CafeBot(api, store, admins, settings)
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
        )
        try:
            api.call("getMe")
            logging.info("ربات متصل شد.")
            offset = int(store.meta("offset", 0))
            last_backup = 0
            while True:
                if time.time() - last_backup >= 3600:
                    try:
                        store.backup(ROOT / "backups")
                        store.prune_backups(
                            ROOT / "backups", settings.backup_retention_days
                        )
                    except (OSError, sqlite3.Error, RuntimeError) as exc:
                        logging.error(
                            "Backup maintenance failed (%s).", type(exc).__name__
                        )
                    last_backup = time.time()
                try:
                    updates = api.updates(offset, timeout=bot.campaign_poll_timeout())
                except TelegramError as exc:
                    logging.warning("ارتباط با تلگرام قطع شد. تلاش مجدد.")
                    time.sleep(
                        exc.retry_after
                        if type(exc.retry_after) is int and exc.retry_after > 0
                        else 5
                    )
                    continue
                offset = process_updates(bot, store, updates, offset)
                # A full batch may leave more opt-out requests waiting at Telegram.
                if len(updates) < 100 and all(
                    item.get("update_id", -1) < offset
                    for item in updates
                    if isinstance(item, dict) and type(item.get("update_id")) is int
                ):
                    try:
                        if bot.process_campaign_delivery():
                            time.sleep(0.06)
                    except sqlite3.OperationalError:
                        logging.warning("Campaign database temporarily unavailable.")
                        time.sleep(1)
        except KeyboardInterrupt:
            logging.info("ربات متوقف شد.")
        finally:
            store.close()


if __name__ == "__main__":
    main()
