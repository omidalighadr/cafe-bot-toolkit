import io
import json
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from urllib.error import HTTPError

from bot import CafeBot, load_config, process_updates
from calendar_fa import display, parse
from settings import load_settings
from storage import Store, normalize_phone, now
from telegram_api import Telegram, TelegramError


class FakeTelegram:
    def __init__(self):
        self.messages = []

    def send(self, chat, text, markup=None):
        self.messages.append((chat, text, markup))

    def answer(self, query_id):
        pass


class BotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = load_settings(
            Path(__file__).resolve().parents[1] / "config.example.json"
        )
        self.db = Store(
            Path(self.tmp.name) / "data" / "test.sqlite3",
            loyalty_visits=self.settings.loyalty_visits,
            loyalty_days=self.settings.loyalty_days,
        )
        self.api = FakeTelegram()
        self.bot = CafeBot(self.api, self.db, [10], self.settings)
        self.seq = 1

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def send(self, chat, text=None, callback=None, contact=None):
        self.seq += 1
        user = {"id": chat, "first_name": "آزمون", "username": "test_account"}
        message = {"chat": {"id": chat, "type": "private"}, "from": user}
        if text is not None:
            message["text"] = text
        if contact:
            message["contact"] = contact
        if callback:
            payload = {
                "callback_query": {
                    "id": str(self.seq),
                    "from": user,
                    "message": message,
                    "data": callback,
                }
            }
        else:
            payload = {"message": message}
        self.bot.handle({"update_id": self.seq, **payload})

    def new_customer(self):
        self.send(10, callback="newcustomer")
        for value in ("مشتری", "نمونه", "+12025550123"):
            self.send(10, value)
        return self.db.one("SELECT id FROM customers")["id"]

    def connect_customer(self, cid, chat=20):
        self.send(chat, callback="link")
        self.send(chat, contact={"user_id": chat, "phone_number": "+12025550123"})
        self.assertEqual(self.db.customer(cid)["telegram_id"], chat)

    def test_public_menu_and_admin_visibility(self):
        def callbacks():
            return {
                button["callback_data"]
                for row in self.api.messages[-1][2]["inline_keyboard"]
                for button in row
            }

        self.send(20, "/start")
        self.assertEqual(callbacks(), {"cafemenu", "suggest", "anonymous", "club"})
        self.send(10, "/start")
        self.assertIn("admin", callbacks())
        self.send(20, "/admin")
        self.assertNotIn("admin", callbacks())
        self.send(20, callback="adminclub")
        self.assertNotIn("adminclub", callbacks())
        self.send(20, callback="cafemenu")
        self.assertEqual(
            callbacks(), {"home"} | {f"cafesection:{key}" for key in self.settings.menu}
        )
        self.assertEqual(
            sum(len(section["items"]) for section in self.settings.menu.values()), 3
        )
        for key in self.settings.menu:
            self.send(20, callback=f"cafesection:{key}")
            self.assertIn(self.settings.menu[key]["title"], self.api.messages[-1][1])
            self.assertEqual(callbacks(), {"cafemenu", "home"})
        self.send(20, callback="cafesection:drinks")
        self.assertIn("۱۰٬۰۰۰ تومان", self.api.messages[-1][1])
        self.send(20, callback="cafesection:food")
        self.assertIn("۲۰٬۰۰۰ تومان", self.api.messages[-1][1])

    def test_customer_visits_orders_and_loyalty(self):
        self.send(20, "/start")
        self.assertEqual(self.api.messages[-1][1], self.settings.welcome)
        self.assertNotIn(
            "پنل مدیریت", json.dumps(self.api.messages[-1][2], ensure_ascii=False)
        )
        self.send(20, callback="newcustomer")
        self.assertIsNone(self.db.one("SELECT id FROM customers"))
        cid = self.new_customer()
        self.new_customer()
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM customers")["n"], 1)
        for _ in range(self.settings.loyalty_visits):
            self.send(10, callback=f"newvisit:{cid}")
            self.send(10, callback=f"visitnow:{cid}")
        v = self.db.one("SELECT id FROM visits ORDER BY id DESC")["id"]
        for desc, qty, amount in [
            ("محصول اول", "۲", "۱۰۰۰"),
            ("محصول دوم", "۱", "۲۰۰۰"),
        ]:
            self.send(10, callback=f"neworder:{v}")
            for value in (desc, qty, amount):
                self.send(10, value)
        self.assertEqual(self.db.rank(loyal=True)[0]["id"], cid)
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM orders")["n"], 2)
        self.assertEqual(self.db.one("SELECT SUM(amount) AS n FROM orders")["n"], 3000)
        self.assertEqual(self.db.rank(search="+12025550123")[0]["id"], cid)
        self.send(10, callback=f"editfield:{cid}:last_name")
        self.send(10, "آزمایشی")
        self.assertEqual(self.db.customer(cid)["last_name"], "آزمایشی")

    def test_anonymous_routing_and_backup(self):
        self.send(20, callback="anonymous")
        self.send(20, "یک حرف ناشناس")
        card = [m for m in self.api.messages if m[0] == 10][-1]
        string = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("test_account", string)
        self.assertNotIn("آزمون", string)
        fid = self.db.one("SELECT id FROM feedback")["id"]
        backup = self.db.backup(Path(self.tmp.name) / "backups")
        db = sqlite3.connect(backup)
        self.assertIsNone(db.execute("SELECT sender_id FROM feedback").fetchone()[0])
        db.close()
        self.send(10, callback=f"replyfeedback:{fid}")
        self.send(10, "ممنون از حرفت")
        self.assertTrue(
            any(
                chat == 20 and "ممنون از حرفت" in text
                for chat, text, _ in self.api.messages
            )
        )
        self.send(10, callback=f"closefeedback:{fid}")
        self.assertIsNone(
            self.db.one("SELECT sender_id FROM feedback WHERE id=?", fid)["sender_id"]
        )
        self.send(20, callback="suggest")
        self.send(20, "یک پیشنهاد")
        card = [m for m in self.api.messages if m[0] == 10][-1]
        self.assertIn("@test_account", card[1])
        self.assertIn("مشاهده پروفایل", json.dumps(card[2], ensure_ascii=False))

    def test_discounts_marketing_and_contact(self):
        cid = self.new_customer()
        self.send(20, callback="link")
        self.send(20, contact={"user_id": 21, "phone_number": "+12025550123"})
        self.assertIsNone(self.db.customer(cid)["telegram_id"])
        self.connect_customer(cid)
        self.send(20, callback="opt:1")
        self.send(10, callback=f"message:{cid}")
        self.send(10, "تخفیف ویژه")
        campaign = self.db.one("SELECT id FROM campaigns")["id"]
        self.assertFalse(
            any(
                chat == 20 and "تخفیف ویژه" in text
                for chat, text, _ in self.api.messages
            )
        )
        self.send(10, callback=f"sendcampaign:{campaign}")
        self.bot.process_campaign_delivery()
        self.assertEqual(self.db.one("SELECT status FROM deliveries")["status"], "sent")
        self.send(10, callback=f"message:{cid}")
        self.send(10, "پیام دوم")
        second = self.db.one("SELECT MAX(id) AS id FROM campaigns")["id"]
        self.send(20, callback="opt:0")
        self.send(10, callback=f"sendcampaign:{second}")
        self.bot.process_campaign_delivery()
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries WHERE campaign_id=?", second)[
                "status"
            ],
            "skipped",
        )
        self.send(10, callback=f"discountkind:{cid}:percent")
        for value in (
            "۱۵",
            display(
                (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
            ).split()[0],
            "۱",
        ):
            self.send(10, value)
        d = self.db.one("SELECT * FROM discounts")
        self.send(20, callback="mydiscounts")
        self.assertIn(d["code"], self.api.messages[-1][1])
        self.send(10, callback=f"redeempreview:{d['id']}")
        self.send(10, callback=f"redeem:{d['id']}")
        self.send(10, callback=f"redeem:{d['id']}")
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM redemptions")["n"], 1)

    def test_custom_identity_menu_and_loyalty_policy(self):
        self.settings = replace(
            self.settings,
            cafe_name="کسب‌وکار آزمایشی",
            currency="ریال",
            loyalty_visits=2,
            loyalty_days=14,
        )
        self.db.close()
        self.db = Store(
            Path(self.tmp.name) / "data" / "test.sqlite3",
            loyalty_visits=self.settings.loyalty_visits,
            loyalty_days=self.settings.loyalty_days,
        )
        self.bot = CafeBot(self.api, self.db, [10], self.settings)
        self.send(20, "/start")
        self.assertIn(self.settings.cafe_name, self.api.messages[-1][1])
        self.send(20, callback="cafesection:drinks")
        self.assertIn("۱۰٬۰۰۰ ریال", self.api.messages[-1][1])
        cid = self.new_customer()
        self.send(10, callback=f"newvisit:{cid}")
        self.send(10, callback=f"visitnow:{cid}")
        self.assertEqual(self.db.rank(loyal=True), [])
        self.send(10, callback=f"newvisit:{cid}")
        self.send(10, callback=f"visitnow:{cid}")
        self.assertEqual(self.db.rank(loyal=True)[0]["id"], cid)
        self.connect_customer(cid)
        self.send(20, callback="club")
        self.assertIn("۱۴ روز اخیر", self.api.messages[-1][1])
        self.assertIn("مشتری وفادار", self.api.messages[-1][1])

    def test_malformed_callbacks_are_rejected_and_next_update_runs(self):
        cid = self.new_customer()
        self.connect_customer(cid)
        for chat, payload in (
            (20, "opt"),
            (20, "opt:1:0"),
            (20, "opt:3"),
            (20, "mydiscounts:-1"),
            (10, "visits:1"),
            (10, "customer:99999999999999999999"),
            (10, "editfield:1:bad"),
        ):
            self.send(chat, callback=payload)
            self.assertIn("نامعتبر", self.api.messages[-1][1])
        self.assertFalse(self.db.customer(cid)["marketing_opt_in"])
        self.send(20, "/start")
        self.assertEqual(self.api.messages[-1][1], self.settings.welcome)

        with patch.object(
            self.bot, "handle", side_effect=[IndexError("bad callback"), None]
        ) as handle:
            with self.assertLogs(level="ERROR"):
                offset = process_updates(
                    self.bot, self.db, [{"update_id": 100}, {"update_id": 101}], 100
                )
            self.assertEqual(handle.call_count, 2)
        self.assertEqual(offset, 102)
        self.assertEqual(self.db.meta("offset"), "102")

    def test_group_delivery_interleaves_opt_out(self):
        first = self.new_customer()
        self.connect_customer(first, 20)
        second = self.db.insert_record(
            "customers", ("مشتری", "دوم", "+12025550124", now())
        )
        self.db.connect_customer("+12025550124", 21, "test_second")
        self.send(20, callback="opt:1")
        self.send(21, callback="opt:1")
        campaign = self.db.draft_campaign(10, "پیام نمونه", [first, second])
        self.send(10, callback=f"sendcampaign:{campaign}")
        self.assertEqual(
            self.db.one("SELECT COUNT(*) AS n FROM deliveries WHERE status='pending'")[
                "n"
            ],
            2,
        )
        self.bot.process_campaign_delivery()
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries WHERE customer_id=?", first)[
                "status"
            ],
            "sent",
        )
        self.send(21, callback="opt:0")
        self.bot.process_campaign_delivery()
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries WHERE customer_id=?", second)[
                "status"
            ],
            "skipped",
        )
        self.assertEqual(
            self.db.one("SELECT status FROM campaigns WHERE id=?", campaign)["status"],
            "done",
        )
        self.assertFalse(
            any(
                chat == 21 and "پیام نمونه" in text
                for chat, text, _ in self.api.messages
            )
        )

    def test_rate_limit_retry_and_resume_pending_after_restart(self):
        cid = self.new_customer()
        self.connect_customer(cid)
        self.send(20, callback="opt:1")
        campaign = self.db.draft_campaign(10, "پیام نمونه", [cid])
        self.send(10, callback=f"sendcampaign:{campaign}")
        with patch.object(
            self.api, "send", side_effect=TelegramError(429, 30)
        ) as failed_send:
            self.assertTrue(self.bot.process_campaign_delivery())
            self.assertEqual(failed_send.call_count, 1)
            self.assertFalse(self.bot.process_campaign_delivery())
            self.assertEqual(failed_send.call_count, 1)
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries")["status"], "pending"
        )
        self.assertGreater(float(self.db.meta("campaign_retry_until")), time.time())
        self.db.close()
        self.db = Store(Path(self.tmp.name) / "data" / "test.sqlite3")
        self.bot = CafeBot(self.api, self.db, [10], self.settings)
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries")["status"], "pending"
        )
        self.db.set_meta("campaign_retry_until", 0)
        self.bot.process_campaign_delivery()
        self.assertEqual(self.db.one("SELECT status FROM deliveries")["status"], "sent")

    def test_restart_does_not_resend_uncertain_delivery(self):
        cid = self.new_customer()
        self.connect_customer(cid)
        self.send(20, callback="opt:1")
        campaign = self.db.draft_campaign(10, "پیام نمونه", [cid])
        self.send(10, callback=f"sendcampaign:{campaign}")
        self.db.write(
            "UPDATE deliveries SET status='sending' WHERE campaign_id=?", campaign
        )
        self.db.close()
        self.db = Store(Path(self.tmp.name) / "data" / "test.sqlite3")
        self.bot = CafeBot(self.api, self.db, [10], self.settings)
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries")["status"], "unknown"
        )
        self.assertFalse(self.bot.process_campaign_delivery())

    def test_feedback_flood_is_limited_without_persistent_tracking(self):
        for i in range(4):
            self.send(20, callback="suggest" if i % 2 == 0 else "anonymous")
            self.send(20, "پیام نمونه")
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM feedback")["n"], 3)
        self.assertIn("صبر", self.api.messages[-1][1])
        self.send(21, callback="suggest")
        self.send(21, "پیام دیگر")
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM feedback")["n"], 4)

    def test_confirmed_admin_customer_deletion(self):
        cid = self.new_customer()
        self.connect_customer(cid)
        self.send(10, callback=f"newvisit:{cid}")
        self.send(10, callback=f"visitnow:{cid}")
        vid = self.db.one("SELECT id FROM visits")["id"]
        oid = self.db.insert_record("orders", (vid, "نمونه", 1, 100, 900))
        expiry = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        did = self.db.insert_record(
            "discounts", (cid, "TEST-ONLY", "percent", 5, expiry, 1, now(), 901)
        )
        self.db.redeem(did, 10, 902)
        self.db.draft_campaign(10, "نمونه", [cid])
        self.send(20, callback=f"deletecustomer:{cid}")
        self.send(10, callback=f"confirmdelete:{cid}")
        self.assertIsNotNone(self.db.customer(cid))
        self.send(10, callback=f"deletecustomer:{cid}")
        self.send(10, callback=f"confirmdelete:{cid}")
        self.assertIsNone(self.db.customer(cid))
        for table in ("visits", "orders", "discounts", "redemptions", "deliveries"):
            self.assertEqual(self.db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"], 0)
        new = self.db.insert_record(
            "customers", ("مشتری", "دوم", "+12025550124", now())
        )
        self.assertGreater(new, cid)
        new_visit = self.db.insert_record("visits", (new, now(), 903))
        self.assertGreater(new_visit, vid)
        self.assertGreater(
            self.db.insert_record("orders", (new_visit, "نمونه", 1, 100, 904)), oid
        )
        self.assertGreater(
            self.db.insert_record(
                "discounts", (new, "TEST-NEW", "percent", 5, expiry, 1, now(), 905)
            ),
            did,
        )

    def test_expired_discount_cannot_be_redeemed(self):
        cid = self.new_customer()
        expiry = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        did = self.db.insert_record(
            "discounts", (cid, "TEST-EXPIRED", "percent", 5, expiry, 1, now(), 906)
        )
        with self.assertRaises(ValueError):
            self.db.redeem(did, 10, 907)
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM redemptions")["n"], 0)

    def test_backup_retention_preserves_latest_and_unrelated_files(self):
        directory = Path(self.tmp.name) / "backups"
        directory.mkdir()
        old = directory / "cafe-2000-01-01.sqlite3"
        old.write_bytes(b"synthetic")
        current = self.db.backup(directory)
        unrelated = directory / "personal.sqlite3"
        unrelated.write_bytes(b"synthetic")
        self.assertEqual(self.db.prune_backups(directory, 0), 0)
        self.assertTrue(old.exists())
        self.assertEqual(self.db.prune_backups(directory, 30), 1)
        self.assertFalse(old.exists())
        self.assertTrue(current.exists())
        self.assertTrue(unrelated.exists())

    def test_telegram_errors_preserve_retry_delay_without_exposing_url(self):
        api = Telegram("123:DEMO_PLACEHOLDER")
        error = HTTPError(
            "https://example.invalid/private-token",
            429,
            "rate limit",
            {},
            io.BytesIO(b'{"parameters":{"retry_after":17}}'),
        )
        with patch("telegram_api.urlopen", side_effect=error):
            with self.assertRaises(TelegramError) as raised:
                api.send(20, "test message")
        self.assertEqual(raised.exception.code, 429)
        self.assertEqual(raised.exception.retry_after, 17)
        self.assertNotIn("private-token", str(raised.exception))
        with patch("telegram_api.urlopen") as response:
            response.return_value.__enter__.return_value = io.BytesIO(b"[]")
            with self.assertRaises(TelegramError):
                api.send(20, "test message")

    def test_telegram_polling_rejects_non_list_results(self):
        api = Telegram("123:DEMO_PLACEHOLDER")
        for malformed in (None, {}, "unexpected", 3):
            with (
                self.subTest(result=malformed),
                patch.object(api, "call", return_value=malformed),
            ):
                with self.assertRaises(TelegramError):
                    api.updates(10)
        with patch.object(api, "call", return_value=[{"update_id": 10}]):
            self.assertEqual(api.updates(10), [{"update_id": 10}])

    def test_telegram_error_normalizes_invalid_retry_delays(self):
        for value in (None, True, 0, -1, "17", []):
            with self.subTest(value=value):
                self.assertIsNone(TelegramError(429, value).retry_after)
        self.assertEqual(TelegramError(429, 17).retry_after, 17)
        self.assertIsNone(TelegramError("429").code)

    def test_duplicate_admin_ids_are_removed_in_configured_order(self):
        environment = {
            "TELEGRAM_BOT_TOKEN": "123:DEMO_PLACEHOLDER",
            "TELEGRAM_ADMIN_IDS": "20,10,20,10,30",
        }
        with patch.dict("os.environ", environment, clear=True):
            _token, admins = load_config()
        self.assertEqual(admins, [20, 10, 30])

    def test_menu_configuration_rejects_blank_labels(self):
        source = Path(__file__).resolve().parents[1] / "config.example.json"
        path = Path(self.tmp.name) / "config.json"
        for field in ("title", "name"):
            with self.subTest(field=field):
                data = json.loads(source.read_text(encoding="utf-8"))
                section = next(iter(data["menu"].values()))
                if field == "title":
                    section["title"] = "  "
                else:
                    section["items"][0]["name"] = "  "
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "nonempty"):
                    load_settings(path)

    def test_admin_can_cancel_remaining_campaign(self):
        cid = self.new_customer()
        self.connect_customer(cid)
        self.send(20, callback="opt:1")
        campaign = self.db.draft_campaign(10, "پیام نمونه", [cid])
        self.send(10, callback=f"sendcampaign:{campaign}")
        self.send(20, callback=f"cancelcampaign:{campaign}")
        self.assertEqual(
            self.db.one("SELECT status FROM campaigns")["status"], "sending"
        )
        self.send(10, callback=f"cancelcampaign:{campaign}")
        self.assertEqual(
            self.db.one("SELECT status FROM campaigns")["status"], "cancelled"
        )
        self.assertFalse(self.bot.process_campaign_delivery())
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries")["status"], "skipped"
        )

    def test_campaign_ids_are_not_reused_after_customer_deletion(self):
        cid = self.new_customer()
        first = self.db.draft_campaign(10, "old message", [cid])
        self.db.delete_customer(cid)
        self.assertIsNone(self.db.one("SELECT id FROM campaigns WHERE id=?", first))
        second_customer = self.new_customer()
        second = self.db.draft_campaign(10, "new message", [second_customer])
        self.assertGreater(second, first)
        self.send(10, callback=f"sendcampaign:{first}")
        self.assertEqual(
            self.db.one("SELECT status FROM campaigns WHERE id=?", second)["status"],
            "draft",
        )

    def test_concurrent_discount_redemption_respects_limit(self):
        cid = self.new_customer()
        expiry = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        discount = self.db.insert_record(
            "discounts", (cid, "ONE-USE", "percent", 10, expiry, 1, now(), 900)
        )
        barrier = Barrier(2)

        def redeem(update):
            store = Store(self.db.path)
            try:
                barrier.wait(timeout=5)
                try:
                    store.redeem(discount, 10, update)
                    return True
                except ValueError:
                    return False
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(redeem, (901, 902)))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM redemptions")["n"], 1)

    def test_concurrent_account_linking_has_one_winner(self):
        cid = self.new_customer()
        barrier = Barrier(2)

        def connect(account):
            store = Store(self.db.path)
            try:
                barrier.wait(timeout=5)
                try:
                    return store.connect_customer("+12025550123", account, "fixture")
                except ValueError:
                    return None
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(connect, (20, 21)))
        self.assertEqual(outcomes.count(cid), 1)
        self.assertIn(self.db.customer(cid)["telegram_id"], (20, 21))

    def test_calendar_phone(self):
        self.assertEqual(normalize_phone("+۱۲۰۲-۵۵۵-۰۱۲۳"), "+12025550123")
        self.assertEqual(display(parse("۱۴۰۵/۱۰/۰۵ ۱۸:۳۰")), "۱۴۰۵/۱۰/۰۵ ۱۸:۳۰")
        with self.assertRaises(ValueError):
            parse("۱۴۰۵/۱۳/۰۱")


if __name__ == "__main__":
    unittest.main()
