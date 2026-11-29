from functools import wraps
from urllib.parse import urljoin, urlparse
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.models import User
from django.contrib.auth.views import PasswordChangeView
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Case, Value, When
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from . import agent_sync, domain, pasarguard, telegram
from .forms import (
    SERVICE_ACTIONS, ActionForm, AdjustWalletForm, AgentCreateForm, AgentSyncForm, BuyForm, PaymentForm, PlanForm,
    ReviewTopUpForm, TopUpForm, validate_password_field,
)
from .models import Account, Ledger, Operation, PaymentSettings, Plan, TopUp


def owner_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_superuser:
            return HttpResponseForbidden("این بخش برای مالک است.")
        return view(request, *args, **kwargs)
    return wrapped


@login_required
def dashboard(request):
    account = request.user.account
    services = domain.visible_services(request.user)
    if request.user.is_superuser:
        stats = [
            ("نماینده فعال", Account.objects.filter(user__is_superuser=False, user__is_active=True).count()),
            ("سرویس ثبت شده", services.filter(remote_id__isnull=False).count()),
            ("شارژ در انتظار", TopUp.objects.filter(status=TopUp.Status.PENDING).count()),
        ]
    else:
        stats = [
            ("موجودی کیف پول (تومان)", account.balance),
            ("سرویس ثبت شده", services.filter(remote_id__isnull=False).count()),
            ("شارژ در انتظار", TopUp.objects.filter(account=account, status=TopUp.Status.PENDING).count()),
        ]
    return render(request, "dashboard.html", {"stats": stats, "services": services.order_by("-id")[:5]})


@login_required
def plans(request):
    available = Plan.objects.order_by("price", "id")
    if not request.user.is_superuser:
        available = available.filter(active=True)
    return render(request, "plans.html", {"plans": available})


@owner_required
def plan_edit(request, key=None):
    plan = get_object_or_404(Plan, pk=key) if key else None
    try:
        groups = pasarguard.groups()
    except pasarguard.PanelError as exc:
        return render(request, "form.html", {"title": "تنظیم پلن", "error": str(exc)}, status=503)
    form = PlanForm(request.POST or None, instance=plan, groups=groups)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "پلن ذخیره شد.")
        return redirect("plans")
    return render(request, "form.html", {"title": "ویرایش پلن" if plan else "پلن جدید", "form": form})


@login_required
def buy(request, key):
    plan = get_object_or_404(Plan, pk=key, active=True)
    form = BuyForm(request.POST or None, initial={
        "request_id": uuid4(), "terms": domain.plan_terms(plan),
    }, owner=request.user.is_superuser)
    if request.method == "POST" and form.is_valid():
        try:
            account = form.cleaned_data.get("account")
            service = domain.queue_create(
                request.user, plan.pk, form.cleaned_data["name"], form.cleaned_data["request_id"],
                account_id=account.pk if account else None, terms=form.cleaned_data["terms"],
            )
        except domain.DomainError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "درخواست ساخت سرویس ثبت شد.")
            return redirect("service", key=service.pk)
    summary = f"{plan.name} · {plan.gib:,} گیگابایت · {plan.days:,} روز · {plan.price:,} تومان"
    return render(request, "form.html", {"title": "خرید پلن", "summary": summary, "form": form, "button": "ثبت خرید"})


@login_required
def services(request):
    items = domain.visible_services(request.user).order_by("-id")
    query = request.GET.get("q", "").strip()[:100]
    if query:
        items = items.filter(name__icontains=query)
    page = Paginator(items, 30).get_page(request.GET.get("page"))
    return render(request, "services.html", {"services": page, "page": page, "q": query})


@login_required
def service(request, key):
    service = get_object_or_404(domain.visible_services(request.user), pk=key)
    form = ActionForm(request.POST or None, initial={
        "request_id": uuid4(), "rates": domain.plan_rates(service.plan),
    })
    if request.method == "POST" and form.is_valid():
        try:
            domain.queue_action(
                request.user, service, form.cleaned_data["kind"], form.cleaned_data["gib"],
                form.cleaned_data["request_id"], rates=form.cleaned_data["rates"],
            )
        except domain.DomainError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "درخواست تغییر ثبت شد.")
            return redirect("service", key=key)
    ops = list(service.operation_set.order_by("-id")[:20])
    pending = any(op.status in domain.PENDING for op in ops)
    live, error, url = {}, "", ""
    if service.remote_id:
        try:
            live = domain.live_service(service)
        except pasarguard.PanelError as exc:
            error = str(exc)
        if live.get("subscription_url"):
            candidate = urljoin(settings.PASARGUARD_URL + "/", live["subscription_url"])
            if urlparse(candidate).scheme in {"https", "http"} and urlparse(candidate).hostname:
                url = candidate
    return render(request, "service.html", {
        "service": service, "ops": ops, "pending": pending, "live": live, "form": form,
        "remote_error": error, "subscription": url, "operation_kinds": SERVICE_ACTIONS,
    })


@owner_required
@require_POST
def resolve(request, key):
    op = get_object_or_404(Operation.objects.select_related("service"), pk=key)
    resolution = request.POST.get("resolution")
    if resolution not in (Operation.Status.DONE, Operation.Status.FAILED):
        return HttpResponseForbidden("نتیجه معتبر نیست.")
    try:
        domain.resolve_operation(request.user, op, resolution)
    except (domain.DomainError, pasarguard.PanelError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "نتیجه عملیات ثبت شد.")
    return redirect("service", key=op.service_id)


@login_required
def wallet(request):
    if request.user.is_superuser:
        return redirect("topups")
    payment = PaymentSettings.objects.filter(pk=1).first()
    account = request.user.account
    form = TopUpForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and payment and form.is_valid():
        topup = form.save(commit=False)
        topup.account = account
        try:
            topup.save()
        except IntegrityError:
            if topup.receipt and topup.receipt.name and topup.receipt._committed:
                topup.receipt.delete(save=False)
            form.add_error("reference", "این شماره پیگیری قبلاً ثبت شده است.")
        else:
            messages.success(request, "درخواست شارژ برای بررسی مالک ثبت شد.")
            return redirect("wallet")
    return render(request, "wallet.html", {
        "payment": payment, "form": form, "account": account,
        "ledger": account.ledger_set.order_by("-id")[:50], "topups": account.topup_set.order_by("-id")[:50],
    })


@owner_required
def topups(request):
    items = TopUp.objects.select_related("account__user").order_by(
        Case(When(status=TopUp.Status.PENDING, then=Value(0)), default=Value(1)), "-id",
    )
    page = Paginator(items, 30).get_page(request.GET.get("page"))
    return render(request, "topups.html", {"page": page, "topups": page})


@owner_required
@require_POST
def topup_review(request, key):
    get_object_or_404(TopUp, pk=key)
    form = ReviewTopUpForm(request.POST)
    if form.is_valid():
        try:
            domain.review_topup(request.user, key, form.cleaned_data["decision"] == "approve",
                                form.cleaned_data["note"])
        except domain.DomainError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "نتیجه بررسی شارژ ثبت شد.")
    else:
        messages.error(request, "اطلاعات بررسی معتبر نیست.")
    return redirect("topups")


@login_required
def receipt(request, key):
    items = TopUp.objects.all()
    if not request.user.is_superuser:
        items = items.filter(account__user=request.user)
    item = get_object_or_404(items, pk=key)
    if not item.receipt:
        raise Http404
    try:
        return FileResponse(item.receipt.open(), as_attachment=True)
    except FileNotFoundError:
        raise Http404 from None


@owner_required
def payment(request):
    config = PaymentSettings.objects.filter(pk=1).first() or PaymentSettings(pk=1)
    form = PaymentForm(request.POST or None, instance=config)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "اطلاعات کارت ذخیره شد.")
        return redirect("topups")
    return render(request, "form.html", {"title": "کارت مقصد", "form": form})


@owner_required
def agents(request):
    accounts = Account.objects.filter(user__is_superuser=False).select_related("user").order_by("user__username")
    return render(request, "agents.html", {"accounts": accounts})


@owner_required
def agent_create(request):
    form = AgentCreateForm(request.POST or None)
    error = load_agent_roles(form)
    if request.method == "POST" and not error and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                account = Account.objects.create(user=user)
        except IntegrityError:
            form.add_error("username", "این نام کاربری قبلاً ثبت شده است.")
        else:
            try:
                agent_sync.provision(account.pk, form.cleaned_data["role_id"], form.cleaned_data["password1"])
            except pasarguard.PanelError as exc:
                messages.error(request, f"نماینده در فروشگاه ذخیره شد. اتصال پاسارگارد کامل نشد. {exc}")
            else:
                messages.success(request, "حساب نماینده در فروشگاه و پاسارگارد ساخته شد.")
            return redirect("agent", key=account.pk)
    return render(request, "form.html", {"title": "نماینده جدید", "form": form, "error": error})


def load_agent_roles(form):
    try:
        roles = pasarguard.reseller_roles()
    except pasarguard.PanelError as exc:
        return f"دریافت نقش‌های پاسارگارد انجام نشد. {exc} مجوز admin_roles.read را بررسی کن."
    form.fields["role_id"].choices = roles
    if not roles:
        return "در پاسارگارد یک نقش بساز که فقط اجازه مشاهده کاربران خودش (Own) را داشته باشد."
    return ""


@owner_required
def agent(request, key):
    account = get_object_or_404(Account.objects.select_related("user"), pk=key, user__is_superuser=False)
    form = AdjustWalletForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            domain.adjust_wallet(request.user, key, form.cleaned_data["amount"], form.cleaned_data["note"])
        except domain.DomainError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "موجودی اصلاح شد.")
            return redirect("agent", key=key)
    return render(request, "agent.html", {
        "account": account, "form": form, "ledger": Ledger.objects.filter(account=account).order_by("-id")[:50],
        "topups": account.topup_set.order_by("-id")[:50],
    })


@owner_required
@require_POST
def agent_status(request, key):
    get_object_or_404(Account, pk=key, user__is_superuser=False)
    try:
        agent_sync.change_status(key, request.POST.get("active") == "1")
    except pasarguard.PanelError as exc:
        messages.error(request, str(exc))
    return redirect("agent", key=key)


@owner_required
def agent_password(request, key):
    agent = get_object_or_404(User, account__pk=key, is_superuser=False)
    form = SetPasswordForm(agent, request.POST or None)
    if request.method == "POST" and form.is_valid():
        if save_agent_password(form, agent.account):
            messages.success(request, "رمز نماینده تغییر کرد.")
            return redirect("agent", key=key)
    return render(request, "form.html", {"title": "تنظیم رمز نماینده", "form": form})


def save_agent_password(form, account):
    if account.panel_admin_id:
        validate_password_field(form, form.cleaned_data, "new_password2")
        if form.errors:
            return None
    try:
        return agent_sync.change_password(account.pk, form.cleaned_data["new_password2"])
    except pasarguard.PanelError as exc:
        form.add_error(None, str(exc))
        return None


class StorePasswordChangeView(PasswordChangeView):
    def form_valid(self, form):
        updated_user = save_agent_password(form, self.request.user.account)
        if updated_user is None:
            return self.form_invalid(form)
        update_session_auth_hash(self.request, updated_user)
        return redirect(self.get_success_url())


@owner_required
def agent_link(request, key):
    account = get_object_or_404(Account.objects.select_related("user"), pk=key, user__is_superuser=False)
    if account.panel_admin_id:
        return redirect("agent", key=key)
    form = AgentSyncForm(account.user, request.POST or None)
    if request.method == "POST" and request.POST.get("action") == "link":
        try:
            agent_sync.link_existing(key)
        except (pasarguard.PanelError, IntegrityError) as exc:
            detail = str(exc) if isinstance(exc, pasarguard.PanelError) else "این حساب قبلاً به نماینده دیگری متصل شده است."
            messages.error(request, detail)
            return redirect("agent_link", key=key)
        messages.success(request, "حساب موجود نماینده در پاسارگارد متصل شد.")
        return redirect("agent", key=key)
    error = load_agent_roles(form)
    if request.method == "POST" and not error and form.is_valid():
        try:
            agent_sync.provision(key, form.cleaned_data["role_id"], form.cleaned_data["new_password2"])
        except pasarguard.PanelError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "حساب نماینده در پاسارگارد متصل شد.")
            return redirect("agent", key=key)
    return render(request, "agent_link.html", {"account": account, "form": form, "error": error})


@owner_required
@require_POST
def agent_services_sync(request, key):
    get_object_or_404(Account, pk=key, user__is_superuser=False)
    try:
        count = domain.queue_owner_sync(request.user, key)
    except domain.DomainError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"{count} سرویس برای انتساب به نماینده در صف قرار گرفت.")
    return redirect("agent", key=key)


@login_required
def profile(request):
    link = ""
    if request.method == "POST":
        if request.POST.get("action") == "unlink":
            telegram.unlink(request.user)
            messages.success(request, "اتصال تلگرام قطع شد.")
            return redirect("profile")
        if not request.user.account.telegram_id:
            link = telegram.make_link(request.user)
    return render(request, "profile.html", {
        "bot_link": link, "bot_enabled": bool(settings.TELEGRAM_BOT_USERNAME and settings.TELEGRAM_BOT_TOKEN),
    })


@ensure_csrf_cookie
def miniapp(request):
    return render(request, "miniapp.html")


@require_POST
def miniapp_login(request):
    verified = telegram.verify_init_data(request.POST.get("init_data", ""))
    if not verified:
        return JsonResponse({"ok": False}, status=403)
    user, telegram_id = verified
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session.cycle_key()
    request.session["linked_telegram_id"] = telegram_id
    return JsonResponse({"ok": True})
