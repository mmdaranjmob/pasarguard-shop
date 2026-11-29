from django.conf import settings
from django.db import models
from django.db.models import Q


class Account(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    balance = models.BigIntegerField(default=0)
    telegram_id = models.BigIntegerField(null=True, unique=True)
    panel_admin_id = models.PositiveBigIntegerField(null=True, unique=True)
    panel_link_nonce = models.UUIDField(null=True, editable=False)
    panel_status_checked_at = models.DateTimeField(null=True)

    def __str__(self):
        return self.user.username

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(balance__gte=0), name="nonnegative_balance")]


class PaymentSettings(models.Model):
    card = models.CharField(max_length=16)
    holder = models.CharField(max_length=100)


class Plan(models.Model):
    name = models.CharField(max_length=100)
    price = models.PositiveBigIntegerField()
    gib = models.PositiveIntegerField()
    days = models.PositiveIntegerField()
    group_ids = models.JSONField()
    extra_gib_price = models.PositiveBigIntegerField(default=0)
    reset_price = models.PositiveBigIntegerField(default=0)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class TopUp(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "در انتظار بررسی"
        APPROVED = "approved", "تأیید شده"
        REJECTED = "rejected", "رد شده"

    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    amount = models.PositiveBigIntegerField()
    reference = models.CharField(max_length=40, unique=True)
    receipt = models.ImageField(upload_to="receipts/%Y/%m/", blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    note = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)


class Service(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    remote_id = models.PositiveBigIntegerField(null=True, unique=True)
    remote_username = models.CharField(max_length=32, unique=True)
    panel_owner_synced = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


class Operation(models.Model):
    class Kind(models.TextChoices):
        CREATE = "create", "ساخت سرویس"
        INCREASE = "increase", "افزایش حجم"
        DECREASE = "decrease", "کاهش حجم"
        RESET = "reset", "ریست مصرف"
        DISABLE = "disable", "غیرفعال‌سازی"
        ENABLE = "enable", "فعال‌سازی"
        SYNC_OWNER = "sync_owner", "انتساب به نماینده در پاسارگارد"

    class Status(models.TextChoices):
        QUEUED = "queued", "در صف"
        RUNNING = "running", "در حال انجام"
        REVIEW = "review", "نیازمند بررسی مالک"
        DONE = "done", "انجام شده"
        FAILED = "failed", "ناموفق"

    service = models.ForeignKey(Service, on_delete=models.PROTECT)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField(unique=True)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    payload = models.JSONField(default=dict)
    cost = models.PositiveBigIntegerField(default=0)
    attempts = models.PositiveSmallIntegerField(default=0)
    detail = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["service"], condition=Q(status__in=["queued", "running", "review"]),
                                    name="one_in_progress_operation_per_service"),
        ]


class Ledger(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    change = models.BigIntegerField()
    balance_after = models.BigIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reference = models.CharField(max_length=240)
    created_at = models.DateTimeField(auto_now_add=True)


class TelegramLink(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()


class TelegramLogin(models.Model):
    digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
