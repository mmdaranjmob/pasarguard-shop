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


def readonly_reseller_role(role):
    if not isinstance(role, dict) or role.get("is_owner") is not False:
        return False
    permissions = role.get("permissions")
    if not isinstance(permissions, dict):
        return False
    users = permissions.get("users")
    if not isinstance(users, dict) or users.get("read") != {"scope": 1}:
        return False
    for resource, actions in permissions.items():
        if actions is not None and not isinstance(actions, dict):
            return False
        for action, value in (actions or {}).items():
            if value in (None, False, {"scope": 0}):
                continue
            if resource == "users" and action in {"read", "read_simple"} and value == {"scope": 1}:
                continue
            if resource == "groups" and action in {"read", "read_simple"} and value is True:
                continue
            return False
    return True


def reseller_roles():
    roles = []
    offset = 0
    while True:
        result = request("GET", "/api/admin-roles", params={"limit": 100, "offset": offset})
        page = result.get("roles")
        if not isinstance(page, list) or not isinstance(result.get("total"), int):
            raise PanelError("پاسارگارد فهرست نقش‌های معتبر را برنگرداند.")
        roles.extend((role["id"], role["name"]) for role in page if readonly_reseller_role(role)
                     and type(role.get("id")) is int and isinstance(role.get("name"), str))
        offset += len(page)
        if offset >= result["total"]:
            return roles
        if not page:
            raise PanelError("فهرست نقش‌های پاسارگارد ناقص است.")


def admins(**params):
    result = request("GET", "/api/admins", params={"limit": 100, **params})
    items = result.get("admins")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise PanelError("پاسارگارد فهرست نماینده‌ها را برنگرداند.")
    return items


def matching_admin(account):
    items = admins(ids=[account.panel_admin_id])
    if len(items) != 1:
        raise PanelError("حساب متصل نماینده در پاسارگارد پیدا نشد.", 404)
    return validate_admin(items[0], account.user.username, account.panel_admin_id)


def validate_admin(data, username, admin_id=None):
    if (data.get("username") != username or type(data.get("id")) is not int or data["id"] <= 0
            or (admin_id is not None and data["id"] != admin_id)):
        raise PanelError("مشخصات حساب نماینده در پاسخ پاسارگارد مطابقت ندارد.")
    return data
