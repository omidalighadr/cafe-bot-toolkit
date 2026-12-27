import json
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bot import CafeBot
from settings import load_settings
from calendar_fa import parse, display
from storage import Store, normalize_phone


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
        self.settings = load_settings(Path(__file__).resolve().parents[1] / "config.example.json")
        self.db = Store(Path(self.tmp.name) / "data" / "test.sqlite3", loyalty_visits=self.settings.loyalty_visits, loyalty_days=self.settings.loyalty_days)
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
        self.assertEqual(sum(len(section["items"]) for section in self.settings.menu.values()), 3)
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
        for desc, qty, amount in [("محصول اول", "۲", "۱۰۰۰"), ("محصول دوم", "۱", "۲۰۰۰")]:
            self.send(10, callback=f"neworder:{v}")
            for value in (desc, qty, amount):
                self.send(10, value)
        self.assertEqual(self.db.rank(loyal=True)[0]["id"], cid)
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM orders")["n"], 2)
        self.assertEqual(
            self.db.one("SELECT SUM(amount) AS n FROM orders")["n"], 3000
        )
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
        self.assertEqual(self.db.one("SELECT status FROM deliveries")["status"], "sent")
        self.send(10, callback=f"message:{cid}")
        self.send(10, "پیام دوم")
        second = self.db.one("SELECT MAX(id) AS id FROM campaigns")["id"]
        self.send(20, callback="opt:0")
        self.send(10, callback=f"sendcampaign:{second}")
        self.assertEqual(
            self.db.one("SELECT status FROM deliveries WHERE campaign_id=?", second)[
                "status"
            ],
            "skipped",
        )
        self.send(10, callback=f"discountkind:{cid}:percent")
        for value in ("۱۵", display((datetime.now(timezone.utc) + timedelta(days=30)).isoformat()).split()[0], "۱"):
            self.send(10, value)
        d = self.db.one("SELECT * FROM discounts")
        self.send(20, callback="mydiscounts")
        self.assertIn(d["code"], self.api.messages[-1][1])
        self.send(10, callback=f'redeempreview:{d["id"]}')
        self.send(10, callback=f'redeem:{d["id"]}')
        self.send(10, callback=f'redeem:{d["id"]}')
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM redemptions")["n"], 1)

    def test_custom_identity_menu_and_loyalty_policy(self):
        self.settings = replace(
            self.settings, cafe_name="کسب‌وکار آزمایشی", currency="ریال",
            loyalty_visits=2, loyalty_days=14,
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

    def test_calendar_phone(self):
        self.assertEqual(normalize_phone("+۱۲۰۲-۵۵۵-۰۱۲۳"), "+12025550123")
        self.assertEqual(display(parse("۱۴۰۵/۱۰/۰۵ ۱۸:۳۰")), "۱۴۰۵/۱۰/۰۵ ۱۸:۳۰")
        with self.assertRaises(ValueError):
            parse("۱۴۰۵/۱۳/۰۱")


if __name__ == "__main__":
    unittest.main()
