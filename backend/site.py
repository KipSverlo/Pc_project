"""Owner-maintained storefront settings."""

import os
import re


def _value(name, default=""):
    return (os.getenv(name) or default).strip()


SITE = {
    "name": _value("SITE_NAME", "NEON / PC"),
    "legal_name": _value("SELLER_LEGAL_NAME"),
    "inn": _value("SELLER_INN"),
    "ogrn": _value("SELLER_OGRN"),
    "phone": _value("SELLER_PHONE"),
    "email": _value("SELLER_EMAIL"),
    "telegram": _value("SELLER_TELEGRAM").lstrip("@"),
    "address": _value("SELLER_ADDRESS"),
    "hours": _value("SELLER_HOURS"),
    "delivery": _value("SITE_DELIVERY", "Условия и стоимость доставки уточните у менеджера."),
    "warranty": _value("SITE_WARRANTY", "Условия гарантии уточните у менеджера перед оплатой."),
    "payment": _value("SITE_PAYMENT", "Порядок оплаты согласуется с менеджером."),
}

SITE["phone_href"] = re.sub(r"[^\d+]", "", SITE["phone"])
SITE["telegram_url"] = f"https://t.me/{SITE['telegram']}" if re.fullmatch(r"[A-Za-z0-9_]{5,32}", SITE["telegram"]) else ""
SITE["has_contacts"] = any(SITE[key] for key in ("phone", "email", "telegram_url", "address"))
SITE["has_requisites"] = bool(SITE["legal_name"])
