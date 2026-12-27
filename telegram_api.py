"""Small Telegram Bot API client; errors never include the token or request URL."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TelegramError(Exception):
    def __init__(self, code=None, retry_after=None):
        super().__init__("ارتباط با تلگرام ناموفق بود.")
        self.code = code
        self.retry_after = retry_after


class Telegram:
    def __init__(self, token):
        self.base = "https://api.telegram.org/bot" + token + "/"

    def call(self, method, **params):
        body = json.dumps(params, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.base + method, data=body, headers={"Content-Type": "application/json"}
        )
        try:
            with urlopen(request, timeout=40) as response:
                result = json.load(response)
        except HTTPError as error:
            try:
                result = json.load(error)
                retry_after = result.get("parameters", {}).get("retry_after")
            except (ValueError, OSError):
                retry_after = None
            raise TelegramError(error.code, retry_after) from None
        except (URLError, OSError, ValueError):
            raise TelegramError() from None
        if not result.get("ok"):
            raise TelegramError(
                result.get("error_code"),
                result.get("parameters", {}).get("retry_after"),
            )
        return result["result"]

    def send(self, chat, text, markup=None):
        params = {
            "chat_id": chat,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if markup:
            params["reply_markup"] = markup
        return self.call("sendMessage", **params)

    def answer(self, query_id):
        try:
            self.call("answerCallbackQuery", callback_query_id=query_id)
        except TelegramError:
            pass

    def updates(self, offset):
        return self.call(
            "getUpdates",
            offset=offset,
            timeout=25,
            allowed_updates=["message", "callback_query"],
        )
