"""Validate callback payloads before dispatching to a feature handler."""

import re

NO_ARGS = frozenset(
    "home cafemenu suggest anonymous club link admin adminclub newcustomer search "
    "redeemcode groupmessage".split()
)
ONE_ID = frozenset(
    "customer editcustomer newvisit visitnow visit editvisit neworder editorder "
    "feedbackone replyfeedback closefeedback newdiscount redeempreview redeem "
    "message sendcampaign cancelcampaign campaign deletecustomer confirmdelete".split()
)
ONE_OFFSET = frozenset("list loyal results feedback select campaigns".split())
ID_OFFSET = frozenset(
    "visits orderpage discount_history toggle customerhistory".split()
)


def callback_parts(command):
    """Reject malformed or oversized callback data before a handler indexes it."""
    if not isinstance(command, str) or not 1 <= len(command.encode("utf-8")) <= 64:
        raise ValueError("گزینه نامعتبر است.")
    parts = command.split(":")
    action, args = parts[0], parts[1:]
    if action in NO_ARGS:
        fields = ()
    elif action in ONE_ID:
        fields = ("id",)
    elif action in ONE_OFFSET:
        fields = ("offset",)
    elif action in ID_OFFSET:
        fields = ("id", "offset")
    elif action == "discounts":
        fields = ("id",) if len(args) == 1 else ("id", "offset")
    elif action == "mydiscounts":
        fields = () if not args else ("offset",)
    elif action == "cafesection":
        fields = ("section",)
    elif action == "opt":
        fields = ("opt",)
    elif action == "editfield":
        fields = ("id", "customer_field")
    elif action == "discountkind":
        fields = ("id", "discount_kind")
    else:
        raise ValueError("گزینه نامعتبر است.")
    if len(args) != len(fields):
        raise ValueError("گزینه نامعتبر است.")
    for value, field in zip(args, fields):
        if field in ("id", "offset"):
            valid = bool(re.fullmatch(r"[0-9]{1,19}", value)) and (
                (1 if field == "id" else 0) <= int(value) <= 2**63 - 1
            )
        elif field == "section":
            valid = bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", value))
        elif field == "opt":
            valid = value in ("0", "1")
        elif field == "customer_field":
            valid = value in ("first_name", "last_name", "phone")
        else:
            valid = value in ("percent", "fixed")
        if not valid:
            raise ValueError("گزینه نامعتبر است.")
    return parts


class Router:
    def admin_callback(self, chat, action, parts):
        if chat not in self.admins:
            self.main(chat)
            return
        if action == "admin":
            self.admin(chat)
            return
        if action == "adminclub":
            self.club_admin(chat)
            return
        if action in (
            "newcustomer",
            "search",
            "list",
            "loyal",
            "results",
            "customer",
            "editcustomer",
            "editfield",
            "newvisit",
            "visitnow",
            "visits",
            "visit",
            "orderpage",
            "editvisit",
            "neworder",
            "editorder",
            "deletecustomer",
            "confirmdelete",
        ):
            self.customers_actions(chat, action, parts)
            return
        if action in (
            "discounts",
            "discount_history",
            "newdiscount",
            "discountkind",
            "redeemcode",
            "redeempreview",
            "redeem",
        ):
            self.discounts_actions(chat, action, parts)
            return
        if action in (
            "message",
            "select",
            "toggle",
            "groupmessage",
            "sendcampaign",
            "cancelcampaign",
            "campaigns",
            "customerhistory",
            "campaign",
        ):
            self.campaigns_actions(chat, action, parts)
            return
        if action in ("feedback", "feedbackone", "replyfeedback", "closefeedback"):
            self.feedback_actions(chat, action, parts)
            return
        self.admin(chat)

    def admin_text(self, chat, step, data, text):
        if chat not in self.admins:
            self.main(chat)
            return
        if step in (
            "first_name",
            "last_name",
            "phone",
            "search",
            "edit_field",
            "visit_date",
            "edit_visit",
            "order_desc",
            "order_qty",
            "order_amount",
        ):
            self.customers_steps(chat, step, data, text)
            return
        if step in (
            "discount_amount",
            "discount_expiry",
            "discount_uses",
            "redeem_code",
        ):
            self.discounts_steps(chat, step, data, text)
            return
        if step in ("compose",):
            self.campaigns_steps(chat, step, data, text)
            return
        if step in ("reply_feedback",):
            self.feedback_steps(chat, step, data, text)
            return
        self.admin(chat)
