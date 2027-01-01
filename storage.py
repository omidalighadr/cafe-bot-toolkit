"""Persistent cafe records and transactional operations."""

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_phone(value):
    value = value.translate(DIGITS).strip()
    if not re.fullmatch(r"[+0-9\s()\-]+", value):
        raise ValueError("شماره موبایل معتبر نیست.")
    value = re.sub(r"[\s()\-]", "", value)
    if value.startswith("0098"):
        value = "+98" + value[4:]
    elif value.startswith("98") and len(value) == 12:
        value = "+" + value
    elif re.fullmatch(r"09\d{9}", value):
        value = "+98" + value[1:]
    elif re.fullmatch(r"9\d{9}", value):
        value = "+98" + value
    if not re.fullmatch(r"\+[1-9]\d{7,14}", value):
        raise ValueError("شماره موبایل را با ۰۹ یا کد کشور وارد کن.")
    if value.startswith("+98") and not re.fullmatch(r"\+989\d{9}", value):
        raise ValueError("شماره موبایل ایران معتبر نیست.")
    return value


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    telegram_id INTEGER UNIQUE,
    telegram_username TEXT,
    linked_at TEXT,
    marketing_opt_in INTEGER NOT NULL DEFAULT 0 CHECK(marketing_opt_in IN (0,1)),
    marketing_changed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS visits (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    visited_at TEXT NOT NULL,
    source_update INTEGER UNIQUE
);
CREATE INDEX IF NOT EXISTS visits_customer ON visits(customer_id, visited_at);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES visits(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    amount INTEGER NOT NULL CHECK(amount >= 0),
    source_update INTEGER UNIQUE
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    anonymous INTEGER NOT NULL CHECK(anonymous IN (0,1)),
    sender_id INTEGER,
    sender_username TEXT,
    sender_name TEXT,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    closed_at TEXT,
    notification_sent INTEGER NOT NULL DEFAULT 0,
    source_update INTEGER NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS feedback_replies (
    id INTEGER PRIMARY KEY,
    feedback_id INTEGER NOT NULL REFERENCES feedback(id),
    body TEXT NOT NULL,
    sent_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS discounts (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    code TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('percent','fixed')),
    amount INTEGER NOT NULL CHECK(amount > 0),
    expires_at TEXT NOT NULL,
    max_uses INTEGER NOT NULL CHECK(max_uses > 0),
    created_at TEXT NOT NULL,
    source_update INTEGER UNIQUE
);
CREATE TABLE IF NOT EXISTS redemptions (
    id INTEGER PRIMARY KEY,
    discount_id INTEGER NOT NULL REFERENCES discounts(id),
    visit_id INTEGER REFERENCES visits(id),
    redeemed_at TEXT NOT NULL,
    admin_id INTEGER NOT NULL,
    source_update INTEGER NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY,
    admin_id INTEGER NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','sending','done','cancelled'))
);
CREATE TABLE IF NOT EXISTS deliveries (
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sending','sent','failed','skipped','unknown')),
    sent_at TEXT,
    PRIMARY KEY(campaign_id, customer_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    chat_id INTEGER PRIMARY KEY,
    step TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
PRAGMA user_version = 1;
"""


class Store:
    def __init__(self, path, *, loyalty_visits=3, loyalty_days=60):
        if (
            type(loyalty_visits) is not int
            or type(loyalty_days) is not int
            or not (1 <= loyalty_visits <= 3650 and 1 <= loyalty_days <= 3650)
        ):
            raise ValueError("Invalid loyalty configuration")
        self.loyalty_visits = loyalty_visits
        self.loyalty_days = loyalty_days
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(self.path, timeout=10)
        os.chmod(self.path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            self.db.close()
            raise RuntimeError("نسخه دیتابیس به‌روزتر از برنامه است.")
        self.db.executescript(SCHEMA)
        # A delivery interrupted during transmission has an uncertain outcome.
        with self.db:
            self.db.execute(
                "UPDATE deliveries SET status='unknown' WHERE status='sending'"
            )
            # Pending recipients were never sent anything and may safely resume.
            self.db.execute(
                """UPDATE campaigns SET status='done' WHERE status='sending'
                AND NOT EXISTS (SELECT 1 FROM deliveries WHERE campaign_id=campaigns.id
                                AND status IN ('pending','sending'))"""
            )

    def one(self, sql, *params):
        return self.db.execute(sql, params).fetchone()

    def all(self, sql, *params):
        return self.db.execute(sql, params).fetchall()

    def write(self, sql, *params):
        with self.db:
            return self.db.execute(sql, params).lastrowid

    def session(self, chat):
        row = self.one("SELECT step,data FROM sessions WHERE chat_id=?", chat)
        return (row["step"], json.loads(row["data"])) if row else ("", {})

    def set_session(self, chat, step, data=None):
        self.write(
            "INSERT INTO sessions VALUES (?,?,?) ON CONFLICT(chat_id) DO UPDATE SET step=excluded.step,data=excluded.data",
            chat,
            step,
            json.dumps(data or {}, ensure_ascii=False),
        )

    def clear_session(self, chat):
        self.write("DELETE FROM sessions WHERE chat_id=?", chat)

    def meta(self, key, default=None):
        row = self.one("SELECT value FROM metadata WHERE key=?", key)
        return row["value"] if row else default

    def set_meta(self, key, value):
        self.write(
            "INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            key,
            str(value),
        )

    def customer(self, customer_id):
        return self.one("SELECT * FROM customers WHERE id=?", customer_id)

    def cutoff(self):
        return (
            datetime.now(timezone.utc) - timedelta(days=self.loyalty_days)
        ).isoformat(timespec="seconds")

    def rank(self, *, loyal=False, search=None, limit=15, offset=0):
        sql = """SELECT c.*, COUNT(v.id) AS visits, MAX(v.visited_at) AS last_visit,
          SUM(CASE WHEN v.visited_at >= ? THEN 1 ELSE 0 END) AS recent
          FROM customers c LEFT JOIN visits v ON c.id=v.customer_id"""
        params = [self.cutoff()]
        if search is not None:
            phone = search.translate(DIGITS)
            try:
                phone = normalize_phone(phone)
            except ValueError:
                pass
            sql += (
                " WHERE (c.first_name || ' ' || c.last_name) LIKE ? OR c.phone LIKE ?"
            )
            params += ["%" + search + "%", "%" + phone + "%"]
        sql += " GROUP BY c.id"
        if loyal:
            sql += " HAVING recent >= ?"
            params.append(self.loyalty_visits)
        sql += " ORDER BY visits DESC,c.id ASC LIMIT ? OFFSET ?"
        return self.all(sql, *params, limit, offset)

    def connect_customer(self, phone, telegram_id, username):
        try:
            with self.db:
                # Match and update in one statement to prevent concurrent linking
                # requests from overwriting the first account.
                result = self.db.execute(
                    """UPDATE customers SET telegram_id=?,telegram_username=?,linked_at=COALESCE(linked_at,?)
                    WHERE phone=? AND (telegram_id IS NULL OR telegram_id=?)""",
                    (telegram_id, username, now(), phone, telegram_id),
                )
                row = self.one("SELECT id FROM customers WHERE phone=?", phone)
                if not row:
                    raise ValueError(
                        "پرونده‌ای با این شماره پیدا نشد. از کافه بخواه ثبتت کند."
                    )
                if not result.rowcount:
                    raise ValueError(
                        "این پرونده قبلاً به حساب دیگری متصل شده است. با مدیر کافه هماهنگ کن."
                    )
                return row["id"]
        except sqlite3.IntegrityError:
            raise ValueError("حساب تلگرام قبلاً به پرونده دیگری متصل است.") from None

    RECORD_FIELDS = {
        "customers": ("first_name", "last_name", "phone", "created_at"),
        "visits": ("customer_id", "visited_at", "source_update"),
        "orders": ("visit_id", "description", "quantity", "amount", "source_update"),
        "campaigns": ("admin_id", "body", "created_at"),
        "discounts": (
            "customer_id",
            "code",
            "kind",
            "amount",
            "expires_at",
            "max_uses",
            "created_at",
            "source_update",
        ),
    }

    def insert_record(self, table, values, *, ignore_duplicate=False):
        """Use non-recycled IDs after deletions so old callback buttons stay stale."""
        with self.db:
            return self._insert_record(table, values, ignore_duplicate=ignore_duplicate)

    def _insert_record(self, table, values, *, ignore_duplicate=False):
        fields = self.RECORD_FIELDS[table]
        if len(values) != len(fields):
            raise ValueError("Invalid record values")
        clause = "INSERT OR IGNORE" if ignore_duplicate else "INSERT"
        columns = ",".join(fields)
        placeholders = ",".join("?" for _ in fields)
        sql = f"""{clause} INTO {table}(id,{columns})
            SELECT MAX(COALESCE(MAX(id),0),COALESCE(
                (SELECT CAST(value AS INTEGER) FROM metadata WHERE key=?),0))+1,
                {placeholders} FROM {table}"""
        return self.db.execute(sql, (f"highwater_{table}", *values)).lastrowid

    def delete_customer(self, customer_id):
        """Remove a customer and their visits, orders, discounts and deliveries."""
        with self.db:
            for table in self.RECORD_FIELDS:
                self.db.execute(
                    f"""INSERT INTO metadata(key,value)
                    SELECT ?, CAST(COALESCE(MAX(id),0) AS TEXT) FROM {table} WHERE 1
                    ON CONFLICT(key) DO UPDATE SET value=CAST(
                        MAX(CAST(metadata.value AS INTEGER),CAST(excluded.value AS INTEGER)) AS TEXT)""",
                    (f"highwater_{table}",),
                )
            if not self.customer(customer_id):
                raise ValueError("پرونده پیدا نشد.")
            campaigns = [
                row[0]
                for row in self.db.execute(
                    "SELECT campaign_id FROM deliveries WHERE customer_id=?",
                    (customer_id,),
                )
            ]
            self.db.execute(
                "DELETE FROM deliveries WHERE customer_id=?", (customer_id,)
            )
            self.db.executemany(
                """DELETE FROM campaigns WHERE id=? AND NOT EXISTS
                (SELECT 1 FROM deliveries WHERE campaign_id=campaigns.id)""",
                [(campaign,) for campaign in campaigns],
            )
            self.db.execute(
                """DELETE FROM redemptions WHERE discount_id IN
                (SELECT id FROM discounts WHERE customer_id=?)
                OR visit_id IN (SELECT id FROM visits WHERE customer_id=?)""",
                (customer_id, customer_id),
            )
            self.db.execute("DELETE FROM discounts WHERE customer_id=?", (customer_id,))
            self.db.execute("DELETE FROM customers WHERE id=?", (customer_id,))

    def discounts(self, customer_id):
        return self.all(
            """SELECT d.*,COUNT(r.id) AS used FROM discounts d
            LEFT JOIN redemptions r ON d.id=r.discount_id WHERE d.customer_id=?
            GROUP BY d.id ORDER BY d.id DESC""",
            customer_id,
        )

    def redeem(self, discount_id, admin_id, update_id):
        timestamp = now()
        with self.db:
            # The INSERT takes the SQLite write lock before evaluating the use
            # limit, expiry and idempotency conditions.
            result = self.db.execute(
                """INSERT INTO redemptions(discount_id,redeemed_at,admin_id,source_update)
                SELECT d.id,?,?,? FROM discounts d
                WHERE d.id=? AND d.expires_at>?
                AND (SELECT COUNT(*) FROM redemptions WHERE discount_id=d.id)<d.max_uses
                AND NOT EXISTS (SELECT 1 FROM redemptions WHERE source_update=?)""",
                (timestamp, admin_id, update_id, discount_id, timestamp, update_id),
            )
            if result.rowcount:
                return
            if self.one("SELECT id FROM redemptions WHERE source_update=?", update_id):
                return
            raise ValueError("این کد منقضی شده یا تعداد استفاده مجاز آن تمام شده است.")

    def draft_campaign(self, admin_id, text, customer_ids):
        with self.db:
            campaign = self._insert_record("campaigns", (admin_id, text, now()))
            self.db.executemany(
                "INSERT INTO deliveries(campaign_id,customer_id) VALUES (?,?)",
                [(campaign, cid) for cid in set(customer_ids)],
            )
        return campaign

    def backup(self, directory, *, manual=False):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        date = datetime.now(timezone.utc).strftime(
            "%Y-%m-%d_%H-%M-%S" if manual else "%Y-%m-%d"
        )
        target = directory / ("cafe-" + date + ".sqlite3")
        if target.exists():
            return target
        with NamedTemporaryFile(
            dir=directory, prefix=".cafe-backup-", suffix=".tmp", delete=False
        ) as file:
            temporary = Path(file.name)
        try:
            copy = sqlite3.connect(temporary)
            try:
                self.db.backup(copy)
                # Backups preserve message content without retaining anonymous routes.
                copy.execute("PRAGMA secure_delete=ON")
                with copy:
                    copy.execute("UPDATE feedback SET sender_id=NULL WHERE anonymous=1")
                    copy.execute("DELETE FROM sessions WHERE step='anonymous'")
                copy.execute("VACUUM")
                result = copy.execute("PRAGMA integrity_check").fetchone()[0]
                if result != "ok":
                    raise RuntimeError("اعتبارسنجی پشتیبان ناموفق بود.")
            finally:
                copy.close()
            os.chmod(temporary, 0o600)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def prune_backups(self, directory, retention_days):
        """Expire dated toolkit backups only when retention is explicitly enabled."""
        if type(retention_days) is not int or retention_days < 0:
            raise ValueError("Invalid backup retention")
        if retention_days == 0:
            return 0
        limit = datetime.now(timezone.utc) - timedelta(days=retention_days)
        candidates = []
        for path in Path(directory).glob("cafe-*.sqlite3"):
            if path.is_symlink() or not path.is_file():
                continue
            match = re.fullmatch(
                r"cafe-(\d{4}-\d{2}-\d{2}(?:_\d{2}-\d{2}-\d{2})?)\.sqlite3",
                path.name,
            )
            if not match:
                continue
            stamp = match[1]
            try:
                date = datetime.strptime(
                    stamp, "%Y-%m-%d_%H-%M-%S" if "_" in stamp else "%Y-%m-%d"
                ).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            candidates.append((date, path))
        removed = 0
        # Always keep the newest backup, including when all backups are old.
        for date, path in sorted(candidates, reverse=True)[1:]:
            if date < limit:
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    def close(self):
        self.db.close()
