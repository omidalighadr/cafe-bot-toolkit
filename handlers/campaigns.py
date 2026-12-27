"""Telegram handlers for campaigns."""

import math
import time

from calendar_fa import display, fa
from handlers.common import CLUB, MENU, name, short
from storage import now
from telegram_api import TelegramError


class CampaignHandlers:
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
                    f"toggle:{c['id']}:{offset}",
                )
            ]
            for c in rows[:10]
        ]
        nav = []
        if offset:
            nav.append(("⬅️ قبلی", f"select:{max(0, offset - 10)}"))
        if len(rows) > 10:
            nav.append(("بعدی ➡️", f"select:{offset + 10}"))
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
        self.store.write(
            "UPDATE campaigns SET status='sending' WHERE id=? AND status='draft'",
            campaign,
        )
        self.send(chat, "✅ پیام در صف ارسال قرار گرفت.", [CLUB, MENU])
        self.campaign_detail(chat, campaign)

    def campaign_poll_timeout(self):
        pending = self.store.one("SELECT 1 FROM campaigns WHERE status='sending'")
        if not pending:
            return 25
        delay = float(self.store.meta("campaign_retry_until", "0")) - time.time()
        return min(25, max(0, math.ceil(delay)))

    def process_campaign_delivery(self):
        """Process at most one recipient between Telegram update polls."""
        if self.campaign_poll_timeout() != 0:
            return False
        campaign = self.store.one(
            "SELECT * FROM campaigns WHERE status='sending' ORDER BY id LIMIT 1"
        )
        if not campaign:
            return False
        campaign_id = campaign["id"]
        # No network call is in flight at this point in the single-worker loop.
        # A previous database failure may have left a delivery in an uncertain state.
        if self.store.one(
            "SELECT 1 FROM deliveries WHERE campaign_id=? AND status='sending'",
            campaign_id,
        ):
            self.store.write(
                "UPDATE deliveries SET status='unknown' WHERE campaign_id=? AND status='sending'",
                campaign_id,
            )
        item = self.store.one(
            """SELECT d.customer_id,c.telegram_id,c.marketing_opt_in
            FROM deliveries d JOIN customers c ON c.id=d.customer_id
            WHERE d.campaign_id=? AND d.status='pending' ORDER BY d.customer_id LIMIT 1""",
            campaign_id,
        )
        if item:
            cid = item["customer_id"]
            if not item["telegram_id"] or not item["marketing_opt_in"]:
                status = "skipped"
            else:
                self.store.write(
                    "UPDATE deliveries SET status='sending' WHERE campaign_id=? AND customer_id=?",
                    campaign_id,
                    cid,
                )
                try:
                    self.send(
                        item["telegram_id"],
                        f"💌 پیامی از {self.settings.cafe_name}\n\n" + campaign["body"],
                        [("🔕 لغو دریافت پیام", "opt:0")],
                        [MENU],
                    )
                except TelegramError as exc:
                    if exc.code == 429:
                        delay = exc.retry_after
                        if type(delay) is not int or delay < 1:
                            delay = 5
                        # A response explicitly rejecting this send permits a retry.
                        with self.store.db:
                            self.store.db.execute(
                                "UPDATE deliveries SET status='pending' WHERE campaign_id=? AND customer_id=?",
                                (campaign_id, cid),
                            )
                            self.store.db.execute(
                                """INSERT INTO metadata VALUES ('campaign_retry_until',?)
                                ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                                (str(time.time() + delay),),
                            )
                        return True
                    status = (
                        "failed" if exc.code and 400 <= exc.code < 500 else "unknown"
                    )
                else:
                    status = "sent"
            self.store.write(
                "UPDATE deliveries SET status=?,sent_at=? WHERE campaign_id=? AND customer_id=?",
                status,
                now() if status == "sent" else None,
                campaign_id,
                cid,
            )
        pending = self.store.one(
            "SELECT 1 FROM deliveries WHERE campaign_id=? AND status IN ('pending','sending')",
            campaign_id,
        )
        if not pending:
            self.store.write(
                "UPDATE campaigns SET status='done' WHERE id=?", campaign_id
            )
            try:
                self.campaign_detail(campaign["admin_id"], campaign_id)
            except TelegramError:
                # The completed campaign remains available in history.
                pass
        return True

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
            f"📜 پیام #{fa(campaign)}\n{display(row['created_at'])}\n\n{row['body']}\n\n"
            + "\n".join(f"{labels[c['status']]}: {fa(c['n'])}" for c in counts)
        )
        buttons = []
        if row["status"] == "sending" and row["admin_id"] == chat:
            buttons.append([("❌ لغو ادامه ارسال", f"cancelcampaign:{campaign}")])
        if row["status"] == "draft" and row["admin_id"] == chat:
            buttons.append(
                [
                    ("✅ تأیید و ارسال", f"sendcampaign:{campaign}"),
                    ("❌ لغو", f"cancelcampaign:{campaign}"),
                ]
            )
        buttons.append([CLUB, MENU])
        self.send(chat, text, *buttons)

    def campaigns_actions(self, chat, action, parts):
        if action == "message":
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
            campaign = int(parts[1])
            with self.store.db:
                changed = self.store.db.execute(
                    "UPDATE campaigns SET status='cancelled' WHERE id=? AND admin_id=? AND status IN ('draft','sending')",
                    (campaign, chat),
                ).rowcount
                if changed:
                    self.store.db.execute(
                        "UPDATE deliveries SET status='skipped' WHERE campaign_id=? AND status='pending'",
                        (campaign,),
                    )
            if not changed:
                raise ValueError("پیام قابل لغو نیست.")
            self.send(chat, "ارسال باقیمانده پیام لغو شد.", [CLUB, MENU])
        elif action == "campaigns":
            offset = int(parts[1])
            rows = self.store.all(
                "SELECT * FROM campaigns ORDER BY id DESC LIMIT 11 OFFSET ?", offset
            )
            buttons = [
                [(f"#{fa(r['id'])} · {short(r['body'], 40)}", f"campaign:{r['id']}")]
                for r in rows[:10]
            ]
            nav = []
            if offset:
                nav.append(("⬅️ قبلی", f"campaigns:{max(0, offset - 10)}"))
            if len(rows) > 10:
                nav.append(("بعدی ➡️", f"campaigns:{offset + 10}"))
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
                        f"campaign:{r['id']}",
                    )
                ]
                for r in records[:10]
            ]
            nav = []
            if offset:
                nav.append(("⬅️ قبلی", f"customerhistory:{cid}:{max(0, offset - 10)}"))
            if len(records) > 10:
                nav.append(("بعدی ➡️", f"customerhistory:{cid}:{offset + 10}"))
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

    def campaigns_steps(self, chat, step, data, text):
        if step == "compose":
            self.preview(chat, data, text)
