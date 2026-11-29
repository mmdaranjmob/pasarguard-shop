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

from . import agent_sync, domain, pasarguard, telegram
from .models import Account, Ledger, Operation, PaymentSettings, Plan, Service, TopUp


RESELLER_ROLE = {"id": 7, "name": "Shop reseller", "is_owner": False, "permissions": {"users": {"read": {"scope": 1}}}}


class StoreFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("owner", password="Owner-only-pass123")
        cls.rep = User.objects.create_user("reza", password="Agent-only-pass123")
        cls.other = User.objects.create_user("mina", password="Other-agent-pass123")
        Account.objects.create(user=cls.owner)
        cls.account = Account.objects.create(user=cls.rep, panel_admin_id=31)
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
            if path == "/api/admins":
                self.assertEqual(kwargs["params"]["ids"], [31])
                return {"admins": [{"id": 31, "username": "reza", "status": "active"}]}
            if "/by-username/" in path:
                raise pasarguard.PanelError("missing", 404)
            if path == "/api/user":
                self.assertEqual(kwargs["json"]["group_ids"], [2, 4])
            if path.endswith("/set_owner"):
                self.assertEqual(kwargs["params"], {"admin_username": "reza"})
                state["admin"] = {"id": 31, "username": "reza"}
            elif method == "PUT" and path.endswith("/disabled"):
                state["status"] = "disabled" if kwargs["json"]["disabled"] else "active"
            elif method == "PUT":
                state.update(kwargs["json"])
            if path.endswith("/reset"):
                state["used_traffic"] = 0
            return dict(state)

        request.side_effect = panel_response
        domain.process_operation(domain.claim_operation())
        service.refresh_from_db()
        self.assertTrue(service.panel_owner_synced)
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

    @patch("store.pasarguard.request")
    def test_owner_creates_native_and_local_agent_and_native_status_syncs(self, api):
        native = {"id": 55, "username": "new-agent", "role": RESELLER_ROLE, "status": "active"}
        password = "Store-Safe!4567"

        def response(method, path, **kwargs):
            if path == "/api/admin-roles":
                return {"roles": [RESELLER_ROLE, {**RESELLER_ROLE, "id": 1, "is_owner": True}], "total": 2}
            if path == "/api/admins":
                return {"admins": [native] if "ids" in kwargs["params"] else []}
            if method == "POST" and path == "/api/admin":
                self.assertEqual(kwargs["json"]["role_id"], 7)
                self.assertEqual(kwargs["json"]["username"], native["username"])
                self.assertEqual(kwargs["json"]["password"], password)
                self.assertTrue(kwargs["json"]["note"].startswith("pasarguard-shop:"))
                return native
            if method == "PUT" and path == "/api/admin/by-id/55":
                native.update(kwargs["json"])
                return native
            self.fail(f"Unexpected API path {method} {path}")

        api.side_effect = response
        url = reverse("agent_create")
        self.client.force_login(self.rep)
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.client.force_login(self.owner)
        data = {"username": native["username"], "password1": password, "password2": password}
        self.assertContains(self.client.post(url, {**data, "role_id": 1}), "انتخاب")
        self.assertFalse(Account.objects.filter(user__username=native["username"]).exists())
        self.assertEqual(self.client.post(url, {**data, "role_id": 7}).status_code, 302)
        account = Account.objects.get(user__username=native["username"])
        self.assertEqual(account.panel_admin_id, native["id"])
        self.assertTrue(account.user.check_password(password))
        status_url = reverse("agent_status", args=[account.pk])
        self.assertEqual(self.client.post(status_url, {"active": "0"}).status_code, 302)
        self.assertEqual(native["status"], "disabled")
        account.user.refresh_from_db()
        self.assertFalse(account.user.is_active)
        native["status"] = "active"
        agent_sync.refresh_statuses()
        account.user.refresh_from_db()
        self.assertTrue(account.user.is_active)
        password = "Brand-New!4551"
        self.assertEqual(self.client.post(reverse("agent_password", args=[account.pk]), {
            "new_password1": password, "new_password2": password,
        }).status_code, 302)
        account.user.refresh_from_db()
        self.assertTrue(account.user.check_password(password))
        self.assertEqual(native["password"], password)

    @patch("store.pasarguard.request")
    def test_existing_agent_link_preserves_wallet_and_can_assign_legacy_service(self, api):
        account = Account.objects.get(user=self.other)
        account.balance = 400
        account.save(update_fields=["balance"])
        service = Service.objects.create(account=account, plan=self.plan, name="قدیمی", remote_id=44, remote_username="ps_legacy")
        user = {"id": 44, "username": "ps_legacy", "admin": {"id": 2}}
        native = {"id": 55, "username": "mina", "role": RESELLER_ROLE, "status": "active"}

        def response(method, path, **kwargs):
            if path == "/api/admins":
                return {"admins": [native]}
            if path == "/api/user/by-id/44/set_owner":
                self.assertEqual(kwargs["params"], {"admin_username": "mina"})
                user["admin"] = {"id": 55}
            return user

        api.side_effect = response
        self.client.force_login(self.owner)
        url = reverse("agent_link", args=[account.pk])
        self.assertEqual(self.client.post(url, {"action": "link"}).status_code, 302)
        self.assertEqual(domain.queue_owner_sync(self.owner, account.pk), 1)
        self.assertEqual(domain.queue_owner_sync(self.owner, account.pk), 0)
        domain.process_operation(domain.claim_operation())
        account.refresh_from_db()
        service.refresh_from_db()
        self.assertEqual(account.panel_admin_id, 55)
        self.assertEqual(account.balance, 400)
        self.assertTrue(service.panel_owner_synced)

    @patch("store.pasarguard.request")
    def test_connect_local_agent_recovers_remote_creation_when_response_was_lost(self, api):
        account = Account.objects.get(user=self.other)
        native = {"id": 55, "username": "mina", "role": RESELLER_ROLE, "status": "active"}
        password = "Store-Safe!4567"

        def response(method, path, **kwargs):
            if path == "/api/admins":
                return {"admins": [native] if "note" in native else []}
            if method == "POST":
                native["note"] = kwargs["json"]["note"]
                raise pasarguard.PanelError("timeout")
            self.assertEqual(path, "/api/admin/by-id/55")
            return native

        api.side_effect = response
        with self.assertRaises(pasarguard.PanelError):
            agent_sync.provision(account.pk, 7, password)
        agent_sync.provision(account.pk, 7, password)
        account.refresh_from_db()
        self.assertEqual(account.panel_admin_id, 55)
        self.assertEqual(sum(call.args[0] == "POST" for call in api.call_args_list), 1)

    @patch("store.pasarguard.request")
    def test_failed_ownership_assignment_keeps_purchase_for_idempotent_review(self, api):
        self.account.balance = 500
        self.account.save(update_fields=["balance"])
        service = domain.queue_create(self.rep, self.plan.pk, "نام", uuid4())
        state = {"id": 88, "username": service.remote_username, "admin": {"id": 2}}
        created = False
        can_assign = False

        def response(method, path, **kwargs):
            nonlocal created
            if path == "/api/admins":
                return {"admins": [{"id": 31, "username": "reza", "status": "active"}]}
            if "/by-username/" in path and not created:
                raise pasarguard.PanelError("missing", 404)
            if method == "POST" and path == "/api/user":
                self.assertFalse(created)
                created = True
            if path.endswith("/set_owner"):
                if not can_assign:
                    raise pasarguard.PanelError("denied", 403)
                state["admin"] = {"id": 31}
            return state

        api.side_effect = response
        domain.process_operation(domain.claim_operation())
        operation = service.operation_set.get()
        self.assertEqual(operation.status, Operation.Status.REVIEW)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, 400)
        can_assign = True
        domain.resolve_operation(self.owner, operation, Operation.Status.DONE)
        service.refresh_from_db()
        self.assertTrue(service.panel_owner_synced)
        self.assertEqual(service.remote_id, 88)
        self.assertEqual(Ledger.objects.filter(account=self.account).count(), 1)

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
