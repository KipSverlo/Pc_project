"""Optional staff notifications. No order contacts are sent."""

import logging
import os

import httpx

log = logging.getLogger("pc.notify")


def _config():
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), os.getenv("TELEGRAM_CHAT_ID", "").strip()


def live_mode():
    return os.getenv("APP_MODE", "development") == "production"


def telegram_configured():
    return live_mode() and all(_config())


def notify_order(order_id, event):
    if not telegram_configured():
        log.info("Локальное уведомление: заказ №%s, %s", order_id, event)
        return False
    token, chat_id = _config()
    try:
        with httpx.Client(timeout=8, follow_redirects=False) as client:
            response = client.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                   json={"chat_id": chat_id, "text": f"Заказ №{order_id}: {event}"})
        if response.is_success and response.json().get("ok") is True:
            return True
        log.warning("Telegram: ошибка отправки, HTTP %s", response.status_code)
    except (httpx.HTTPError, ValueError, AttributeError):
        log.warning("Telegram: ошибка соединения или ответа")
    return False


# HTTP client debug logs can contain the Telegram token in its request URL.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
