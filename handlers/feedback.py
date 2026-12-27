"""Telegram handlers for feedback."""

import time

from calendar_fa import fa
from handlers.common import ADMIN, MENU
from storage import now
from telegram_api import TelegramError


class FeedbackHandlers:
    def check_feedback_limit(self, chat):
        # Keep only a short-lived, in-memory count, including for anonymous feedback.
        deadline = time.monotonic() - 300
        self.feedback_attempts = {
            key: [stamp for stamp in stamps if stamp > deadline]
            for key, stamps in self.feedback_attempts.items()
            if stamps[-1] > deadline
        }
        stamps = self.feedback_attempts.setdefault(chat, [])
        if len(stamps) >= 3:
            raise ValueError("لطفاً چند دقیقه صبر کن و دوباره پیام بفرست.")
        stamps.append(time.monotonic())

    def feedback_card(self, chat, row):
        label = "🤫 حرف ناشناس" if row["anonymous"] else "💬 پیشنهاد"
        info = ""
        profile = []
        if not row["anonymous"]:
            if row["sender_username"]:
                info = f"\nاز @{row['sender_username']}"
                profile = [
                    ("مشاهده پروفایل", "url:https://t.me/" + row["sender_username"])
                ]
            elif row["sender_id"]:
                info = f"\nاز {row['sender_name'] or 'مشتری'}"
                profile = [("مشاهده پروفایل", f"url:tg://user?id={row['sender_id']}")]
        rows = []
        if not row["closed_at"] and row["sender_id"]:
            rows.append(
                [
                    ("↩️ پاسخ", f"replyfeedback:{row['id']}"),
                    ("🔒 بستن گفتگو", f"closefeedback:{row['id']}"),
                ]
            )
        if profile:
            rows.append(profile)
        rows.append([("📩 صندوق پیام‌ها", "feedback:0"), MENU])
        closed = " (بسته شده)" if row["closed_at"] else ""
        self.send(
            chat, f"{label} #{fa(row['id'])}{closed}{info}\n\n{row['body']}", *rows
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
        self.send(chat, "✅ پیام شما دریافت شد. از همراهی شما ممنونیم. ☕", [MENU])

    def feedback_actions(self, chat, action, parts):
        if action == "feedback":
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
                        f"feedbackone:{r['id']}",
                    )
                ]
                for r in rows[:10]
            ]
            nav = []
            if offset:
                nav.append(("⬅️ قبلی", f"feedback:{max(0, offset - 10)}"))
            if len(rows) > 10:
                nav.append(("بعدی ➡️", f"feedback:{offset + 10}"))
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

    def feedback_steps(self, chat, step, data, text):
        if step == "reply_feedback":
            f = self.store.one("SELECT * FROM feedback WHERE id=?", data["fid"])
            if not f or f["closed_at"] or not f["sender_id"]:
                raise ValueError("این گفتگو بسته شده است.")
            self.send(
                f["sender_id"],
                f"💌 پاسخ {self.settings.cafe_name} به پیام #"
                + fa(f["id"])
                + "\n\n"
                + text,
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
