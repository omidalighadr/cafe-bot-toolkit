"""Telegram handlers for customers."""

from calendar_fa import display, fa, parse
from handlers.common import ADMIN, MENU, money, name, number, short
from storage import normalize_phone, now


class CustomerHandlers:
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
        badge = (
            "⭐ مشتری وفادار"
            if counts["n"] >= self.store.loyalty_visits
            else "🌱 عضو باشگاه"
        )
        self.send(
            chat,
            f"🎁 {name(c)} عزیز، خوش اومدی!\n{badge}\nمراجعات {fa(self.store.loyalty_days)} روز اخیر: {fa(counts['n'])}\nپیام‌های باشگاه: "
            + ("فعال" if c["marketing_opt_in"] else "غیرفعال"),
            [("🎟 تخفیف‌های من", "mydiscounts")],
            (
                [("🔕 لغو پیام‌های باشگاه", "opt:0")]
                if c["marketing_opt_in"]
                else [("🔔 دریافت پیام‌های باشگاه", "opt:1")]
            ),
            [MENU],
        )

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
                    f"{short(name(c))} · {fa(c['visits'])} مراجعه"
                    + (" ⭐" if c["recent"] >= self.store.loyalty_visits else ""),
                    f"customer:{c['id']}",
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
            pagination.append(("⬅️ قبلی", f"{command}:{max(0, offset - 10)}"))
        if len(rows) > 10:
            pagination.append(("بعدی ➡️", f"{command}:{offset + 10}"))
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
            f"👤 {name(c)}\n📱 {c['phone']}\nمراجعات: {fa(stats['n'])}\nآخرین مراجعه: {display(stats['latest'])}\n{fa(self.store.loyalty_days)} روز اخیر: {fa(stats['recent'] or 0)}\nسفارش‌ها: {fa(totals['n'])}\nجمع مبلغ: {money(totals['total'], self.settings.currency)}\nتلگرام: "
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
            [("🗑 حذف پرونده", f"deletecustomer:{customer_id}")],
            [ADMIN, MENU],
        )

    def visits(self, chat, customer, offset):
        rows = self.store.all(
            "SELECT * FROM visits WHERE customer_id=? ORDER BY visited_at DESC,id DESC LIMIT 11 OFFSET ?",
            customer,
            offset,
        )
        buttons = [[(display(v["visited_at"]), f"visit:{v['id']}")] for v in rows[:10]]
        nav = []
        if offset:
            nav.append(("⬅️ قبلی", f"visits:{customer}:{max(0, offset - 10)}"))
        if len(rows) > 10:
            nav.append(("بعدی ➡️", f"visits:{customer}:{offset + 10}"))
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
                    f"✏️ {short(o['description'], 28)} · {money(o['amount'], self.settings.currency)}",
                    f"editorder:{o['id']}",
                )
            ]
            for o in orders[:10]
        ]
        nav = []
        if offset:
            nav.append(("⬅️ قبلی", f"orderpage:{visit_id}:{max(0, offset - 10)}"))
        if len(orders) > 10:
            nav.append(("بعدی ➡️", f"orderpage:{visit_id}:{offset + 10}"))
        if nav:
            rows.append(nav)
        rows += [
            [
                ("➕ ثبت سفارش", f"neworder:{visit_id}"),
                ("✏️ تاریخ مراجعه", f"editvisit:{visit_id}"),
            ],
            [("↩️ پرونده مشتری", f"customer:{v['customer_id']}"), MENU],
        ]
        self.store.clear_session(chat)
        details = "\n".join(
            f"• {short(o['description'], 120)} | {fa(o['quantity'])} عدد | {money(o['amount'], self.settings.currency)}"
            for o in orders[:10]
        )
        self.send(
            chat,
            f"📅 مراجعه {display(v['visited_at'])}\nتعداد سفارش: {fa(total['n'])}\nجمع سفارش‌ها: {money(total['total'], self.settings.currency)}\n{details}",
            *rows,
        )

    def create_visit(self, chat, cid, when):
        if when > now():
            raise ValueError("تاریخ مراجعه نمی‌تواند در آینده باشد.")
        self.store.insert_record(
            "visits", (cid, when, self.update_id), ignore_duplicate=True
        )
        v = self.store.one(
            "SELECT id FROM visits WHERE source_update=?", self.update_id
        )
        self.send(chat, "✅ مراجعه ثبت شد.")
        self.visit(chat, v["id"])

    def customers_actions(self, chat, action, parts):
        if action == "newcustomer":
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
        elif action == "deletecustomer":
            cid = int(parts[1])
            customer = self.store.customer(cid)
            if not customer:
                raise ValueError("پرونده پیدا نشد.")
            self.store.set_session(chat, "delete_confirm", {"cid": cid})
            self.send(
                chat,
                f"پرونده {name(customer)} و مراجعات، سفارش‌ها، تخفیف‌ها و سابقه دریافت پیام حذف شوند؟ "
                "نسخه‌های پشتیبان موجود تا پایان زمان نگهداری باقی می‌مانند.",
                [("🗑 تأیید حذف", f"confirmdelete:{cid}"), ("لغو", f"customer:{cid}")],
            )
        elif action == "confirmdelete":
            cid = int(parts[1])
            step, data = self.store.session(chat)
            if step != "delete_confirm" or data.get("cid") != cid:
                raise ValueError("ابتدا حذف پرونده را تأیید کن.")
            self.store.delete_customer(cid)
            self.store.clear_session(chat)
            self.send(chat, "✅ پرونده و سوابق مرتبط حذف شدند.", [ADMIN, MENU])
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

    def customers_steps(self, chat, step, data, text):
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
                    [("👤 پرونده مشتری", f"customer:{existing['id']}"), ADMIN],
                )
                self.store.clear_session(chat)
                return
            cid = self.store.insert_record(
                "customers", (data["first_name"], data["last_name"], phone, now())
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
            if not c:
                raise ValueError("پرونده پیدا نشد.")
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
                self.store.insert_record(
                    "orders",
                    (
                        data["vid"],
                        data["description"],
                        data["quantity"],
                        amount,
                        self.update_id,
                    ),
                    ignore_duplicate=True,
                )
            self.send(chat, "✅ سفارش ذخیره شد.")
            self.visit(chat, data["vid"])
