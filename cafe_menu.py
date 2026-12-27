"""Render a cafe's configurable menu in Persian."""

from calendar_fa import fa


def price_text(amount, currency):
    return fa(f"{amount:,}").replace(",", "٬") + " " + currency


def section_text(section, currency):
    lines = [section["title"], f"قیمت‌ها به {currency} است.", ""]
    for item in section["items"]:
        price = item.get("price")
        label = (
            "قیمت روز؛ از کافه بپرس!" if price is None else price_text(price, currency)
        )
        lines.append(f"• {item['name']} — {label}")
    if section.get("note"):
        lines.append(section["note"])
    return "\n".join(lines)
