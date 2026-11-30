import base64
import hashlib
import hmac
import json
import time
from io import StringIO
from unittest.mock import patch

import httpx
from django.core.management import call_command
from django.test import TestCase, override_settings

from accounts.models import User
from accounts.services import create_access_token
from billing.models import Subscription, WebhookEvent
from billing.services import (
    PLANS,
    _polar_error_detail,
    can_add_monitor,
    get_plan_summary,
    handle_webhook_event,
    monitors_limit,
)
from monitors.models import Monitor

SECRET = "whsec_" + base64.b64encode(b"test-webhook-secret").decode()
SECRET_KEY_BYTES = base64.b64decode(SECRET[6:])


def polar_event(
    event_type="subscription.created",
    *,
    sub_id="sub_1",
    product_id="",
    status="active",
    customer_id="cus_1",
    metadata=None,
    period_end="2030-01-01T00:00:00Z",
):
    return {
        "type": event_type,
        "data": {
            "id": sub_id,
            "status": status,
            "product_id": product_id,
            "customer_id": customer_id,
            "current_period_end": period_end,
            "customer": {"id": customer_id, "email": "hook@example.com"},
            "metadata": metadata or {},
        },
    }


class BillingLogicTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tester", "t@example.com", "password123")

    def test_free_defaults(self):
        self.assertEqual(monitors_limit(self.user), 1)
        ok, _ = can_add_monitor(self.user)
        self.assertTrue(ok)
        summary = get_plan_summary(self.user)
        self.assertEqual(summary["plan"], "free")
        self.assertEqual(summary["monitors_used"], 0)

    def test_pro_plan_raises_limit(self):
        Subscription.objects.create(user=self.user, plan="pro", status="active")
        self.assertEqual(monitors_limit(self.user), 10)
        self.assertEqual(get_plan_summary(self.user)["plan"], "pro")

    def test_canceled_without_period_falls_back_to_free(self):
        Subscription.objects.create(user=self.user, plan="pro", status="canceled")
        self.assertEqual(monitors_limit(self.user), 1)

    def test_plan_limit_enforcement(self):
        Subscription.objects.create(user=self.user, plan="pro", status="active")
        for index in range(10):
            Monitor.objects.create(owner=self.user, name=f"M{index}", url=f"https://example{index}.com")
        ok, reason = can_add_monitor(self.user)
        self.assertFalse(ok)
        self.assertIn("limit", reason.lower())


class WebhookIdempotencyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("hookuser", "hook@example.com", "password123")

    def _event(self, plan="pro"):
        return polar_event(metadata={"user_id": str(self.user.pk), "plan": plan})

    def test_duplicate_delivery_processed_once(self):
        handle_webhook_event(self._event("pro"), "delivery-1")
        # A replay may carry different data; it must be ignored.
        handle_webhook_event(self._event("business"), "delivery-1")
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.plan, "pro")
        self.assertEqual(WebhookEvent.objects.count(), 1)
        self.assertIsNotNone(WebhookEvent.objects.get(id="delivery-1").processed_at)

    def test_distinct_deliveries_both_processed(self):
        handle_webhook_event(self._event("pro"), "d1")
        handle_webhook_event(self._event("business"), "d2")
        self.assertEqual(Subscription.objects.get(user=self.user).plan, "business")
        self.assertEqual(WebhookEvent.objects.count(), 2)

    def test_event_without_delivery_still_applied(self):
        handle_webhook_event(self._event(), "")
        self.assertTrue(Subscription.objects.filter(user=self.user).exists())

    def test_subscription_revoked_drops_to_free(self):
        Subscription.objects.create(user=self.user, plan="pro", status="active", polar_subscription_id="sub_99")
        handle_webhook_event({"type": "subscription.revoked", "data": {"id": "sub_99"}}, "revoke-1")
        subscription = Subscription.objects.get(user=self.user)
        self.assertEqual(subscription.status, Subscription.Status.CANCELED)
        self.assertEqual(subscription.plan, "free")

    def test_subscription_canceled_keeps_plan_until_period_end(self):
        subscription = Subscription.objects.create(
            user=self.user, plan="pro", status="active", polar_subscription_id="sub_77"
        )
        handle_webhook_event(
            {
                "type": "subscription.canceled",
                "data": {"id": "sub_77", "current_period_end": "2030-01-01T00:00:00Z"},
            },
            "cancel-1",
        )
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, Subscription.Status.CANCELED)
        self.assertEqual(subscription.plan, "pro")  # still paid through the period
        self.assertEqual(monitors_limit(self.user), 10)

    def test_webhook_processed_audit_once(self):
        from audit.models import AuditLogEntry

        handle_webhook_event(self._event(), "delivery-audit")
        handle_webhook_event(self._event("business"), "delivery-audit")
        self.assertEqual(
            AuditLogEntry.objects.filter(kind="billing.webhook_processed", payload__event_id="delivery-audit").count(),
            1,
        )


def signed_headers(body, msg_id="msg-1", timestamp=None):
    """Standard Webhooks headers for ``body`` (what Polar actually sends)."""
    ts = timestamp or str(int(time.time()))
    signed = f"{msg_id}.{ts}.".encode() + body
    signature = base64.b64encode(hmac.new(SECRET_KEY_BYTES, signed, hashlib.sha256).digest()).decode()
    return {
        "Webhook-Id": msg_id,
        "Webhook-Timestamp": ts,
        "Webhook-Signature": f"v1,{signature}",
    }


WEBHOOK_PATHS = ("/api/webhooks/polar", "/api/billing/webhook")


@override_settings(POLAR_WEBHOOK_SECRET=SECRET)
class WebhookSignatureTests(TestCase):
    """Verification behaves identically on the canonical and legacy paths."""

    def setUp(self):
        self.user = User.objects.create_user("siguser", "sig@example.com", "password123")
        self.body = json.dumps(polar_event(metadata={"user_id": str(self.user.pk), "plan": "pro"})).encode()

    def _post(self, path, body, headers):
        return self.client.post(path, body, content_type="application/json", headers=headers)

    def test_valid_signature_processes(self):
        for index, path in enumerate(WEBHOOK_PATHS):
            with self.subTest(path=path):
                Subscription.objects.all().delete()
                WebhookEvent.objects.all().delete()
                response = self._post(path, self.body, signed_headers(self.body, f"msg-{index}"))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, b"received")
                self.assertEqual(Subscription.objects.get(user=self.user).plan, "pro")

    def test_tampered_body_rejected(self):
        for path in WEBHOOK_PATHS:
            with self.subTest(path=path):
                response = self._post(path, self.body + b" ", signed_headers(self.body))
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Subscription.objects.filter(user=self.user).exists())

    def test_stale_timestamp_rejected(self):
        for path in WEBHOOK_PATHS:
            with self.subTest(path=path):
                headers = signed_headers(self.body, timestamp=str(int(time.time()) - 3600))
                response = self._post(path, self.body, headers)
                self.assertEqual(response.status_code, 400)


@override_settings(POLAR_WEBHOOK_SECRET=SECRET)
class PolarWebhookPathTests(TestCase):
    """POST /api/webhooks/polar is the path registered in the Polar dashboard."""

    URL = "/api/webhooks/polar"

    def setUp(self):
        self.user = User.objects.create_user("polaruser", "polar@example.com", "password123")
        self.body = json.dumps(polar_event(metadata={"user_id": str(self.user.pk), "plan": "pro"})).encode()

    def _post(self, body=None, headers=None):
        return self.client.post(
            self.URL,
            body if body is not None else self.body,
            content_type="application/json",
            headers=headers or {},
        )

    def test_signed_delivery_applies_and_records_id(self):
        response = self.client.post(
            self.URL,
            self.body,
            content_type="application/json",
            headers=signed_headers(self.body, "polar-delivery-1"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"received")
        self.assertEqual(Subscription.objects.get(user=self.user).plan, "pro")
        self.assertIsNotNone(WebhookEvent.objects.get(id="polar-delivery-1").processed_at)

    def test_missing_signature_headers_rejected(self):
        response = self._post()
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Subscription.objects.filter(user=self.user).exists())
        self.assertFalse(WebhookEvent.objects.exists())

    def test_partial_signature_headers_rejected(self):
        headers = signed_headers(self.body, "polar-partial")
        headers.pop("Webhook-Timestamp")
        response = self._post(headers=headers)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(WebhookEvent.objects.exists())

    @override_settings(POLAR_WEBHOOK_SECRET="")
    def test_unset_secret_fails_closed(self):
        response = self._post(headers=signed_headers(self.body, "polar-nosecret"))
        self.assertEqual(response.status_code, 503)
        self.assertFalse(WebhookEvent.objects.exists())

    def test_duplicate_delivery_id_applied_once(self):
        headers = signed_headers(self.body, "polar-dup")
        for _ in range(2):
            response = self._post(headers=headers)
            self.assertEqual(response.status_code, 200)
        self.assertEqual(WebhookEvent.objects.count(), 1)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.URL).status_code, 405)


class CheckoutGuardTests(TestCase):
    """Checkout fails closed until Polar is configured for the plan.

    `PLANS` snapshots `POLAR_PRODUCT_IDS` at import time, so the plan-level guard
    is exercised by patching the table entry instead of `override_settings`.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            "buyer", "buyer@example.com", "password123", email_verified=True
        )
        self.access = create_access_token(self.user)

    def _checkout(self, plan="pro"):
        return self.client.post(
            "/api/billing/checkout",
            json.dumps({"plan": plan}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.access}",
        )

    def test_checkout_rejected_while_polar_product_is_unconfigured(self):
        # This is the "Coming soon" contract: no product id -> no purchase.
        with patch.dict(PLANS["pro"], {"product_id": ""}):
            response = self._checkout("pro")
        self.assertEqual(response.status_code, 400)
        self.assertIn("not configured", response.json()["detail"].lower())

    def test_checkout_never_calls_polar_without_a_product_id(self):
        with patch.dict(PLANS["business"], {"product_id": ""}):
            with patch("billing.services.httpx.post") as post:
                response = self._checkout("business")
        self.assertEqual(response.status_code, 400)
        post.assert_not_called()

    @override_settings(POLAR_ACCESS_TOKEN="")
    def test_checkout_reports_unconfigured_polar(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            response = self._checkout("pro")
        self.assertEqual(response.status_code, 503)
        self.assertIn("not configured", response.json()["detail"].lower())


def polar_response(status, payload, path="/checkout-sessions"):
    """Build an httpx.Response with the request attached (raise_for_status needs it)."""
    request = httpx.Request("POST", f"https://sandbox-api.polar.sh/v1{path}")
    if isinstance(payload, (bytes, str)):
        return httpx.Response(status, content=payload, request=request)
    return httpx.Response(status, json=payload, request=request)


@override_settings(POLAR_ACCESS_TOKEN="polar_oat_test")
class PolarAPIFailureTests(TestCase):
    """A provider-side failure must be a readable 502, never an opaque 500.

    Regression: `raise_for_status()` on Polar's reply raised HTTPStatusError
    straight through the view, so a wrong-environment product id or an expired
    token produced `Internal Server Error: /api/billing/checkout` with no hint.
    """

    def setUp(self):
        self.user = User.objects.create_user("shopper", "shopper@example.com", "password123", email_verified=True)
        self.access = create_access_token(self.user)

    def _checkout(self, plan="pro"):
        return self.client.post(
            "/api/billing/checkout",
            json.dumps({"plan": plan}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.access}",
        )

    def _portal(self):
        return self.client.post(
            "/api/billing/portal",
            json.dumps({}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.access}",
        )

    def test_checkout_success_returns_polar_url(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(200, {"id": "cs_1", "url": "https://polar.sh/checkout/cs_1"}),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["url"], "https://polar.sh/checkout/cs_1")

    def test_checkout_maps_product_not_found_to_502(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_from_other_env"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(422, {"detail": "Product not found."}),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 502)
        detail = response.json()["detail"]
        self.assertIn("rejected the request", detail)
        self.assertIn("Product not found", detail)

    def test_checkout_maps_rejected_credentials_to_502(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(401, {"detail": "Unauthorized"}),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 502)
        self.assertIn("credentials", response.json()["detail"].lower())

    def test_checkout_maps_provider_outage_to_502(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(503, "<html>maintenance</html>"),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 502)
        self.assertIn("try again", response.json()["detail"].lower())

    def test_checkout_maps_timeout_to_502(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                side_effect=httpx.ConnectTimeout("timed out"),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 502)
        self.assertIn("unreachable", response.json()["detail"].lower())

    def test_checkout_maps_missing_url_to_502(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(200, {"id": "cs_1"}),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 502)
        self.assertIn("did not return a checkout URL", response.json()["detail"])

    def test_checkout_maps_not_found_to_environment_hint(self):
        # Polar answers 404 when the product id belongs to the other environment
        # (sandbox vs live) or to another organization — the classic mismatch.
        with patch.dict(PLANS["pro"], {"product_id": "prod_from_other_env"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(404, {"detail": "Product not found"}),
            ):
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 502)
        detail = response.json()["detail"]
        self.assertIn("404", detail)
        self.assertIn("POLAR_PRODUCT_PRO", detail)

    @override_settings(
        POLAR_API_BASE_URL="https://proxy.internal/polar/v1",
        POLAR_API_BASE="https://proxy.internal/polar/v1",
    )
    def test_checkout_calls_the_configured_base(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(200, {"url": "https://polar.sh/checkout/cs_1"}),
            ) as post:
                response = self._checkout("pro")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_args.args[0], "https://proxy.internal/polar/v1/checkout-sessions")

    def test_polar_calls_follow_the_trailing_slash_redirect(self):
        # `GET /v1/products` answers 307 -> `/v1/products/`; httpx does not follow
        # redirects by default, which surfaced as "Billing request failed (307)".
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(200, {"url": "https://polar.sh/checkout/cs_1"}),
            ) as post:
                self._checkout("pro")
        self.assertTrue(post.call_args.kwargs["follow_redirects"])

    def test_portal_maps_provider_failure_to_502(self):
        self.user.polar_customer_id = "cus_123"
        self.user.save(update_fields=["polar_customer_id"])
        with patch(
            "billing.services.httpx.post",
            return_value=polar_response(422, {"detail": "Customer not found."}, "/customer-sessions"),
        ):
            response = self._portal()
        self.assertEqual(response.status_code, 502)
        self.assertIn("Customer not found", response.json()["detail"])

    def test_oauth_error_description_is_preferred_over_the_code(self):
        detail = _polar_error_detail(
            polar_response(
                401,
                {
                    "error": "invalid_token",
                    "error_description": "The access token provided is expired, revoked, malformed.",
                },
            )
        )
        self.assertIn("expired, revoked", detail)

    def test_portal_without_customer_stays_400(self):
        with patch("billing.services.httpx.post") as post:
            response = self._portal()
        self.assertEqual(response.status_code, 400)
        post.assert_not_called()


@override_settings(
    POLAR_ACCESS_TOKEN="polar_oat_test",
    POLAR_API_BASE_URL="",
    POLAR_API_BASE="https://api.polar.sh/v1",
)
class PolarCheckCommandTests(TestCase):
    """`manage.py polar_check` reports the host, the token and each product."""

    def _run(self):
        out = StringIO()
        call_command("polar_check", stdout=out)
        return out.getvalue()

    def test_reports_resolved_products(self):
        listing = polar_response(200, {"items": [{"id": "prod_pro"}]})
        pro = polar_response(200, {"id": "prod_pro", "name": "Pro monthly", "type": "recurring"})
        business = polar_response(200, {"id": "prod_biz", "name": "Business monthly", "type": "recurring"})
        with patch.dict(PLANS["pro"], {"product_id": "prod_pro"}):
            with patch.dict(PLANS["business"], {"product_id": "prod_biz"}):
                with patch("billing.services.httpx.get", side_effect=[listing, pro, business]):
                    output = self._run()
        self.assertIn("(live, from default)", output)
        self.assertIn("token accepted", output)
        self.assertIn("Pro monthly", output)
        self.assertIn("Business monthly", output)
        self.assertNotIn("Checkout will not work", output)

    @override_settings(
        POLAR_API_BASE_URL="https://proxy.internal/polar/v1",
        POLAR_API_BASE="https://proxy.internal/polar/v1",
    )
    def test_reports_the_base_url_override(self):
        listing = polar_response(200, {"items": []})
        pro = polar_response(200, {"name": "Pro monthly"})
        business = polar_response(200, {"name": "Business monthly"})
        with patch.dict(PLANS["pro"], {"product_id": "prod_pro"}):
            with patch.dict(PLANS["business"], {"product_id": "prod_biz"}):
                with patch("billing.services.httpx.get", side_effect=[listing, pro, business]):
                    output = self._run()
        self.assertIn("https://proxy.internal/polar/v1", output)
        self.assertIn("from POLAR_API_BASE_URL", output)

    def test_probes_follow_redirects(self):
        listing = polar_response(200, {"items": []})
        pro = polar_response(200, {"name": "Pro monthly"})
        business = polar_response(200, {"name": "Business monthly"})
        with patch.dict(PLANS["pro"], {"product_id": "prod_pro"}):
            with patch.dict(PLANS["business"], {"product_id": "prod_biz"}):
                with patch("billing.services.httpx.get", side_effect=[listing, pro, business]) as get:
                    self._run()
        for call in get.call_args_list:
            self.assertTrue(call.kwargs["follow_redirects"])

    @override_settings(
        DEBUG=False,
        POLAR_API_BASE_URL="https://sandbox-api.polar.sh/v1",
        POLAR_API_BASE="https://sandbox-api.polar.sh/v1",
    )
    def test_flags_sandbox_base_on_a_production_deployment(self):
        listing = polar_response(200, {"items": []})
        pro = polar_response(200, {"name": "Pro monthly"})
        business = polar_response(200, {"name": "Business monthly"})
        with patch.dict(PLANS["pro"], {"product_id": "prod_pro"}):
            with patch.dict(PLANS["business"], {"product_id": "prod_biz"}):
                with patch("billing.services.httpx.get", side_effect=[listing, pro, business]):
                    output = self._run()
        self.assertIn("(sandbox, from POLAR_API_BASE_URL)", output)
        self.assertIn("production (DEBUG=False)", output)
        self.assertIn("refused", output)

    def test_flags_a_product_from_the_other_environment(self):
        listing = polar_response(200, {"items": []})
        missing = polar_response(404, {"detail": "Product not found"})
        with patch.dict(PLANS["pro"], {"product_id": "prod_other_env"}):
            with patch.dict(PLANS["business"], {"product_id": ""}):
                with patch("billing.services.httpx.get", side_effect=[listing, missing]):
                    output = self._run()
        self.assertIn("404", output)
        self.assertIn("prod_other_env", output)
        self.assertIn("coming soon", output)
        self.assertIn("Checkout will not work", output)

    @override_settings(POLAR_ACCESS_TOKEN="")
    def test_reports_unconfigured_token_without_calling_polar(self):
        with patch("billing.services.httpx.get") as get:
            output = self._run()
        self.assertIn("POLAR_ACCESS_TOKEN is unset", output)
        get.assert_not_called()


SANDBOX_BASE = "https://sandbox-api.polar.sh/v1"


@override_settings(POLAR_ACCESS_TOKEN="polar_oat_test", POLAR_API_BASE_URL=SANDBOX_BASE, POLAR_API_BASE=SANDBOX_BASE)
class ProductionSandboxGuardTests(TestCase):
    """A live deployment must refuse to bill through the sandbox API.

    The base URL is the only environment switch, so a leftover sandbox base on a
    production service used to create checkouts that never paid and never
    granted a plan — silently. It now fails closed with 503.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            "guarduser", "guard@example.com", "password123", email_verified=True, polar_customer_id="cus_1"
        )
        self.access = create_access_token(self.user)

    def _checkout(self):
        return self.client.post(
            "/api/billing/checkout",
            json.dumps({"plan": "pro"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.access}",
        )

    def _portal(self):
        return self.client.post(
            "/api/billing/portal",
            json.dumps({}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.access}",
        )

    @override_settings(DEBUG=False)
    def test_checkout_refused_in_production(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch("billing.services.httpx.post") as post:
                response = self._checkout()
        self.assertEqual(response.status_code, 503)
        self.assertIn("sandbox API", response.json()["detail"])
        self.assertIn("POLAR_API_BASE_URL", response.json()["detail"])
        post.assert_not_called()

    @override_settings(DEBUG=False)
    def test_portal_refused_in_production(self):
        with patch("billing.services.httpx.post") as post:
            response = self._portal()
        self.assertEqual(response.status_code, 503)
        self.assertIn("sandbox API", response.json()["detail"])
        post.assert_not_called()

    @override_settings(DEBUG=True)
    def test_sandbox_allowed_in_debug(self):
        with patch.dict(PLANS["pro"], {"product_id": "prod_test"}):
            with patch(
                "billing.services.httpx.post",
                return_value=polar_response(200, {"url": "https://sandbox.polar.sh/checkout/cs_1"}),
            ):
                response = self._checkout()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["url"], "https://sandbox.polar.sh/checkout/cs_1")
