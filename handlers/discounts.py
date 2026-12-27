"""Telegram handlers for discounts."""

import secrets

from calendar_fa import display, fa, parse
from handlers.common import ADMIN, CLUB, MENU, discount_label, name, number
from storage import now


class DiscountHandlers:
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
                f"{d['code']} | {discount_label(d, self.settings.currency)}\nانقضا: {display(d['expires_at'])} | استفاده: {fa(d['used'])}/{fa(d['max_uses'])} | "
                + ("فعال" if active else "پایان‌یافته")
            )
            if not public:
                actions = []
                if active:
                    actions.append(
                        (f"تأیید استفاده {d['code']}", f"redeempreview:{d['id']}")
                    )
                if d["used"]:
                    actions.append(
                        ("🕒 سوابق استفاده", f"discount_history:{d['id']}:0")
                    )
                if actions:
                    buttons.append(actions)
        if not page:
            lines.append("هنوز تخفیفی ثبت نشده.")
        nav = []
        base = "mydiscounts" if public else f"discounts:{cid}"
        if offset:
            nav.append(("⬅️ قبلی", f"{base}:{max(0, offset - 10)}"))
        if len(discounts) > offset + 10:
            nav.append(("بعدی ➡️", f"{base}:{offset + 10}"))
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
            f"🎟 {d['code']}\nمشتری: {name(d)}\nتخفیف: {discount_label(d, self.settings.currency)}\nباقی‌مانده: {fa(d['max_uses'] - d['used'])} بار\nآیا استفاده تأیید می‌شود؟",
            [("✅ تأیید استفاده", f"redeem:{did}"), ("لغو", "adminclub")],
        )

    def discounts_actions(self, chat, action, parts):
        if action == "discounts":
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
                buttons.append(
                    ("⬅️ قبلی", f"discount_history:{did}:{max(0, offset - 10)}")
                )
            if len(records) > 10:
                buttons.append(("بعدی ➡️", f"discount_history:{did}:{offset + 10}"))
            rows = [buttons] if buttons else []
            rows.append([("↩️ تخفیف‌ها", f"discounts:{d['customer_id']}"), MENU])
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

    def discounts_steps(self, chat, step, data, text):
        if step == "discount_amount":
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
            self.store.insert_record(
                "discounts",
                (
                    data["cid"],
                    code,
                    data["kind"],
                    data["amount"],
                    data["expires"],
                    max_uses,
                    now(),
                    self.update_id,
                ),
                ignore_duplicate=True,
            )
            d = self.store.one(
                "SELECT * FROM discounts WHERE source_update=?", self.update_id
            )
            self.store.clear_session(chat)
            self.send(
                chat,
                f"✅ کد تخفیف {d['code']} ساخته شد. مشتری آن را در بخش تخفیف‌های من خواهد دید.",
                [("🎟 تاریخچه تخفیف‌ها", f"discounts:{data['cid']}"), CLUB],
            )
        elif step == "redeem_code":
            d = self.store.one("SELECT id FROM discounts WHERE code=?", text.upper())
            if not d:
                raise ValueError("کد تخفیف پیدا نشد.")
            self.redeem_preview(chat, d["id"])
