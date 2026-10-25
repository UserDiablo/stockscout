"""Telegram chat-based registration flow: paste a link, then a pincode.

Each run short-polls getUpdates() once (no long-running daemon) and turns
new messages into watchlist registrations. Only messages from the
configured CHAT_ID are processed -- this is a personal bot, not a public
one.
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config import CHAT_ID, PENDING_URL_TTL_SECONDS
from app.logger import get_logger
from app.stores import detect_store, get_checker
from app.telegram import get_updates, send_message
from app.watchlist import find_entry, make_id, new_entry

logger = get_logger(__name__)

URL_RE = re.compile(r"https?://\S+")
INLINE_PINCODE_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")
COMMAND_RE = re.compile(r"^/([a-zA-Z_]+)(?:@\w+)?(?:\s+(.*))?$", re.DOTALL)

HELP_TEXT = (
    "🤖 <b>StockScout</b>\n\n"
    "Send a Flipkart or Amazon product link, then send the 6-digit "
    "delivery pincode.\n\n"
    "<b>Commands</b>\n"
    "/list — show tracked products and their status\n"
    "/remove &lt;number&gt; — stop tracking product number N\n"
    "/remove all — remove every product\n"
    "/help — show this message"
)


def process_telegram_messages(bot_state: Dict[str, Any], watchlist: List[dict]) -> None:
    """Mutates `bot_state` and `watchlist` in place based on new messages."""
    offset = bot_state.get("last_update_id", 0) + 1
    updates = get_updates(offset)

    for update in updates:
        bot_state["last_update_id"] = update["update_id"]

        message = update.get("message")
        if not message or "text" not in message:
            continue

        chat_id = str(message["chat"]["id"])
        if chat_id != CHAT_ID:
            logger.warning("Ignoring message from unrecognized chat_id %s", chat_id)
            continue

        _handle_message(bot_state, watchlist, chat_id, message["text"])


def _handle_message(bot_state: Dict[str, Any], watchlist: List[dict], chat_id: str, text: str) -> None:
    command = _parse_command(text)
    if command:
        _handle_command(watchlist, chat_id, *command)
        return

    url_match = URL_RE.search(text)
    bare_pincode = _bare_pincode(text)

    if url_match:
        url = url_match.group(0)
        detection = detect_store(url)
        if detection is None:
            send_message(
                "⚠️ Unsupported store link. I can only track Flipkart and Amazon product links.",
                chat_id=chat_id,
            )
            return

        store, product_id = detection
        url = get_checker(store).normalize_url(url)

        # Same message also contains a pincode -> register immediately.
        inline_pincode = INLINE_PINCODE_RE.search(text.replace(url, ""))
        if inline_pincode:
            reply = _register_or_update(watchlist, store, url, product_id, inline_pincode.group(0), chat_id)
            bot_state["pending_url"] = None
            send_message(reply, chat_id=chat_id)
            return

        had_pending = bot_state.get("pending_url") is not None
        bot_state["pending_url"] = {
            "url": url,
            "store": store,
            "product_id": product_id,
            "chat_id": chat_id,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }
        prefix = "Replacing your previous pending link. " if had_pending else ""
        send_message(f"{prefix}Got the link. Now send me your pincode for this product.", chat_id=chat_id)
        return

    if bare_pincode:
        pending = bot_state.get("pending_url")
        if pending and pending["chat_id"] == chat_id and not _is_expired(pending):
            reply = _register_or_update(
                watchlist, pending["store"], pending["url"], pending["product_id"], bare_pincode, chat_id
            )
            bot_state["pending_url"] = None
            send_message(reply, chat_id=chat_id)
        else:
            bot_state["pending_url"] = None
            send_message("Send a product link first, then your pincode.", chat_id=chat_id)
        return

    send_message(
        "Send me a Flipkart or Amazon product link, then your pincode, and I'll track it for you.",
        chat_id=chat_id,
    )


def _parse_command(text: str) -> Optional[Tuple[str, str]]:
    match = COMMAND_RE.match(text.strip())
    if not match:
        return None
    return match.group(1).lower(), (match.group(2) or "").strip()


def _handle_command(watchlist: List[dict], chat_id: str, name: str, args: str) -> None:
    if name in ("start", "help"):
        send_message(HELP_TEXT, chat_id=chat_id)
        return

    if name in ("list", "ls", "status"):
        send_message(_format_watchlist(watchlist), chat_id=chat_id)
        return

    if name in ("remove", "delete", "rm"):
        _handle_remove(watchlist, chat_id, args)
        return

    send_message(
        f"Unknown command /{html.escape(name)}.\n\n{HELP_TEXT}",
        chat_id=chat_id,
    )


def _handle_remove(watchlist: List[dict], chat_id: str, args: str) -> None:
    args = args.strip()
    if args.startswith("#"):
        args = args[1:].strip()
    if not args:
        send_message(
            "Usage: /remove &lt;number&gt; (see /list) or /remove all.",
            chat_id=chat_id,
        )
        return

    if args.lower() == "all":
        count = len(watchlist)
        watchlist.clear()
        if count:
            send_message(f"Removed all {count} tracked product(s).", chat_id=chat_id)
        else:
            send_message("The watchlist is already empty.", chat_id=chat_id)
        return

    entry = _find_entry_for_removal(watchlist, args)
    if entry is None:
        send_message(
            f"Could not find {html.escape(args)!r}. Send /list to see the current products.",
            chat_id=chat_id,
        )
        return

    watchlist.remove(entry)
    title = _short_title(entry) or entry["id"]
    send_message(
        f"Removed <b>{html.escape(title)}</b>.\nSend /list to see what's left.",
        chat_id=chat_id,
    )


def _find_entry_for_removal(watchlist: List[dict], arg: str) -> Optional[dict]:
    number = re.fullmatch(r"(\d+)\.?", arg)
    if number:
        index = int(number.group(1)) - 1
        if 0 <= index < len(watchlist):
            return watchlist[index]

    detection = detect_store(arg)
    if detection:
        return find_entry(watchlist, make_id(*detection))

    exact = find_entry(watchlist, arg)
    if exact:
        return exact

    lowered = arg.lower()
    for entry in watchlist:
        if entry.get("product_id", "").lower() == lowered:
            return entry
    return None


def _short_title(entry: dict, limit: int = 80) -> str:
    title = (entry.get("title") or entry.get("product_id") or "").strip()
    if len(title) > limit:
        return title[: limit - 3].rstrip() + "..."
    return title


def _format_watchlist(watchlist: List[dict]) -> str:
    if not watchlist:
        return (
            "No products are being tracked yet.\n\n"
            "Send me a Flipkart or Amazon product link, then its 6-digit pincode."
        )

    lines = [f"📋 <b>Tracked products ({len(watchlist)})</b>"]
    shown = watchlist[:25]
    for index, entry in enumerate(shown, start=1):
        title = html.escape(_short_title(entry))
        price = html.escape(entry.get("price") or "price unknown")
        status = html.escape(entry.get("status") or "UNKNOWN")
        store = html.escape((entry.get("store") or "").upper())
        lines.append(
            f"{index}. <b>{title}</b>\n"
            f"   {store} · {status} · {price}"
        )

    if len(watchlist) > len(shown):
        lines.append(f"\n...and {len(watchlist) - len(shown)} more.")

    lines.append("Send /remove &lt;number&gt; to stop tracking a product.")
    return "\n\n".join(lines)


def _bare_pincode(text: str) -> Optional[str]:
    stripped = text.strip()
    return stripped if re.fullmatch(r"\d{6}", stripped) else None


def _is_expired(pending: Dict[str, Any]) -> bool:
    try:
        received = datetime.fromisoformat(pending["received_at"])
    except Exception:
        return True
    age = (datetime.now(timezone.utc) - received).total_seconds()
    return age > PENDING_URL_TTL_SECONDS


def _register_or_update(
    watchlist: List[dict], store: str, url: str, product_id: str, pincode: str, chat_id: str
) -> str:
    entry_id = make_id(store, product_id)
    existing = find_entry(watchlist, entry_id)
    if existing:
        existing["pincode"] = pincode
        existing["url"] = url
        return f"Already tracking this {store} product — updated pincode to {pincode}."

    watchlist.append(new_entry(store, url, product_id, pincode, chat_id))
    return (
        f"Got it! Tracking this {store} product at pincode {pincode}. "
        "I'll notify you here when it's available."
    )
