from django import template
from django.utils.dateparse import parse_datetime

from store.domain import GIB

register = template.Library()
DIGITS = str.maketrans("0123456789,.", "۰۱۲۳۴۵۶۷۸۹٬٫")


@register.filter
def number(value):
    try:
        return f"{int(value):,}".translate(DIGITS)
    except (ValueError, TypeError):
        return "—"


@register.filter
def traffic(value):
    if type(value) is not int:
        return "—"
    return f"{value / GIB:,.2f}".rstrip("0").rstrip(".").translate(DIGITS) + " گیگابایت"


@register.filter
def status_label(value):
    return {
        "active": "فعال", "disabled": "غیرفعال", "expired": "منقضی",
        "limited": "پایان حجم", "on_hold": "در انتظار شروع",
    }.get(value, "نامشخص")


@register.filter
def api_date(value):
    try:
        return parse_datetime(value)
    except (ValueError, TypeError):
        return None
