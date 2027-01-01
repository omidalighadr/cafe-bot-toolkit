"""Load a cafe's public-facing business settings from a local JSON file."""

import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    cafe_name: str
    currency: str
    loyalty_visits: int
    loyalty_days: int
    menu: dict
    backup_retention_days: int = 0

    @property
    def welcome(self):
        return f"☕ به {self.cafe_name} خوش آمدید! از همراهی شما ممنونیم."


def load_settings(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Cafe configuration must be a JSON object")
    for key in ("cafe_name", "currency"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"{key} must be a nonempty string")
    for key in ("loyalty_visits", "loyalty_days"):
        if type(data.get(key)) is not int or not 1 <= data[key] <= 3650:
            raise ValueError(f"{key} must be an integer from 1 to 3650")
    retention = data.get("backup_retention_days", 0)
    if type(retention) is not int or not 0 <= retention <= 3650:
        raise ValueError("backup_retention_days must be an integer from 0 to 3650")
    menu = data.get("menu")
    if not isinstance(menu, dict):
        raise ValueError("menu must be an object")
    for key, section in menu.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", key):
            raise ValueError("Invalid menu section key")
        if (
            not isinstance(section, dict)
            or not isinstance(section.get("title"), str)
            or not section["title"].strip()
        ):
            raise ValueError("Each menu section requires a nonempty title")
        if "note" in section and not isinstance(section["note"], str):
            raise ValueError("Menu notes must be strings")
        if not isinstance(section.get("items"), list):
            raise ValueError("Each menu section requires an items array")
        for item in section["items"]:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or not item["name"].strip()
            ):
                raise ValueError("Each item requires a nonempty name")
            price = item.get("price")
            if price is not None and (type(price) is not int or price < 0):
                raise ValueError("Menu prices must be nonnegative integers or null")
    return Settings(
        data["cafe_name"],
        data["currency"],
        data["loyalty_visits"],
        data["loyalty_days"],
        menu,
        retention,
    )
