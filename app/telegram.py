"""Telegram Bot API: sending notifications and polling for new messages."""
from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Optional

import requests

from app.config import BOT_TOKEN, CHAT_ID
from app.logger import get_logger

logger = get_logger(__name__)

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"


HTML_TAG_RE = re.compile(r"<[^>]+>")


def _plain_text(text: str) -> str:
    return html.unescape(HTML_TAG_RE.sub("", text))


def _safe_url(url: str) -> str:
    # Telegram's HTML parser rejects a raw "&" (common in Flipkart/Amazon
    # query strings), which used to make every in-stock/price alert fail.
    return html.escape(url, quote=True)


def _post(method: str, data: Dict[str, Any], files: Optional[Dict[str, Any]] = None) -> requests.Response:
    return requests.post(f"{TELEGRAM_API}/{method}", data=data, files=files, timeout=30)


def send_message(text: str, photo_path: Optional[str] = None, chat_id: str = CHAT_ID) -> bool:
    """Send a text message, optionally attaching a screenshot. Never raises."""
    method = "sendPhoto" if photo_path else "sendMessage"
    try:
        if photo_path:
            with open(photo_path, "rb") as photo:
                response = _post(
                    method,
                    {"chat_id": chat_id, "caption": text, "parse_mode": "HTML"},
                    files={"photo": photo},
                )
        else:
            response = _post(
                method,
                {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": False,
                },
            )

        if response.ok:
            return True

        description = response.text[:500]
        logger.error("Telegram %s failed (%s): %s", method, response.status_code, description)

        # A single unescaped character must never cost the user an alert.
        # If Telegram rejects our HTML, retry once as plain text.
        if response.status_code == 400 and "parse" in description.lower():
            plain = _plain_text(text)
            if photo_path:
                with open(photo_path, "rb") as photo:
                    response = _post(
                        "sendPhoto",
                        {"chat_id": chat_id, "caption": plain},
                        files={"photo": photo},
                    )
            else:
                response = _post(
                    "sendMessage",
                    {"chat_id": chat_id, "text": plain, "disable_web_page_preview": False},
                )
            if response.ok:
                logger.info("Telegram accepted the message as plain text after an HTML parse error")
                return True
            logger.error(
                "Telegram retry failed (%s): %s", response.status_code, response.text[:500]
            )
        return False
    except Exception as exc:
        logger.error("Failed to send Telegram message: %s", exc)
        return False


def get_updates(offset: int) -> List[Dict[str, Any]]:
    """Short-poll new messages since `offset`. Never raises -- returns []
    on any failure so a Telegram outage doesn't break stock checking."""
    try:
        response = requests.get(
            f"{TELEGRAM_API}/getUpdates",
            params={"offset": offset, "timeout": 0},
            timeout=30,
        )
        if not response.ok:
            logger.error(
                "Failed to fetch Telegram updates (%s): %s",
                response.status_code,
                response.text[:500],
            )
            return []
        return response.json().get("result", [])
    except Exception as exc:
        logger.error("Failed to fetch Telegram updates: %s", exc)
        return []


def notify_in_stock(title: str, price: Optional[str], url: str, chat_id: str = CHAT_ID) -> bool:
    price_line = f"\n\U0001f4b0 Price: <b>{html.escape(price)}</b>" if price else ""
    message = (
        "\U0001f7e2 <b>IN STOCK!</b>\n\n"
        f"{html.escape(title)}{price_line}\n"
        f"\U0001f517 {_safe_url(url)}"
    )
    return send_message(message, chat_id=chat_id)


def notify_out_of_stock(title: str, chat_id: str = CHAT_ID) -> bool:
    message = f"\U0001f534 Now OUT OF STOCK.\n{html.escape(title)}"
    return send_message(message, chat_id=chat_id)


def notify_price_change(
    old_price: Optional[str], new_price: Optional[str], url: str, chat_id: str = CHAT_ID
) -> bool:
    message = (
        "\U0001f4b8 <b>Price changed</b>\n\n"
        f"Old: {html.escape(old_price) if old_price else 'unknown'}\n"
        f"New: {html.escape(new_price) if new_price else 'unknown'}\n"
        f"\U0001f517 {_safe_url(url)}"
    )
    return send_message(message, chat_id=chat_id)


def notify_validation_failure(reason: str, url: str = "", chat_id: str = CHAT_ID) -> bool:
    url_line = f"\n\U0001f517 {_safe_url(url)}" if url else ""
    message = (
        "⚠️ <b>Product page changed. Please verify manually.</b>\n\n"
        f"Reason: {html.escape(reason)}{url_line}"
    )
    return send_message(message, chat_id=chat_id)


def notify_error(reason: str, photo_path: Optional[str] = None, chat_id: str = CHAT_ID) -> bool:
    message = f"❗ Monitor error:\n{html.escape(reason)}"
    return send_message(message, photo_path=photo_path, chat_id=chat_id)
