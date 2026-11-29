import hashlib
import hmac
import json
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import domain, pasarguard, telegram
from .models import Account, Ledger, Operation, PaymentSettings, Plan, Service, TopUp


class StoreFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("owner", password="Owner-only-pass123")
        cls.rep = User.objects.create_user("reza", password="Agent-only-pass123")
        cls.other = User.objects.create_user("mina", password="Other-agent-pass123")
        Account.objects.create(user=cls.owner)
        cls.account = Account.objects.create(user=cls.rep)
        Account.objects.create(user=cls.other)
        cls.plan = Plan.objects.create(name="پلن آزمایشی", price=100, gib=5, days=30,
                                       group_ids=[2, 4], extra_gib_price=20, reset_price=5)
        PaymentSettings.objects.create(pk=1, card="1234567890123456", holder="مالک")

    def test_wallet_review_is_idempotent_and_owner_only(self):
        self.client.force_login(self.rep)
        self.assertContains(self.client.get(reverse("wallet")), "1234567890123456")
        response = self.client.post(reverse("wallet"), {"amount": 500, "reference": "۱۲۳۴۵"})
        self.assertRedirects(response, reverse("wallet"))
        topup = TopUp.objects.get(reference="12345")
        review_url = reverse("topup_review", args=[topup.pk])
        self.assertEqual(self.client.post(review_url, {"decision": "approve"}).status_code, 403)
        self.client.force_login(self.owner)
        for _ in range(2):
            self.assertEqual(self.client.post(review_url, {"decision": "approve"}).status_code, 302)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 500)
        self.assertEqual(Ledger.objects.filter(account=self.account).count(), 1)

    @patch("store.views.pasarguard.groups")
    def test_only_owner_can_assign_multiple_active_groups(self, groups):
        groups.return_value = [{"id": 2, "name": "A"}, {"id": 4, "name": "B"}, {"id": 8, "name": "C", "is_disabled": True}]
        url = reverse("plan_create")
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(url), "گروه‌های پاسارگارد")
        form = {"name": "پایه", "price": 160, "gib": 8, "days": 30,
                "group_ids": [2, 4], "extra_gib_price": 0, "reset_price": 0, "active": "on"}
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertEqual(Plan.objects.get(name="پایه").group_ids, [2, 4])
        form.update(name="خراب", group_ids=[8])
        self.assertEqual(self.client.post(url, form).status_code, 200)
        self.assertFalse(Plan.objects.filter(name="خراب").exists())

    @patch("store.pasarguard.request")
    def test_purchase_and_manage_only_owned_service(self, request):
        self.account.balance = 500
        self.account.save(update_fields=["balance"])
        self.client.force_login(self.rep)
        buy_url = reverse("buy", args=[self.plan.pk])
        payload = {"name": "سرویس الف", "request_id": uuid4(), "terms": domain.plan_terms(self.plan)}
        self.assertEqual(self.client.post(buy_url, payload).status_code, 302)
        self.assertEqual(self.client.post(buy_url, payload).status_code, 302)
        service = Service.objects.get()
        state = {"id": 88, "username": service.remote_username, "data_limit": 5 * domain.GIB,
                 "used_traffic": domain.GIB, "status": "active", "subscription_url": "/sub/test"}

        def panel_response(method, path, **kwargs):
            if "/by-username/" in path:
                raise pasarguard.PanelError("missing", 404)
            if path == "/api/user":
                self.assertEqual(kwargs["json"]["group_ids"], [2, 4])
            if method == "PUT" and path.endswith("/disabled"):
                state["status"] = "disabled" if kwargs["json"]["disabled"] else "active"
            elif method == "PUT":
                state.update(kwargs["json"])
            if path.endswith("/reset"):
                state["used_traffic"] = 0
            return dict(state)

        request.side_effect = panel_response
        domain.process_operation(domain.claim_operation())
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 400)
        url = reverse("service", args=[service.pk])
        self.assertContains(self.client.get(url), "مدیریت سرویس")
        self.client.force_login(self.other)
        for method in (self.client.get, self.client.post):
            self.assertEqual(method(url).status_code, 404)
        self.client.force_login(self.rep)
        for kind, fields in (
            ("increase", {"gib": 2}), ("decrease", {"gib": 1}), ("reset", {}),
            ("disable", {}), ("enable", {}),
        ):
            response = self.client.post(url, {"request_id": uuid4(), "kind": kind, "rates": domain.plan_rates(self.plan), **fields})
            self.assertEqual(response.status_code, 302)
            domain.process_operation(domain.claim_operation())
        self.assertEqual(state["data_limit"], 6 * domain.GIB)
        self.assertEqual(state["used_traffic"], 0)
        self.assertEqual(state["status"], "active")
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 355)
        self.assertEqual(Operation.objects.filter(status="done").count(), 6)

    def test_changed_plan_price_does_not_charge_unconfirmed_amount(self):
        self.account.balance = 500
        self.account.save(update_fields=["balance"])
        terms = domain.plan_terms(self.plan)
        Plan.objects.filter(pk=self.plan.pk).update(price=300)
        self.client.force_login(self.rep)
        response = self.client.post(reverse("buy", args=[self.plan.pk]), {
            "name": "سرویس", "request_id": uuid4(), "terms": terms,
        })
        self.assertContains(response, "پلن تغییر کرده است.")
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 500)
        self.assertFalse(Operation.objects.exists())

    @patch("store.pasarguard.request", side_effect=pasarguard.PanelError("denied", 403))
    def test_definite_api_failure_refunds_once(self, request):
        self.account.balance = 500
        self.account.save(update_fields=["balance"])
        service = domain.queue_create(self.rep, self.plan.pk, "نام", uuid4())
        domain.process_operation(domain.claim_operation())
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 500)
        self.assertEqual(service.operation_set.get().status, Operation.Status.FAILED)
        self.assertEqual(Ledger.objects.filter(account=self.account).count(), 2)

    @patch("store.domain.live_service")
    @patch("store.pasarguard.request", side_effect=pasarguard.PanelError("timeout"))
    def test_ambiguous_reset_stays_for_owner_review(self, request, live_service):
        self.account.balance = 500
        self.account.save(update_fields=["balance"])
        service = domain.queue_create(self.rep, self.plan.pk, "نام", uuid4())
        op = service.operation_set.get()
        domain.finish_operation(op.pk, Operation.Status.QUEUED, Operation.Status.DONE, remote_id=88)
        service.refresh_from_db()
        domain.queue_action(self.rep, service, Operation.Kind.RESET, None, uuid4())
        domain.process_operation(domain.claim_operation())
        self.assertIsNone(domain.claim_operation())
        reset = service.operation_set.get(kind=Operation.Kind.RESET)
        self.assertEqual(reset.status, Operation.Status.REVIEW)
        domain.resolve_operation(self.owner, reset, Operation.Status.FAILED)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 400)
        request.assert_called_once()

    @override_settings(TELEGRAM_BOT_TOKEN="123:sample-token", TELEGRAM_BOT_USERNAME="shop_testbot")
    def test_linked_telegram_sign_in_and_revocation(self):
        link = telegram.make_link(self.rep)
        code = link.split("=")[1]
        self.assertTrue(telegram.bind(code, 123456))
        self.assertFalse(telegram.bind(code, 890456))
        fields = {"query_id": "sample", "auth_date": int(timezone.now().timestamp()),
                  "user": json.dumps({"id": 123456})}
        data_check = "\n".join(f"{name}={value}" for name, value in sorted(fields.items()))
        secret = hmac.digest(b"WebAppData", b"123:sample-token", "sha256")
        fields["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(self.client.post(reverse("miniapp_login"), {"init_data": urlencode(fields)}).status_code, 200)
        self.assertContains(self.client.get(reverse("wallet")), "کیف پول")
        self.assertEqual(self.client.post(reverse("miniapp_login"), {"init_data": urlencode(fields)}).status_code, 403)
        telegram.unlink(self.rep)
        self.assertEqual(self.client.get(reverse("wallet")).status_code, 302)
