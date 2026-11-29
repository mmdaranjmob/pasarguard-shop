import hashlib
import json
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import pasarguard as panel
from .models import Account, Ledger, Operation, Plan, Service, TopUp

GIB = 1024 ** 3
MAX_GIB = 1_000_000
MAX_MONEY = 10 ** 14
PENDING = (Operation.Status.QUEUED, Operation.Status.RUNNING, Operation.Status.REVIEW)


class DomainError(Exception):
    pass


def wallet_change(account, change, actor, reference, *, refund=False):
    balance = account.balance + change
    if balance < 0:
        raise DomainError("موجودی کیف پول کافی نیست.")
    if change > 0 and not refund:
        reserved = Operation.objects.filter(service__account=account, status__in=PENDING).aggregate(
            amount=Sum("cost", default=0),
        )["amount"]
        if balance + reserved > MAX_MONEY:
            raise DomainError("مبلغ از ظرفیت کیف پول با احتساب عملیات در جریان بیشتر است.")
    account.balance = balance
    account.save(update_fields=["balance"])
    Ledger.objects.create(account=account, change=change, balance_after=balance, actor=actor, reference=reference)


@transaction.atomic
def review_topup(actor, key, approve, note):
    topup = TopUp.objects.select_for_update().get(pk=key)
    if topup.status != TopUp.Status.PENDING:
        raise DomainError("این درخواست قبلاً بررسی شده است.")
    if approve:
        account = Account.objects.select_for_update().get(pk=topup.account_id)
        wallet_change(account, topup.amount, actor, f"شارژ شماره {topup.pk}")
    topup.status = TopUp.Status.APPROVED if approve else TopUp.Status.REJECTED
    topup.note = note
    topup.reviewed_at = timezone.now()
    topup.reviewed_by = actor
    topup.save(update_fields=["status", "note", "reviewed_at", "reviewed_by"])


@transaction.atomic
def adjust_wallet(actor, key, amount, note):
    account = Account.objects.select_for_update().get(pk=key, user__is_superuser=False)
    wallet_change(account, amount, actor, f"اصلاح مالک · {note}")


def visible_services(user):
    services = Service.objects.select_related("account__user", "plan")
    return services if user.is_superuser else services.filter(account__user=user)


def plan_terms(plan):
    terms = [plan.pk, plan.price, plan.gib, plan.days, plan.group_ids]
    return hashlib.sha256(json.dumps(terms).encode()).hexdigest()


def plan_rates(plan):
    return f"{plan.extra_gib_price}:{plan.reset_price}"


@transaction.atomic
def queue_create(actor, plan_id, name, request_id, account_id=None, terms=None):
    accounts = Account.objects.select_for_update()
    if actor.is_superuser and account_id is not None:
        account = accounts.filter(pk=account_id, user__is_superuser=False, user__is_active=True).first()
        if not account:
            raise DomainError("نماینده فعال پیدا نشد.")
    else:
        account = accounts.get(user=actor)
    previous = Operation.objects.filter(request_id=request_id).first()
    if previous:
        if previous.requested_by_id != actor.pk or previous.kind != Operation.Kind.CREATE:
            raise DomainError("شناسه درخواست معتبر نیست.")
        return previous.service
    if account.user_id != actor.pk or not actor.is_superuser:
        if not account.panel_admin_id:
            raise DomainError("نماینده هنوز به حسابش در پاسارگارد متصل نشده است.")
    plan = Plan.objects.select_for_update().filter(pk=plan_id, active=True).first()
    if plan is None:
        raise DomainError("این پلن دیگر قابل خرید نیست.")
    if terms is not None and terms != plan_terms(plan):
        raise DomainError("پلن تغییر کرده است. برای دیدن قیمت و مشخصات جدید، صفحه را دوباره باز کن.")
    cost = 0 if account.user_id == actor.pk and actor.is_superuser else plan.price
    if cost > account.balance:
        raise DomainError("موجودی کیف پول کافی نیست.")
    service = Service.objects.create(account=account, plan=plan, name=name, remote_username=f"ps_{uuid4().hex[:28]}")
    operation = Operation.objects.create(
        service=service, requested_by=actor, request_id=request_id, kind=Operation.Kind.CREATE, cost=cost,
        payload={
            "username": service.remote_username,
            "data_limit": plan.gib * GIB,
            "group_ids": plan.group_ids,
            "expire": int((timezone.now() + timedelta(days=plan.days)).timestamp()),
            "status": "active",
        },
    )
    if operation.cost:
        wallet_change(account, -operation.cost, actor, f"خرید سرویس شماره {service.pk}")
    return service


@transaction.atomic
def queue_action(actor, service, kind, amount, request_id, rates=None):
    account = Account.objects.select_for_update().get(pk=service.account_id)
    service = Service.objects.select_for_update().select_related("plan").get(pk=service.pk)
    previous = Operation.objects.filter(request_id=request_id).first()
    if previous:
        if previous.requested_by_id == actor.pk and previous.service_id == service.pk and previous.kind == kind:
            return
        raise DomainError("شناسه درخواست معتبر نیست.")
    if not service.remote_id or service.operation_set.filter(status__in=PENDING).exists():
        raise DomainError("ابتدا نتیجه عملیات قبلی را بررسی کن.")
    billed = kind in (Operation.Kind.INCREASE, Operation.Kind.RESET) and not actor.is_superuser
    if billed and rates is not None and rates != plan_rates(service.plan):
        raise DomainError("هزینه تغییر کرده است. برای دیدن قیمت جدید، صفحه را دوباره باز کن.")
    cost = 0
    if kind == Operation.Kind.INCREASE:
        cost = service.plan.extra_gib_price * amount
    if kind == Operation.Kind.RESET:
        cost = service.plan.reset_price
    if actor.is_superuser:
        cost = 0
    if cost > account.balance:
        raise DomainError("موجودی کیف پول کافی نیست.")
    op = Operation.objects.create(
        service=service, requested_by=actor, request_id=request_id, kind=kind, cost=cost,
        payload={"gib": amount} if amount else {},
    )
    if op.cost:
        wallet_change(account, -op.cost, actor, f"{op.get_kind_display()} سرویس شماره {service.pk}")


def live_service(service):
    data = panel.user(service.remote_id)
    if data.get("username") != service.remote_username:
        raise panel.PanelError("شناسه و نام سرویس در پاسارگارد مطابقت ندارند.", 409)
    if service.panel_owner_synced and (data.get("admin") or {}).get("id") != service.account.panel_admin_id:
        raise panel.PanelError("مالک این سرویس در پاسارگارد تغییر کرده است.", 409)
    return data


@transaction.atomic
def claim_operation():
    cutoff = timezone.now() - timedelta(minutes=3)
    op = (
        Operation.objects.select_for_update(skip_locked=True)
        .filter(Q(status=Operation.Status.QUEUED) | Q(status=Operation.Status.RUNNING, updated_at__lt=cutoff))
        .order_by("pk").first()
    )
    if op:
        op.status = Operation.Status.RUNNING
        op.attempts += 1
        op.save(update_fields=["status", "attempts", "updated_at"])
    return op


def verify_result(data, service):
    if data.get("id") != service.remote_id or data.get("username") != service.remote_username:
        raise panel.PanelError("پاسخ عملیات با سرویس موردنظر مطابقت ندارد.")
    return data


def assign_service_owner(data, account):
    if not account.panel_admin_id or (data.get("admin") or {}).get("id") == account.panel_admin_id:
        return
    try:
        panel.matching_admin(account)
        updated = panel.request("PUT", f"/api/user/by-id/{data['id']}/set_owner",
                                params={"admin_username": account.user.username})
        panel.validate_created(updated, data["username"])
        if updated["id"] != data["id"] or (updated.get("admin") or {}).get("id") != account.panel_admin_id:
            raise panel.PanelError("پاسارگارد انتساب سرویس به نماینده را تأیید نکرد.")
    except panel.PanelError as exc:
        # The service exists by this point. Keep the purchase in review until ownership can be reconciled.
        raise panel.PanelError(f"انتساب سرویس به نماینده: {exc}") from exc


@transaction.atomic
def queue_owner_sync(actor, account_id):
    account = Account.objects.select_for_update().get(pk=account_id, user__is_superuser=False)
    if not account.panel_admin_id:
        raise DomainError("ابتدا نماینده را به پاسارگارد متصل کن.")
    services = Service.objects.filter(account=account, remote_id__isnull=False, panel_owner_synced=False)
    service_ids = services.exclude(operation__status__in=PENDING).values_list("id", flat=True)
    operations = [Operation(service_id=key, requested_by=actor, request_id=uuid4(),
                            kind=Operation.Kind.SYNC_OWNER) for key in service_ids]
    Operation.objects.bulk_create(operations)
    return len(operations)


def apply_operation(op, service):
    kind = op.kind
    if kind == Operation.Kind.CREATE:
        existing = panel.find_created(service.remote_username)
        account = service.account
        if existing is None:
            if account.panel_admin_id and (not account.user.is_active or panel.matching_admin(account).get("status") != "active"):
                raise DomainError("حساب نماینده در پاسارگارد فعال نیست.")
            existing = panel.validate_created(panel.request("POST", "/api/user", json=op.payload), service.remote_username)
        assign_service_owner(existing, account)
        return existing["id"]

    if kind == Operation.Kind.SYNC_OWNER:
        assign_service_owner(live_service(service), service.account)
        return None

    if kind == Operation.Kind.RESET and op.attempts > 1:
        raise panel.PanelError("برای جلوگیری از ریست دوباره، نتیجه ریست قبلی باید بررسی شود.")
    current = live_service(service)
    path = f"/api/user/by-id/{service.remote_id}"
    if kind == Operation.Kind.RESET:
        verify_result(panel.request("POST", f"{path}/reset"), service)
    elif kind in (Operation.Kind.INCREASE, Operation.Kind.DECREASE):
        target = op.payload.get("target")
        if target is None:
            base = current.get("data_limit")
            if type(base) is not int or base <= 0:
                raise DomainError("این سرویس سقف حجم قابل ویرایش ندارد.")
            delta = op.payload["gib"] * GIB
            target = base + (delta if kind == Operation.Kind.INCREASE else -delta)
            if not GIB <= target <= MAX_GIB * GIB:
                raise DomainError("سقف حجم باید در بازه ۱ تا ۱٬۰۰۰٬۰۰۰ گیگابایت بماند.")
            op.payload["target"] = target
            op.save(update_fields=["payload", "updated_at"])
        if current.get("data_limit") != target:
            verify_result(panel.request("PUT", path, json={"data_limit": target}), service)
    else:
        verify_result(panel.request(
            "PUT", f"{path}/disabled", json={"disabled": kind == Operation.Kind.DISABLE},
        ), service)
    return None


@transaction.atomic
def finish_operation(key, expected, result, detail="", remote_id=None, actor=None):
    initial = Operation.objects.select_related("service").get(pk=key)
    account = Account.objects.select_for_update().get(pk=initial.service.account_id)
    service = Service.objects.select_for_update().get(pk=initial.service_id)
    op = Operation.objects.select_for_update().get(pk=key)
    if op.status != expected:
        return False
    if result == Operation.Status.FAILED and op.cost:
        wallet_change(account, op.cost, actor or op.requested_by, f"بازگشت هزینه عملیات شماره {op.pk}", refund=True)
    fields = []
    if remote_id:
        service.remote_id = remote_id
        fields.append("remote_id")
    if result == Operation.Status.DONE and op.kind in (Operation.Kind.CREATE, Operation.Kind.SYNC_OWNER) and account.panel_admin_id:
        service.panel_owner_synced = True
        fields.append("panel_owner_synced")
    if fields:
        service.save(update_fields=fields)
    op.status = result
    op.detail = detail
    op.save(update_fields=["status", "detail", "updated_at"])
    return True


def process_operation(op):
    service = op.service
    result = Operation.Status.DONE
    remote_id = None
    detail = ""
    try:
        remote_id = apply_operation(op, service)
    except DomainError as exc:
        result, detail = Operation.Status.FAILED, str(exc)
    except panel.PanelError as exc:
        rejected = op.attempts == 1 and exc.status in {400, 401, 403, 404, 422}
        result = Operation.Status.FAILED if rejected else Operation.Status.REVIEW
        detail = str(exc)
    finish_operation(op.pk, Operation.Status.RUNNING, result, detail, remote_id)


def resolve_operation(actor, op, resolution):
    if op.status != Operation.Status.REVIEW:
        raise DomainError("عملیات در وضعیت بررسی نیست.")
    remote_id = None
    if op.kind == Operation.Kind.CREATE:
        existing = panel.find_created(op.service.remote_username)
        if bool(existing) != (resolution == Operation.Status.DONE):
            raise DomainError("نتیجه انتخاب‌شده با وضعیت سرویس در پاسارگارد مطابقت ندارد.")
        if existing:
            assign_service_owner(existing, op.service.account)
            remote_id = existing["id"]
    if op.kind == Operation.Kind.SYNC_OWNER and resolution == Operation.Status.DONE:
        assign_service_owner(live_service(op.service), op.service.account)
    result = "تأیید نتیجه توسط مالک" if resolution == Operation.Status.DONE else "رد نتیجه توسط مالک"
    if not finish_operation(op.pk, Operation.Status.REVIEW, resolution, f"{result} ({actor.username})", remote_id, actor):
        raise DomainError("عملیات قبلاً بررسی شده است.")
