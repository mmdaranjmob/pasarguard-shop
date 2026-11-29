import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from urllib.parse import parse_qsl

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Account, TelegramLink, TelegramLogin


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def make_link(user):
    if not settings.TELEGRAM_BOT_USERNAME or not settings.TELEGRAM_BOT_TOKEN:
        return ""
    code = secrets.token_urlsafe(32)
    TelegramLink.objects.update_or_create(
        user=user, defaults={"digest": digest(code), "expires_at": timezone.now() + timedelta(minutes=10)},
    )
    return f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={code}"


@transaction.atomic
def bind(code, telegram_id):
    if len(code) != 43 or not telegram_id:
        return False
    link = TelegramLink.objects.select_for_update().filter(digest=digest(code), expires_at__gt=timezone.now()).first()
    if not link:
        return False
    account = Account.objects.select_for_update().filter(user=link.user, user__is_active=True).first()
    if not account or account.telegram_id is not None:
        return False
    try:
        with transaction.atomic():
            account.telegram_id = telegram_id
            account.save(update_fields=["telegram_id"])
    except IntegrityError:
        return False
    link.delete()
    return True


@transaction.atomic
def unlink(user):
    TelegramLink.objects.filter(user=user).delete()
    Account.objects.filter(user=user).update(telegram_id=None)


def verify_init_data(raw):
    if not settings.TELEGRAM_BOT_TOKEN or not raw or len(raw) > 8192:
        return None
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
        values = dict(pairs)
        if len(pairs) != len(values):
            return None
        signature = values.pop("hash")
        timestamp = int(values["auth_date"])
        user_id = json.loads(values["user"])["id"]
        if type(user_id) is not int or not 0 < user_id < 2 ** 63:
            return None
    except (ValueError, KeyError, TypeError):
        return None
    text = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    token = settings.TELEGRAM_BOT_TOKEN.encode()
    key = hmac.digest(b"WebAppData", token, "sha256")
    expected = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
    if not signature.isascii() or not hmac.compare_digest(signature, expected):
        return None
    now = timezone.now()
    if not -30 <= now.timestamp() - timestamp <= 600:
        return None
    account = Account.objects.select_related("user").filter(telegram_id=user_id, user__is_active=True).first()
    if not account:
        return None
    TelegramLogin.objects.filter(expires_at__lt=now).delete()
    try:
        with transaction.atomic():
            TelegramLogin.objects.create(digest=digest(signature), expires_at=now + timedelta(minutes=11))
    except IntegrityError:
        return None
    return account.user, user_id
