import re

from django import forms
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.contrib.auth.models import User

from .domain import MAX_GIB, MAX_MONEY
from .models import Account, Operation, PaymentSettings, Plan, TopUp


class AgentCreateForm(UserCreationForm):
    role_id = forms.TypedChoiceField(label="نقش در پاسارگارد", coerce=int)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ["username"]
        labels = {"username": "نام کاربری"}

    def clean_username(self):
        username = super().clean_username()
        if len(username) > 34:
            raise forms.ValidationError("نام کاربری پاسارگارد حداکثر ۳۴ نویسه است.")
        return username

    def clean(self):
        data = super().clean()
        validate_password_field(self, data, "password2")
        return data


class AgentSyncForm(SetPasswordForm):
    role_id = forms.TypedChoiceField(label="نقش در پاسارگارد", coerce=int)

    def clean(self):
        data = super().clean()
        validate_password_field(self, data, "new_password2")
        return data


def validate_password_field(form, data, field):
    password = data.get(field)
    if password and (len(password) < 12 or len(password.encode()) > 72 or '"' in password
                     or any(len(re.findall(pattern, password)) < 2 for pattern in (r"\d", r"[A-Z]", r"[a-z]"))
                     or not any(character in "!@#$%^&*()-_=+[]{}|;:,.<>?/~`" for character in password)):
        form.add_error(field, "رمز پاسارگارد باید دست‌کم ۱۲ نویسه، دو رقم، دو حرف بزرگ و دو حرف کوچک لاتین و یک علامت داشته باشد. حداکثر ۷۲ بایت و بدون گیومه دوتایی.")


class PlanForm(forms.ModelForm):
    group_ids = forms.TypedMultipleChoiceField(label="گروه‌های پاسارگارد", coerce=int,
                                               widget=forms.CheckboxSelectMultiple)
    price = forms.IntegerField(label="قیمت پلن (تومان)", min_value=0, max_value=MAX_MONEY)
    extra_gib_price = forms.IntegerField(label="قیمت هر گیگ اضافه (تومان)", min_value=0, max_value=MAX_MONEY)
    reset_price = forms.IntegerField(label="هزینه ریست مصرف (تومان)", min_value=0, max_value=MAX_MONEY)
    gib = forms.IntegerField(label="حجم (گیگابایت)", min_value=1, max_value=MAX_GIB)
    days = forms.IntegerField(label="مدت (روز)", min_value=1, max_value=3650)

    class Meta:
        model = Plan
        fields = ["name", "price", "gib", "days", "group_ids", "extra_gib_price", "reset_price", "active"]
        labels = {"name": "نام پلن", "active": "قابل خرید"}

    def __init__(self, *args, groups, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["group_ids"].choices = [
            (item["id"], item["name"]) for item in groups if not item.get("is_disabled")
        ]


class TopUpForm(forms.ModelForm):
    amount = forms.IntegerField(label="مبلغ (تومان)", min_value=1, max_value=MAX_MONEY)
    reference = forms.RegexField(
        label="شماره پیگیری کارت‌به‌کارت", regex=r"^[0-9A-Za-z-]{3,40}$",
        error_messages={"invalid": "شماره پیگیری باید شامل ۳ تا ۴۰ رقم یا حرف لاتین باشد."},
    )

    class Meta:
        model = TopUp
        fields = ["amount", "reference", "receipt"]
        labels = {"receipt": "عکس رسید (اختیاری)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            self.data = self.data.copy()
            self.data["reference"] = normalize_digits(self.data.get("reference", "")).strip().upper()

    def clean_receipt(self):
        receipt = self.cleaned_data["receipt"]
        if receipt and (receipt.size > 5 * 1024 * 1024 or receipt.image.format not in {"PNG", "JPEG", "WEBP"}):
            raise forms.ValidationError("رسید باید PNG، JPEG یا WebP و حداکثر ۵ مگابایت باشد.")
        return receipt


def normalize_digits(text):
    return text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


class PaymentForm(forms.ModelForm):
    card = forms.CharField(label="شماره کارت مقصد", max_length=24)

    class Meta:
        model = PaymentSettings
        fields = ["card", "holder"]
        labels = {"holder": "نام صاحب کارت"}

    def clean_card(self):
        card = normalize_digits(self.cleaned_data["card"]).replace(" ", "").replace("-", "")
        if len(card) != 16 or not card.isascii() or not card.isdigit():
            raise forms.ValidationError("شماره کارت باید ۱۶ رقم باشد.")
        return card


class BuyForm(forms.Form):
    name = forms.CharField(label="نام سرویس", max_length=100)
    request_id = forms.UUIDField(widget=forms.HiddenInput)
    terms = forms.CharField(max_length=64, widget=forms.HiddenInput)
    account = forms.ModelChoiceField(queryset=Account.objects.none(), label="حساب سرویس", required=False)

    def __init__(self, *args, owner=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not owner:
            del self.fields["account"]
        else:
            field = self.fields["account"]
            field.queryset = Account.objects.filter(
                user__is_active=True, user__is_superuser=False, panel_admin_id__isnull=False,
            ).select_related("user")
            field.empty_label = "حساب مالک (بدون هزینه)"
            field.help_text = "اگر نماینده انتخاب شود، قیمت پلن از کیف پول همان نماینده کسر می‌شود."


SERVICE_ACTIONS = [(kind, label) for kind, label in Operation.Kind.choices
                   if kind not in (Operation.Kind.CREATE, Operation.Kind.SYNC_OWNER)]


class ActionForm(forms.Form):
    kind = forms.ChoiceField(choices=SERVICE_ACTIONS)
    gib = forms.IntegerField(required=False, min_value=1, max_value=MAX_GIB)
    rates = forms.CharField(max_length=32, widget=forms.HiddenInput)
    request_id = forms.UUIDField(widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        if data.get("kind") in (Operation.Kind.INCREASE, Operation.Kind.DECREASE) and not data.get("gib"):
            self.add_error("gib", "حجم تغییر را وارد کن.")
        return data


class ReviewTopUpForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "تأیید"), ("reject", "رد")])
    note = forms.CharField(label="یادداشت بررسی", max_length=240, required=False)


class AdjustWalletForm(forms.Form):
    amount = forms.IntegerField(label="تغییر موجودی (تومان)", min_value=-MAX_MONEY, max_value=MAX_MONEY)
    note = forms.CharField(label="دلیل اصلاح", max_length=150)

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount == 0:
            raise forms.ValidationError("مقدار اصلاح باید غیرصفر باشد.")
        return amount
