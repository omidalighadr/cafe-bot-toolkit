"""Shared message formatting and navigation helpers."""

from calendar_fa import fa
from storage import DIGITS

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
    return (
        fa(row["amount"]) + "٪"
        if row["kind"] == "percent"
        else money(row["amount"], currency)
    )
