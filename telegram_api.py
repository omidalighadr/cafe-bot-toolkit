"""Small Telegram Bot API client; errors never include the token or request URL."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TelegramError(Exception):
    def __init__(self, code=None, retry_after=None):
        super().__init__("ارتباط با تلگرام ناموفق بود.")
        self.code = code if type(code) is int else None
        self.retry_after = (
            retry_after if type(retry_after) is int and retry_after > 0 else None
        )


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
                parameters = result.get("parameters", {})
                retry_after = (
                    parameters.get("retry_after")
                    if isinstance(parameters, dict)
                    else None
                )
            except (ValueError, OSError, AttributeError):
                retry_after = None
            raise TelegramError(error.code, retry_after) from None
        except (URLError, OSError, ValueError):
            raise TelegramError() from None
        if not isinstance(result, dict):
            raise TelegramError()
        if result.get("ok") is not True:
            parameters = result.get("parameters")
            code = result.get("error_code")
            raise TelegramError(
                code if type(code) is int else None,
                parameters.get("retry_after") if isinstance(parameters, dict) else None,
            )
        if "result" not in result:
            raise TelegramError()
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

    def updates(self, offset, *, timeout=25):
        updates = self.call(
            "getUpdates",
            offset=offset,
            timeout=timeout,
            limit=100,
            allowed_updates=["message", "callback_query"],
        )
        if not isinstance(updates, list):
            raise TelegramError()
        return updates
