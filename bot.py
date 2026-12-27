"""Configurable Persian Telegram cafe management bot."""

import argparse
import fcntl
import json
import logging
import os
import secrets
import sqlite3
import time
from pathlib import Path

from cafe_menu import section_text
from settings import load_settings
from calendar_fa import display, fa, parse
from storage import Store, DIGITS, normalize_phone, now
from telegram_api import Telegram, TelegramError

ROOT = Path(__file__).resolve().parent
MENU = ("🏠 منوی اصلی", "home")
ADMIN = ("↩️ پنل مدیریت", "admin")
CLUB = ("↩️ باشگاه مشتریان", "adminclub")


def keyboard(*rows):
    return {
        "inline_keyboard": [
            [
                (
                    {"text": item[0], "url": item[1][4:]}
                    if item[1].startswith("url:")
                    else {"text": item[0], "callback_data": item[1]}
                )
                for item in row
            ]
            for row in rows
        ]
    }


def number(value, minimum=0, maximum=10**12):
    try:
        result = int(value.translate(DIGITS).replace(",", "").replace("٬", ""))
    except ValueError:
        raise ValueError("لطفاً عدد معتبر وارد کن.") from None
    if not minimum <= result <= maximum:
        raise ValueError(f"عدد باید بین {fa(minimum)} و {fa(maximum)} باشد.")
    return result


def money(amount, currency):
    return fa(f"{amount:,}") + " " + currency


def name(customer):
    return customer["first_name"] + " " + customer["last_name"]


def short(value, length=42):
    return value if len(value) <= length else value[: length - 1] + "…"


def discount_label(row, currency):
    return fa(row["amount"]) + "٪" if row["kind"] == "percent" else money(row["amount"], currency)


class CafeBot:
    def __init__(self, api, store, admins, settings):
        self.api = api
        self.store = store
        self.admins = set(admins)
        self.settings = settings
        self.update_id = 0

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
        self.send(chat, section_text(self.settings.menu[key], self.settings.currency), [("↩️ منوی کافه", "cafemenu"), MENU])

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

    def public_club(self, chat):
        self.store.clear_session(chat)
        c = self.store.one("SELECT * FROM customers WHERE telegram_id=?", chat)
        if not c:
            self.send(
                chat,
                f"🎁 باشگاه مشتریان {self.settings.cafe_name}\nاگر شماره‌ات در کافه ثبت شده، با تأیید شماره تلگرامت به پرونده‌ات وصل شو.",
                [("🔗 اتصال حساب تلگرام", "link")],
                [MENU],
            )
            return
        counts = self.store.one(
            "SELECT COUNT(*) AS n FROM visits WHERE customer_id=? AND visited_at>=?",
            c["id"],
            self.store.cutoff(),
        )
        badge = "⭐ مشتری وفادار" if counts["n"] >= self.store.loyalty_visits else "🌱 عضو باشگاه"
        self.send(
            chat,
            f'🎁 {name(c)} عزیز، خوش اومدی!\n{badge}\nمراجعات {fa(self.store.loyalty_days)} روز اخیر: {fa(counts["n"])}\nپیام‌های باشگاه: '
            + ("فعال" if c["marketing_opt_in"] else "غیرفعال"),
            [("🎟 تخفیف‌های من", "mydiscounts")],
            (
                [("🔕 لغو پیام‌های باشگاه", "opt:0")]
                if c["marketing_opt_in"]
                else [("🔔 دریافت پیام‌های باشگاه", "opt:1")]
            ),
            [MENU],
        )

    def prompt(self, chat, step, data, text, back=MENU):
        self.store.set_session(chat, step, data)
        self.send(chat, text, [back, MENU] if back != MENU else [MENU])

    def customers(self, chat, offset=0, loyal=False, search=None):
        rows = self.store.rank(loyal=loyal, search=search, limit=11, offset=offset)
        title = (
            f"⭐ مشتریان وفادار ({fa(self.store.loyalty_visits)} مراجعه در {fa(self.store.loyalty_days)} روز اخیر)"
            if loyal
            else "🏆 فهرست مشتریان بر اساس تعداد مراجعات"
        )
        if search is not None:
            title = "🔎 نتیجه جست‌وجو"
        buttons = [
            [
                (
                    f'{short(name(c))} · {fa(c["visits"])} مراجعه'
                    + (" ⭐" if c["recent"] >= self.store.loyalty_visits else ""),
                    f'customer:{c["id"]}',
                )
            ]
            for c in rows[:10]
        ]
        pagination = []
        command = "loyal" if loyal else "list"
        if search is not None:
            self.store.set_session(chat, "search_results", {"query": search})
            command = "results"
        if offset:
            pagination.append(("⬅️ قبلی", f"{command}:{max(0,offset-10)}"))
        if len(rows) > 10:
            pagination.append(("بعدی ➡️", f"{command}:{offset+10}"))
        if pagination:
            buttons.append(pagination)
        buttons.append([ADMIN, MENU])
        self.send(chat, title + ("\nموردی پیدا نشد." if not rows else ""), *buttons)

    def profile(self, chat, customer_id):
        c = self.store.customer(customer_id)
        if not c:
            raise ValueError("پرونده پیدا نشد.")
        stats = self.store.one(
            """SELECT COUNT(*) AS n,MAX(visited_at) AS latest,
            SUM(CASE WHEN visited_at>=? THEN 1 ELSE 0 END) AS recent FROM visits WHERE customer_id=?""",
            self.store.cutoff(),
            customer_id,
        )
        totals = self.store.one(
            "SELECT COUNT(o.id) AS n,COALESCE(SUM(o.amount),0) AS total FROM orders o JOIN visits v ON v.id=o.visit_id WHERE v.customer_id=?",
            customer_id,
        )
        self.store.clear_session(chat)
        self.send(
            chat,
            f'👤 {name(c)}\n📱 {c["phone"]}\nمراجعات: {fa(stats["n"])}\nآخرین مراجعه: {display(stats["latest"])}\n{fa(self.store.loyalty_days)} روز اخیر: {fa(stats["recent"] or 0)}\nسفارش‌ها: {fa(totals["n"])}\nجمع مبلغ: {money(totals["total"], self.settings.currency)}\nتلگرام: '
            + ("متصل" if c["telegram_id"] else "اتصال ندارد")
            + "\nپیام باشگاه: "
            + ("فعال" if c["marketing_opt_in"] else "غیرفعال"),
            [
                ("➕ ثبت مراجعه", f"newvisit:{customer_id}"),
                ("📋 سابقه مراجعه‌ها", f"visits:{customer_id}:0"),
            ],
            [("✏️ اصلاح پرونده", f"editcustomer:{customer_id}")],
            [
                ("💌 پیام اختصاصی", f"message:{customer_id}"),
                ("🎟 تخفیف‌ها", f"discounts:{customer_id}"),
            ],
            [("📜 تاریخچه پیام‌های مشتری", f"customerhistory:{customer_id}:0")],
            [ADMIN, MENU],
        )

    def visits(self, chat, customer, offset):
        rows = self.store.all(
            "SELECT * FROM visits WHERE customer_id=? ORDER BY visited_at DESC,id DESC LIMIT 11 OFFSET ?",
            customer,
            offset,
        )
        buttons = [[(display(v["visited_at"]), f'visit:{v["id"]}')] for v in rows[:10]]
        nav = []
        if offset:
            nav.append(("⬅️ قبلی", f"visits:{customer}:{max(0, offset-10)}"))
        if len(rows) > 10:
            nav.append(("بعدی ➡️", f"visits:{customer}:{offset+10}"))
        if nav:
            buttons.append(nav)
        buttons.append([("↩️ پرونده مشتری", f"customer:{customer}"), MENU])
        self.send(
            chat,
            "📋 سابقه مراجعه‌ها" + ("\nهنوز مراجعه‌ای ثبت نشده." if not rows else ""),
            *buttons,
        )

    def visit(self, chat, visit_id, offset=0):
        v = self.store.one("SELECT * FROM visits WHERE id=?", visit_id)
        if not v:
            raise ValueError("مراجعه پیدا نشد.")
        orders = self.store.all(
            "SELECT * FROM orders WHERE visit_id=? ORDER BY id LIMIT 11 OFFSET ?",
            visit_id,
            offset,
        )
        total = self.store.one(
            "SELECT COUNT(*) AS n,COALESCE(SUM(amount),0) AS total FROM orders WHERE visit_id=?",
            visit_id,
        )
        rows = [
            [
                (
                    f'✏️ {short(o["description"],28)} · {money(o["amount"], self.settings.currency)}',
                    f'editorder:{o["id"]}',
                )
            ]
            for o in orders[:10]
        ]
        nav = []
        if offset:
            nav.append(("⬅️ قبلی", f"orderpage:{visit_id}:{max(0,offset-10)}"))
        if len(orders) > 10:
            nav.append(("بعدی ➡️", f"orderpage:{visit_id}:{offset+10}"))
        if nav:
            rows.append(nav)
        rows += [
            [
                ("➕ ثبت سفارش", f"neworder:{visit_id}"),
                ("✏️ تاریخ مراجعه", f"editvisit:{visit_id}"),
            ],
            [("↩️ پرونده مشتری", f'customer:{v["customer_id"]}'), MENU],
        ]
        self.store.clear_session(chat)
        details = "\n".join(
            f'• {short(o["description"],120)} | {fa(o["quantity"])} عدد | {money(o["amount"], self.settings.currency)}'
            for o in orders[:10]
        )
        self.send(
            chat,
            f'📅 مراجعه {display(v["visited_at"])}\nتعداد سفارش: {fa(total["n"])}\nجمع سفارش‌ها: {money(total["total"], self.settings.currency)}\n{details}',
            *rows,
        )

    def discount_list(self, chat, cid, public=False, offset=0):
        discounts = self.store.discounts(cid)
        page = discounts[offset : offset + 10]
        if public:
            lines = ["🎟 تخفیف‌های من"]
        else:
            lines = ["🎟 تاریخچه تخفیف‌های مشتری"]
        buttons = []
        for d in page:
            active = d["expires_at"] > now() and d["used"] < d["max_uses"]
            lines.append(
                f'{d["code"]} | {discount_label(d, self.settings.currency)}\nانقضا: {display(d["expires_at"])} | استفاده: {fa(d["used"])}/{fa(d["max_uses"])} | '
                + ("فعال" if active else "پایان‌یافته")
            )
            if not public:
                actions = []
                if active:
                    actions.append(
                        (f'تأیید استفاده {d["code"]}', f'redeempreview:{d["id"]}')
                    )
                if d["used"]:
                    actions.append(
                        ("🕒 سوابق استفاده", f'discount_history:{d["id"]}:0')
                    )
                if actions:
                    buttons.append(actions)
        if not page:
            lines.append("هنوز تخفیفی ثبت نشده.")
        nav = []
        base = "mydiscounts" if public else f"discounts:{cid}"
        if offset:
            nav.append(("⬅️ قبلی", f"{base}:{max(0,offset-10)}"))
        if len(discounts) > offset + 10:
            nav.append(("بعدی ➡️", f"{base}:{offset+10}"))
        if nav:
            buttons.append(nav)
        if not public:
            buttons.append([("➕ ساخت کد تخفیف", f"newdiscount:{cid}")])
        buttons.append(
            [
                (
                    ("↩️ باشگاه", "club")
                    if public
                    else ("↩️ پرونده مشتری", f"customer:{cid}")
                ),
                MENU,
            ]
        )
        self.send(chat, "\n\n".join(lines), *buttons)

    def feedback_card(self, chat, row):
        label = "🤫 حرف ناشناس" if row["anonymous"] else "💬 پیشنهاد"
        info = ""
        profile = []
        if not row["anonymous"]:
            if row["sender_username"]:
                info = f'\nاز @{row["sender_username"]}'
                profile = [
                    ("مشاهده پروفایل", "url:https://t.me/" + row["sender_username"])
                ]
            elif row["sender_id"]:
                info = f'\nاز {row["sender_name"] or "مشتری"}'
                profile = [("مشاهده پروفایل", f'url:tg://user?id={row["sender_id"]}')]
        rows = []
        if not row["closed_at"] and row["sender_id"]:
            rows.append(
                [
                    ("↩️ پاسخ", f'replyfeedback:{row["id"]}'),
                    ("🔒 بستن گفتگو", f'closefeedback:{row["id"]}'),
                ]
            )
        if profile:
            rows.append(profile)
        rows.append([("📩 صندوق پیام‌ها", "feedback:0"), MENU])
        closed = " (بسته شده)" if row["closed_at"] else ""
        self.send(
            chat, f'{label} #{fa(row["id"])}{closed}{info}\n\n{row["body"]}', *rows
        )

    def selection(self, chat, offset):
        step, data = self.store.session(chat)
        selected = set(data.get("selected", [])) if step == "select" else set()
        rows = self.store.all(
            "SELECT * FROM customers WHERE telegram_id IS NOT NULL AND marketing_opt_in=1 ORDER BY id LIMIT 11 OFFSET ?",
            offset,
        )
        buttons = [
            [
                (
                    ("✅ " if c["id"] in selected else "⬜ ") + short(name(c)),
                    f'toggle:{c["id"]}:{offset}',
                )
            ]
            for c in rows[:10]
        ]
        nav = []
        if offset:
            nav.append(("⬅️ قبلی", f"select:{max(0,offset-10)}"))
        if len(rows) > 10:
            nav.append(("بعدی ➡️", f"select:{offset+10}"))
        if nav:
            buttons.append(nav)
        if selected:
            buttons.append([(f"ادامه با {fa(len(selected))} مشتری", "groupmessage")])
        buttons.append([CLUB, MENU])
        self.store.set_session(chat, "select", {"selected": sorted(selected)})
        self.send(
            chat,
            "📣 مشتریان دریافت‌کننده پیام را انتخاب کن."
            + ("\nفعلاً مشتری واجد شرایطی نیست." if not rows else ""),
            *buttons,
        )

    def preview(self, chat, data, text):
        ids = data["selected"]
        recipients = [self.store.customer(cid) for cid in ids]
        eligible = [
            c["id"]
            for c in recipients
            if c and c["telegram_id"] and c["marketing_opt_in"]
        ]
        if not eligible:
            raise ValueError("هیچ مشتری دارای حساب متصل و رضایت دریافت پیام نیست.")
        cid = self.store.draft_campaign(chat, text, eligible)
        self.store.clear_session(chat)
        self.send(
            chat,
            f"👁 پیش‌نمایش پیام ({fa(len(eligible))} مشتری)\n\n{text}",
            [
                ("✅ تأیید و ارسال نهایی", f"sendcampaign:{cid}"),
                ("❌ لغو", f"cancelcampaign:{cid}"),
            ],
            [CLUB, MENU],
        )

    def deliver(self, chat, campaign):
        row = self.store.one(
            "SELECT * FROM campaigns WHERE id=? AND admin_id=?", campaign, chat
        )
        if not row or row["status"] != "draft":
            raise ValueError("این پیام قبلاً بررسی شده است.")
        self.store.write("UPDATE campaigns SET status='sending' WHERE id=?", campaign)
        items = self.store.all(
            """SELECT d.customer_id,c.telegram_id,c.marketing_opt_in FROM deliveries d JOIN customers c ON c.id=d.customer_id WHERE d.campaign_id=? AND d.status='pending' """,
            campaign,
        )
        for item in items:
            cid = item["customer_id"]
            # Recheck permission immediately before each external send.
            customer = self.store.customer(cid)
            if not customer["telegram_id"] or not customer["marketing_opt_in"]:
                self.store.write(
                    "UPDATE deliveries SET status='skipped' WHERE campaign_id=? AND customer_id=?",
                    campaign,
                    cid,
                )
                continue
            self.store.write(
                "UPDATE deliveries SET status='sending' WHERE campaign_id=? AND customer_id=?",
                campaign,
                cid,
            )
            try:
                self.send(
                    customer["telegram_id"],
                    f"💌 پیامی از {self.settings.cafe_name}\n\n" + row["body"],
                    [("🔕 لغو دریافت پیام", "opt:0")],
                    [MENU],
                )
            except TelegramError as exc:
                status = "failed" if exc.code else "unknown"
                self.store.write(
                    "UPDATE deliveries SET status=? WHERE campaign_id=? AND customer_id=?",
                    status,
                    campaign,
                    cid,
                )
            else:
                self.store.write(
                    "UPDATE deliveries SET status='sent',sent_at=? WHERE campaign_id=? AND customer_id=?",
                    now(),
                    campaign,
                    cid,
                )
            time.sleep(0.06)
        self.store.write("UPDATE campaigns SET status='done' WHERE id=?", campaign)
        self.campaign_detail(chat, campaign)

    def campaign_detail(self, chat, campaign):
        row = self.store.one("SELECT * FROM campaigns WHERE id=?", campaign)
        if not row:
            raise ValueError("پیام پیدا نشد.")
        counts = self.store.all(
            "SELECT status,COUNT(*) AS n FROM deliveries WHERE campaign_id=? GROUP BY status",
            campaign,
        )
        labels = {
            "pending": "در انتظار",
            "sending": "در حال ارسال",
            "sent": "ارسال‌شده",
            "failed": "ناموفق",
            "skipped": "لغو مجوز دریافت",
            "unknown": "نامشخص",
        }
        text = (
            f'📜 پیام #{fa(campaign)}\n{display(row["created_at"])}\n\n{row["body"]}\n\n'
            + "\n".join(f'{labels[c["status"]]}: {fa(c["n"])}' for c in counts)
        )
        buttons = []
        if row["status"] == "draft" and row["admin_id"] == chat:
            buttons.append(
                [
                    ("✅ تأیید و ارسال", f"sendcampaign:{campaign}"),
                    ("❌ لغو", f"cancelcampaign:{campaign}"),
                ]
            )
        buttons.append([CLUB, MENU])
        self.send(chat, text, *buttons)

    def callback(self, chat, command, user):
        parts = command.split(":")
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

    def admin_callback(self, chat, action, parts):
        if action == "admin":
            self.admin(chat)
        elif action == "adminclub":
            self.club_admin(chat)
        elif action == "newcustomer":
            self.prompt(chat, "first_name", {}, "نام مشتری را وارد کن.", ADMIN)
        elif action == "search":
            self.prompt(
                chat, "search", {}, "نام یا شماره موبایل مشتری را وارد کن.", ADMIN
            )
        elif action in ("list", "loyal", "results"):
            query = None
            if action == "results":
                step, data = self.store.session(chat)
                if step != "search_results":
                    self.prompt(chat, "search", {}, "جست‌وجو را دوباره وارد کن.", ADMIN)
                    return
                query = data["query"]
            else:
                self.store.clear_session(chat)
            self.customers(chat, int(parts[1]), action == "loyal", query)
        elif action == "customer":
            self.profile(chat, int(parts[1]))
        elif action == "editcustomer":
            cid = int(parts[1])
            if not self.store.customer(cid):
                raise ValueError("پرونده پیدا نشد.")
            self.send(
                chat,
                "کدام اطلاعات را اصلاح کنیم؟",
                [
                    ("نام", f"editfield:{cid}:first_name"),
                    ("نام خانوادگی", f"editfield:{cid}:last_name"),
                ],
                [("شماره موبایل", f"editfield:{cid}:phone")],
                [("↩️ پرونده مشتری", f"customer:{cid}"), MENU],
            )
        elif action == "editfield":
            self.prompt(
                chat,
                "edit_field",
                {"cid": int(parts[1]), "field": parts[2]},
                "مقدار جدید را وارد کن.",
                ADMIN,
            )
        elif action == "newvisit":
            cid = int(parts[1])
            self.store.set_session(chat, "visit_date", {"cid": cid})
            self.send(
                chat,
                "تاریخ و ساعت مراجعه را وارد کن (مثلاً ۱۴۰۵/۱۰/۰۵ ۱۸:۳۰).",
                [("🕒 همین حالا", f"visitnow:{cid}")],
                [("↩️ پرونده مشتری", f"customer:{cid}"), MENU],
            )
        elif action == "visitnow":
            step, data = self.store.session(chat)
            cid = int(parts[1])
            if step != "visit_date" or data.get("cid") != cid:
                raise ValueError("برای ثبت مراجعه جدید، ابتدا پرونده مشتری را باز کن.")
            self.create_visit(chat, cid, now())
        elif action == "visits":
            self.visits(chat, int(parts[1]), int(parts[2]))
        elif action == "visit":
            self.visit(chat, int(parts[1]))
        elif action == "orderpage":
            self.visit(chat, int(parts[1]), int(parts[2]))
        elif action == "editvisit":
            self.prompt(
                chat,
                "edit_visit",
                {"vid": int(parts[1])},
                "تاریخ و ساعت جدید شمسی را وارد کن.",
                ADMIN,
            )
        elif action == "neworder":
            self.prompt(
                chat,
                "order_desc",
                {"vid": int(parts[1])},
                "شرح سفارش را وارد کن.",
                ADMIN,
            )
        elif action == "editorder":
            o = self.store.one("SELECT * FROM orders WHERE id=?", int(parts[1]))
            if not o:
                raise ValueError("سفارش پیدا نشد.")
            self.prompt(
                chat,
                "order_desc",
                {"vid": o["visit_id"], "oid": o["id"]},
                "شرح جدید سفارش را وارد کن.",
                ADMIN,
            )
        elif action == "feedback":
            offset = int(parts[1])
            rows = self.store.all(
                "SELECT id,anonymous,closed_at FROM feedback ORDER BY id DESC LIMIT 11 OFFSET ?",
                offset,
            )
            buttons = [
                [
                    (
                        (
                            ("🤫" if r["anonymous"] else "💬")
                            + " #"
                            + fa(r["id"])
                            + (" · بسته" if r["closed_at"] else "")
                        ),
                        f'feedbackone:{r["id"]}',
                    )
                ]
                for r in rows[:10]
            ]
            nav = []
            if offset:
                nav.append(("⬅️ قبلی", f"feedback:{max(0,offset-10)}"))
            if len(rows) > 10:
                nav.append(("بعدی ➡️", f"feedback:{offset+10}"))
            if nav:
                buttons.append(nav)
            self.send(
                chat,
                "💌 صندوق پیام‌ها" + (" فعلاً خالی است." if not rows else ""),
                *buttons,
                [ADMIN, MENU],
            )
        elif action == "feedbackone":
            row = self.store.one("SELECT * FROM feedback WHERE id=?", int(parts[1]))
            if not row:
                raise ValueError("پیام پیدا نشد.")
            self.feedback_card(chat, row)
        elif action == "replyfeedback":
            self.prompt(
                chat,
                "reply_feedback",
                {"fid": int(parts[1])},
                "پاسخ خود را بنویس.",
                ADMIN,
            )
        elif action == "closefeedback":
            fid = int(parts[1])
            self.store.write(
                "UPDATE feedback SET closed_at=?,sender_id=CASE WHEN anonymous=1 THEN NULL ELSE sender_id END WHERE id=? AND closed_at IS NULL",
                now(),
                fid,
            )
            self.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.send(
                chat, "✅ گفتگو بسته شد.", [("📩 صندوق پیام‌ها", "feedback:0"), ADMIN]
            )
        elif action == "discounts":
            self.discount_list(
                chat, int(parts[1]), False, int(parts[2]) if len(parts) > 2 else 0
            )
        elif action == "discount_history":
            did, offset = int(parts[1]), int(parts[2])
            d = self.store.one("SELECT * FROM discounts WHERE id=?", did)
            if not d:
                raise ValueError("کد تخفیف پیدا نشد.")
            records = self.store.all(
                "SELECT redeemed_at FROM redemptions WHERE discount_id=? ORDER BY id DESC LIMIT 11 OFFSET ?",
                did,
                offset,
            )
            buttons = []
            if offset:
                buttons.append(("⬅️ قبلی", f"discount_history:{did}:{max(0,offset-10)}"))
            if len(records) > 10:
                buttons.append(("بعدی ➡️", f"discount_history:{did}:{offset+10}"))
            rows = [buttons] if buttons else []
            rows.append([("↩️ تخفیف‌ها", f'discounts:{d["customer_id"]}'), MENU])
            self.send(
                chat,
                "🕒 سوابق استفاده "
                + d["code"]
                + "\n"
                + "\n".join(display(r["redeemed_at"]) for r in records[:10]),
                *rows,
            )
        elif action == "newdiscount":
            cid = int(parts[1])
            self.send(
                chat,
                "نوع تخفیف را انتخاب کن.",
                [
                    ("درصدی", f"discountkind:{cid}:percent"),
                    ("مبلغ ثابت", f"discountkind:{cid}:fixed"),
                ],
                [ADMIN, MENU],
            )
        elif action == "discountkind":
            kind = parts[2]
            if kind not in ("percent", "fixed"):
                raise ValueError("نوع تخفیف نامعتبر است.")
            self.prompt(
                chat,
                "discount_amount",
                {"cid": int(parts[1]), "kind": kind},
                (
                    "درصد تخفیف (۱ تا ۱۰۰) را وارد کن."
                    if kind == "percent"
                    else f"مبلغ تخفیف به {self.settings.currency} را وارد کن."
                ),
                ADMIN,
            )
        elif action == "redeemcode":
            self.prompt(
                chat,
                "redeem_code",
                {},
                "کد تخفیفی که مشتری در ربات نشان می‌دهد را وارد کن.",
                CLUB,
            )
        elif action == "redeempreview":
            self.redeem_preview(chat, int(parts[1]))
        elif action == "redeem":
            did = int(parts[1])
            step, data = self.store.session(chat)
            if step != "redeem_confirm" or data.get("id") != did:
                raise ValueError("کد را دوباره بررسی کن.")
            self.store.redeem(did, chat, self.update_id)
            self.store.clear_session(chat)
            self.send(chat, "✅ استفاده مشتری از تخفیف ثبت شد.", [CLUB, MENU])
        elif action == "message":
            cid = int(parts[1])
            c = self.store.customer(cid)
            if not c or not c["telegram_id"] or not c["marketing_opt_in"]:
                raise ValueError(
                    "مشتری باید حساب تلگرام را متصل و دریافت پیام را فعال کند."
                )
            self.prompt(
                chat, "compose", {"selected": [cid]}, "متن پیام اختصاصی را بنویس.", CLUB
            )
        elif action == "select":
            self.selection(chat, int(parts[1]))
        elif action == "toggle":
            cid, offset = int(parts[1]), int(parts[2])
            step, data = self.store.session(chat)
            if step != "select":
                raise ValueError("انتخاب مشتریان را دوباره شروع کن.")
            selected = set(data["selected"])
            c = self.store.customer(cid)
            if cid in selected:
                selected.remove(cid)
            elif c and c["telegram_id"] and c["marketing_opt_in"]:
                selected.add(cid)
            self.store.set_session(chat, "select", {"selected": sorted(selected)})
            self.selection(chat, offset)
        elif action == "groupmessage":
            step, data = self.store.session(chat)
            if step != "select" or not data.get("selected"):
                raise ValueError("ابتدا مشتریان را انتخاب کن.")
            self.prompt(chat, "compose", data, "متن پیام گروهی را بنویس.", CLUB)
        elif action == "sendcampaign":
            self.deliver(chat, int(parts[1]))
        elif action == "cancelcampaign":
            self.store.write(
                "UPDATE campaigns SET status='cancelled' WHERE id=? AND admin_id=? AND status='draft'",
                int(parts[1]),
                chat,
            )
            self.send(chat, "پیام لغو شد.", [CLUB, MENU])
        elif action == "campaigns":
            offset = int(parts[1])
            rows = self.store.all(
                "SELECT * FROM campaigns ORDER BY id DESC LIMIT 11 OFFSET ?", offset
            )
            buttons = [
                [(f'#{fa(r["id"])} · {short(r["body"],40)}', f'campaign:{r["id"]}')]
                for r in rows[:10]
            ]
            nav = []
            if offset:
                nav.append(("⬅️ قبلی", f"campaigns:{max(0,offset-10)}"))
            if len(rows) > 10:
                nav.append(("بعدی ➡️", f"campaigns:{offset+10}"))
            if nav:
                buttons.append(nav)
            self.send(chat, "📜 تاریخچه پیام‌های باشگاه", *buttons, [CLUB, MENU])
        elif action == "customerhistory":
            cid, offset = int(parts[1]), int(parts[2])
            records = self.store.all(
                "SELECT c.id,c.body,d.status,c.created_at FROM deliveries d JOIN campaigns c ON c.id=d.campaign_id WHERE d.customer_id=? ORDER BY c.id DESC LIMIT 11 OFFSET ?",
                cid,
                offset,
            )
            rows = [
                [
                    (
                        display(r["created_at"]) + " · " + short(r["body"], 25),
                        f'campaign:{r["id"]}',
                    )
                ]
                for r in records[:10]
            ]
            nav = []
            if offset:
                nav.append(("⬅️ قبلی", f"customerhistory:{cid}:{max(0,offset-10)}"))
            if len(records) > 10:
                nav.append(("بعدی ➡️", f"customerhistory:{cid}:{offset+10}"))
            if nav:
                rows.append(nav)
            rows.append([("↩️ پرونده مشتری", f"customer:{cid}"), MENU])
            self.send(
                chat,
                "📜 تاریخچه پیام‌های مشتری"
                + ("\nهنوز پیامی ثبت نشده." if not records else ""),
                *rows,
            )
        elif action == "campaign":
            self.campaign_detail(chat, int(parts[1]))
        else:
            self.admin(chat)

    def create_visit(self, chat, cid, when):
        if when > now():
            raise ValueError("تاریخ مراجعه نمی‌تواند در آینده باشد.")
        self.store.write(
            "INSERT OR IGNORE INTO visits(customer_id,visited_at,source_update) VALUES (?,?,?)",
            cid,
            when,
            self.update_id,
        )
        v = self.store.one(
            "SELECT id FROM visits WHERE source_update=?", self.update_id
        )
        self.send(chat, "✅ مراجعه ثبت شد.")
        self.visit(chat, v["id"])

    def redeem_preview(self, chat, did):
        d = self.store.one(
            """SELECT d.*,c.first_name,c.last_name,COUNT(r.id) AS used FROM discounts d JOIN customers c ON c.id=d.customer_id LEFT JOIN redemptions r ON r.discount_id=d.id WHERE d.id=? GROUP BY d.id""",
            did,
        )
        if not d or d["expires_at"] <= now() or d["used"] >= d["max_uses"]:
            raise ValueError("کد تخفیف نامعتبر یا منقضی شده است.")
        self.store.set_session(chat, "redeem_confirm", {"id": did})
        self.send(
            chat,
            f'🎟 {d["code"]}\nمشتری: {name(d)}\nتخفیف: {discount_label(d, self.settings.currency)}\nباقی‌مانده: {fa(d["max_uses"]-d["used"])} بار\nآیا استفاده تأیید می‌شود؟',
            [("✅ تأیید استفاده", f"redeem:{did}"), ("لغو", "adminclub")],
        )

    def feedback_text(self, chat, user, text, anonymous):
        self.store.write(
            """INSERT OR IGNORE INTO feedback(anonymous,sender_id,sender_username,sender_name,body,created_at,source_update) VALUES (?,?,?,?,?,?,?)""",
            int(anonymous),
            chat,
            None if anonymous else user.get("username"),
            (
                None
                if anonymous
                else (
                    user.get("first_name", "") + " " + user.get("last_name", "")
                ).strip()
            ),
            text,
            now(),
            self.update_id,
        )
        row = self.store.one(
            "SELECT * FROM feedback WHERE source_update=?", self.update_id
        )
        self.store.clear_session(chat)
        if not row["notification_sent"]:
            delivered = False
            for admin in self.admins:
                try:
                    self.feedback_card(admin, row)
                    delivered = True
                except TelegramError:
                    continue
            if delivered:
                self.store.write(
                    "UPDATE feedback SET notification_sent=1 WHERE id=?", row["id"]
                )
        self.send(
            chat, "✅ پیام شما دریافت شد. از همراهی شما ممنونیم. ☕", [MENU]
        )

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
            self.feedback_text(chat, user, text, step == "anonymous")
        elif chat in self.admins and step:
            self.admin_text(chat, step, data, text)
        else:
            self.main(chat)

    def admin_text(self, chat, step, data, text):
        if step == "first_name":
            if len(text) > 80:
                raise ValueError("نام بیش از حد طولانی است.")
            self.prompt(
                chat,
                "last_name",
                {"first_name": text},
                "نام خانوادگی مشتری را وارد کن.",
                ADMIN,
            )
        elif step == "last_name":
            if len(text) > 80:
                raise ValueError("نام خانوادگی بیش از حد طولانی است.")
            data["last_name"] = text
            self.prompt(chat, "phone", data, "شماره موبایل مشتری را وارد کن.", ADMIN)
        elif step == "phone":
            phone = normalize_phone(text)
            existing = self.store.one("SELECT * FROM customers WHERE phone=?", phone)
            if existing:
                self.send(
                    chat,
                    "این شماره قبلاً ثبت شده است. پرونده مشتری را باز کن.",
                    [("👤 پرونده مشتری", f'customer:{existing["id"]}'), ADMIN],
                )
                self.store.clear_session(chat)
                return
            cid = self.store.write(
                "INSERT INTO customers(first_name,last_name,phone,created_at) VALUES (?,?,?,?)",
                data["first_name"],
                data["last_name"],
                phone,
                now(),
            )
            self.send(chat, "✅ پرونده مشتری ایجاد شد.")
            self.profile(chat, cid)
        elif step == "search":
            self.customers(chat, search=text)
        elif step == "edit_field":
            field = data["field"]
            cid = data["cid"]
            if field not in ("first_name", "last_name", "phone"):
                raise ValueError("فیلد نامعتبر است.")
            val = normalize_phone(text) if field == "phone" else text
            if len(val) > 80:
                raise ValueError("مقدار بیش از حد طولانی است.")
            c = self.store.customer(cid)
            if field == "phone" and c["phone"] != val:
                self.store.write(
                    "UPDATE customers SET phone=?,telegram_id=NULL,telegram_username=NULL,linked_at=NULL,marketing_opt_in=0,marketing_changed_at=? WHERE id=?",
                    val,
                    now(),
                    cid,
                )
            else:
                self.store.write(f"UPDATE customers SET {field}=? WHERE id=?", val, cid)
            self.send(chat, "✅ اصلاح شد.")
            self.profile(chat, cid)
        elif step == "visit_date":
            self.create_visit(chat, data["cid"], parse(text))
        elif step == "edit_visit":
            when = parse(text)
            if when > now():
                raise ValueError("تاریخ مراجعه نمی‌تواند در آینده باشد.")
            self.store.write(
                "UPDATE visits SET visited_at=? WHERE id=?", when, data["vid"]
            )
            self.send(chat, "✅ تاریخ مراجعه اصلاح شد.")
            self.visit(chat, data["vid"])
        elif step == "order_desc":
            if len(text) > 160:
                raise ValueError("شرح سفارش را حداکثر در ۱۶۰ کاراکتر بنویس.")
            data["description"] = text
            self.prompt(chat, "order_qty", data, "تعداد اقلام را وارد کن.", ADMIN)
        elif step == "order_qty":
            data["quantity"] = number(text, 1, 10000)
            self.prompt(
                chat,
                "order_amount",
                data,
                f"مبلغ کل این سفارش به {self.settings.currency} را وارد کن.",
                ADMIN,
            )
        elif step == "order_amount":
            amount = number(text)
            if data.get("oid"):
                self.store.write(
                    "UPDATE orders SET description=?,quantity=?,amount=? WHERE id=?",
                    data["description"],
                    data["quantity"],
                    amount,
                    data["oid"],
                )
            else:
                self.store.write(
                    "INSERT OR IGNORE INTO orders(visit_id,description,quantity,amount,source_update) VALUES (?,?,?,?,?)",
                    data["vid"],
                    data["description"],
                    data["quantity"],
                    amount,
                    self.update_id,
                )
            self.send(chat, "✅ سفارش ذخیره شد.")
            self.visit(chat, data["vid"])
        elif step == "reply_feedback":
            f = self.store.one("SELECT * FROM feedback WHERE id=?", data["fid"])
            if not f or f["closed_at"] or not f["sender_id"]:
                raise ValueError("این گفتگو بسته شده است.")
            self.send(
                f["sender_id"],
                f"💌 پاسخ {self.settings.cafe_name} به پیام #" + fa(f["id"]) + "\n\n" + text,
                [MENU],
            )
            self.store.write(
                "INSERT INTO feedback_replies(feedback_id,body,sent_at) VALUES (?,?,?)",
                f["id"],
                text,
                now(),
            )
            self.store.clear_session(chat)
            self.send(chat, "✅ پاسخ ارسال شد.", [ADMIN, MENU])
        elif step == "discount_amount":
            data["amount"] = number(
                text, 1, 100 if data["kind"] == "percent" else 10**12
            )
            self.prompt(
                chat,
                "discount_expiry",
                data,
                "تاریخ شمسی انقضا را وارد کن (مثلاً ۱۴۰۵/۱۰/۳۰).",
                CLUB,
            )
        elif step == "discount_expiry":
            expiry = parse(text, end_of_day=True)
            if expiry <= now():
                raise ValueError("تاریخ انقضا باید در آینده باشد.")
            data["expires"] = expiry
            self.prompt(
                chat,
                "discount_uses",
                data,
                "حداکثر دفعات استفاده را وارد کن (۱ برای یک‌بار مصرف).",
                CLUB,
            )
        elif step == "discount_uses":
            max_uses = number(text, 1, 10000)
            code = "CAFE-" + secrets.token_hex(4).upper()
            self.store.write(
                "INSERT OR IGNORE INTO discounts(customer_id,code,kind,amount,expires_at,max_uses,created_at,source_update) VALUES (?,?,?,?,?,?,?,?)",
                data["cid"],
                code,
                data["kind"],
                data["amount"],
                data["expires"],
                max_uses,
                now(),
                self.update_id,
            )
            d = self.store.one(
                "SELECT * FROM discounts WHERE source_update=?", self.update_id
            )
            self.store.clear_session(chat)
            self.send(
                chat,
                f'✅ کد تخفیف {d["code"]} ساخته شد. مشتری آن را در بخش تخفیف‌های من خواهد دید.',
                [("🎟 تاریخچه تخفیف‌ها", f'discounts:{data["cid"]}'), CLUB],
            )
        elif step == "redeem_code":
            d = self.store.one("SELECT id FROM discounts WHERE code=?", text.upper())
            if not d:
                raise ValueError("کد تخفیف پیدا نشد.")
            self.redeem_preview(chat, d["id"])
        elif step == "compose":
            self.preview(chat, data, text)
        else:
            self.admin(chat)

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


def load_config():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN to your own BotFather token.")
    try:
        admins = [int(value.strip()) for value in os.environ.get("TELEGRAM_ADMIN_IDS", "").split(",")]
    except ValueError:
        raise SystemExit("Set TELEGRAM_ADMIN_IDS to comma-separated numeric user IDs.") from None
    if not admins or any(admin <= 0 for admin in admins):
        raise SystemExit("At least one positive administrator ID is required.")
    return token, admins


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
        store = Store(data / "cafe.sqlite3", loyalty_visits=settings.loyalty_visits, loyalty_days=settings.loyalty_days)
        if options.backup:
            print("پشتیبان ذخیره شد:", store.backup(ROOT / "backups", manual=True))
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
                    store.backup(ROOT / "backups")
                    last_backup = time.time()
                try:
                    updates = api.updates(offset)
                except TelegramError as exc:
                    logging.warning("ارتباط با تلگرام قطع شد. تلاش مجدد.")
                    time.sleep(min(60, exc.retry_after or 5))
                    continue
                for item in updates:
                    try:
                        bot.handle(item)
                    except TelegramError:
                        logging.warning("ارسال یک پیام ناموفق بود.")
                    except (ValueError, KeyError, TypeError, sqlite3.Error):
                        logging.warning("پردازش یک درخواست ناموفق بود.")
                    offset = item["update_id"] + 1
                    store.set_meta("offset", offset)
        except KeyboardInterrupt:
            logging.info("ربات متوقف شد.")
        finally:
            store.close()


if __name__ == "__main__":
    main()
