from urllib.parse import urlparse

import requests
from django.conf import settings


class PanelError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def request(method, path, **kwargs):
    url = urlparse(settings.PASARGUARD_URL)
    if url.scheme not in ("http", "https") or not url.hostname or not settings.PASARGUARD_API_KEY:
        raise PanelError("تنظیمات اتصال پاسارگارد کامل نیست.", 400)
    try:
        response = requests.request(
            method, settings.PASARGUARD_URL + path,
            headers={"X-Api-Key": settings.PASARGUARD_API_KEY, "Accept": "application/json"},
            allow_redirects=False, timeout=(4, 12), **kwargs,
        )
    except requests.RequestException as exc:
        raise PanelError("ارتباط با پاسارگارد قطع شد.") from exc
    if not response.ok or response.status_code >= 300:
        raise PanelError(f"پاسارگارد پاسخ HTTP {response.status_code} داد.", response.status_code)
    try:
        result = response.json()
    except ValueError as exc:
        raise PanelError("پاسارگارد پاسخ JSON معتبر برنگرداند.") from exc
    if not isinstance(result, dict):
        raise PanelError("ساختار پاسخ پاسارگارد معتبر نیست.")
    return result


def groups():
    result = []
    offset = 0
    while True:
        page = request("GET", "/api/groups", params={"limit": 100, "offset": offset})
        items = page.get("groups")
        if not isinstance(items, list) or not isinstance(page.get("total"), int):
            raise PanelError("فهرست گروه‌های پاسارگارد معتبر نیست.")
        if any(not isinstance(item, dict) or not isinstance(item.get("id"), int)
               or not isinstance(item.get("name"), str) for item in items):
            raise PanelError("اطلاعات یکی از گروه‌های پاسارگارد معتبر نیست.")
        result.extend(items)
        offset += len(items)
        if offset >= page["total"]:
            return result
        if not items:
            raise PanelError("فهرست گروه‌ها ناقص است.")


def user(remote_id):
    data = request("GET", f"/api/user/by-id/{remote_id}")
    if data.get("id") != remote_id:
        raise PanelError("شناسه سرویس در پاسخ پاسارگارد مطابقت ندارد.")
    return data


def validate_created(data, username):
    if data.get("username") != username or type(data.get("id")) is not int or data["id"] <= 0:
        raise PanelError("مشخصات سرویس ساخته‌شده در پاسخ پاسارگارد معتبر نیست.")
    return data


def find_created(username):
    try:
        data = request("GET", f"/api/user/by-username/{username}")
    except PanelError as exc:
        if exc.status == 404:
            return None
        raise
    return validate_created(data, username)
