from time import sleep
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from store.models import Account
from store.telegram import bind


class TelegramError(Exception):
    pass


def call(method, payload):
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}",
            json=payload, timeout=(5, 40), allow_redirects=False,
        )
        if response.status_code != 200:
            raise TelegramError(f"Telegram {method} returned HTTP {response.status_code}.")
        data = response.json()
        if not data.get("ok"):
            raise TelegramError(f"Telegram {method} did not succeed.")
        return data["result"]
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise TelegramError(f"Telegram {method} is unavailable.") from exc


def handle_update(update):
    message = update.get("message", {})
    chat = message.get("chat", {})
    if chat.get("type") != "private":
        return
    text = message.get("text", "").split(maxsplit=1)
    sender = message.get("from", {}).get("id")
    if not sender or not text or text[0].split("@", 1)[0] not in {"/start", "/shop", "/help"}:
        return
    command = text[0].split("@", 1)[0]
    if command == "/start" and len(text) == 2:
        bind(text[1].strip(), sender)
    linked = Account.objects.filter(telegram_id=sender, user__is_active=True).exists()
    payload = {"chat_id": chat["id"]}
    if linked:
        payload.update(
            text="برای ورود به فروشگاه و مدیریت حساب، پنل را باز کن.",
            reply_markup={"inline_keyboard": [[
                {"text": "باز کردن فروشگاه", "web_app": {"url": settings.PUBLIC_URL + "/miniapp/"}},
            ]]},
        )
    else:
        payload["text"] = "برای شروع، وارد سایت فروشگاه شو و از بخش «حساب و تلگرام» لینک اتصال بساز."
    call("sendMessage", payload)


class Command(BaseCommand):
    help = "Run the Telegram shop bot using long polling."

    def handle(self, **options):
        if not settings.TELEGRAM_BOT_TOKEN:
            self.stdout.write("Telegram bot is not configured.")
            return
        if urlparse(settings.PUBLIC_URL).scheme != "https":
            raise CommandError("Telegram Mini App requires an HTTPS PUBLIC_URL.")
        offset = 0
        while True:
            try:
                updates = call("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message"]})
                for update in updates:
                    close_old_connections()
                    handle_update(update)
                    offset = update["update_id"] + 1
            except TelegramError as exc:
                self.stderr.write(str(exc))
                sleep(5)
