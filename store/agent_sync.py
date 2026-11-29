from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from . import pasarguard as panel
from .models import Account


VALID_STATUSES = {"active", "disabled", "limited"}


def admin_status(data):
    status = data.get("status")
    if status not in VALID_STATUSES:
        raise panel.PanelError("وضعیت حساب نماینده در پاسخ پاسارگارد معتبر نیست.")
    return status


@transaction.atomic
def reserve_link(account_id):
    account = Account.objects.select_for_update().get(pk=account_id)
    if not account.panel_admin_id and not account.panel_link_nonce:
        account.panel_link_nonce = uuid4()
        account.save(update_fields=["panel_link_nonce"])


def provision(account_id, role_id, password):
    # Keep the identifier if the panel creates the admin but the HTTP response is lost.
    reserve_link(account_id)
    with transaction.atomic():
        account = Account.objects.select_for_update().select_related("user").get(pk=account_id)
        if account.panel_admin_id:
            return
        username = account.user.username
        marker = f"pasarguard-shop:{account.panel_link_nonce}"
        candidates = panel.admins(usernames=[username])
        if candidates:
            remote = panel.validate_admin(candidates[0], username)
            if len(candidates) != 1 or remote.get("note") != marker:
                raise panel.PanelError("این نام در پاسارگارد موجود است. برای همان نماینده، اتصال حساب موجود را انتخاب کن.", 409)
            ensure_role(remote, role_id)
            remote = panel.validate_admin(panel.request(
                "PUT", f"/api/admin/by-id/{remote['id']}", json={"password": password},
            ), username, remote["id"])
        else:
            remote = panel.validate_admin(panel.request("POST", "/api/admin", json={
                "username": username, "password": password, "role_id": role_id, "note": marker,
                "status": "active" if account.user.is_active else "disabled",
            }), username)
        ensure_role(remote, role_id)
        save_link(account, remote)
        account.user.set_password(password)
        account.user.save(update_fields=["password"])


@transaction.atomic
def link_existing(account_id):
    account = Account.objects.select_for_update().select_related("user").get(pk=account_id)
    if account.panel_admin_id:
        return
    username = account.user.username
    items = panel.admins(usernames=[username])
    if len(items) != 1:
        raise panel.PanelError("یک حساب هم‌نام در پاسارگارد پیدا نشد.")
    remote = panel.validate_admin(items[0], username)
    ensure_role(remote)
    save_link(account, remote)


def ensure_role(remote, role_id=None):
    role = remote.get("role")
    if not panel.readonly_reseller_role(role) or (role_id is not None and role.get("id") != role_id):
        raise panel.PanelError("نقش حساب پاسارگارد باید فقط اجازه مشاهده سرویس‌های خودش را بدهد.")


def save_link(account, remote):
    account.panel_admin_id = remote["id"]
    account.panel_status_checked_at = timezone.now()
    account.save(update_fields=["panel_admin_id", "panel_status_checked_at"])
    set_local_status(account, admin_status(remote))


def set_local_status(account, status):
    active = status == "active"
    if account.user.is_active != active:
        account.user.is_active = active
        account.user.save(update_fields=["is_active"])


@transaction.atomic
def change_status(account_id, active):
    account = Account.objects.select_for_update().select_related("user").get(pk=account_id, user__is_superuser=False)
    status = "active" if active else "disabled"
    if account.panel_admin_id:
        panel.matching_admin(account)
        remote = panel.validate_admin(panel.request(
            "PUT", f"/api/admin/by-id/{account.panel_admin_id}", json={"status": status},
        ), account.user.username, account.panel_admin_id)
        status = admin_status(remote)
        account.panel_status_checked_at = timezone.now()
        account.save(update_fields=["panel_status_checked_at"])
    set_local_status(account, status)


@transaction.atomic
def change_password(account_id, password):
    account = Account.objects.select_for_update().select_related("user").get(pk=account_id)
    if account.panel_admin_id:
        panel.matching_admin(account)
        panel.validate_admin(panel.request(
            "PUT", f"/api/admin/by-id/{account.panel_admin_id}", json={"password": password},
        ), account.user.username, account.panel_admin_id)
    account.user.set_password(password)
    account.user.save(update_fields=["password"])
    return account.user


def refresh_statuses():
    linked = Account.objects.filter(panel_admin_id__isnull=False).exclude(user__is_superuser=True)
    last = 0
    while True:
        batch = list(linked.filter(pk__gt=last).select_related("user").order_by("pk")[:100])
        if not batch:
            return
        remote_by_id = {row.get("id"): row for row in panel.admins(ids=[a.panel_admin_id for a in batch])}
        for account in batch:
            remote = remote_by_id.get(account.panel_admin_id)
            if remote is None or remote.get("username") != account.user.username:
                continue
            status = admin_status(remote)
            if (status == "active") != account.user.is_active:
                refresh_status(account, status)
        last = batch[-1].pk


@transaction.atomic
def refresh_status(snapshot, status):
    account = Account.objects.select_for_update().select_related("user").get(pk=snapshot.pk)
    if account.panel_status_checked_at == snapshot.panel_status_checked_at:
        set_local_status(account, status)
        account.panel_status_checked_at = timezone.now()
        account.save(update_fields=["panel_status_checked_at"])
