"""Throttle isolation: strict action budgets must not share read-traffic buckets.

Ninja's cache key is ``throttle_<scope>_<ident>`` — the rate string is NOT part
of the key — so reusing one throttle class with different rates silently makes
every route share the strictest bucket. These tests pin the per-route scopes.
"""

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from accounts.models import User
from accounts.services import create_access_token
from config.settings import is_sandbox_base, resolve_polar_api_base
from config.throttling import ChannelTestThrottle, CrawlRunThrottle, MonitorAuthThrottle
from monitors.models import Monitor
from notifications.models import MonitorNotificationChannel


class ThrottleScopeTests(TestCase):
    def test_strict_and_read_scopes_are_distinct(self):
        self.assertNotEqual(ChannelTestThrottle("10/h").scope, MonitorAuthThrottle("200/h").scope)
        self.assertNotEqual(CrawlRunThrottle("10/h").scope, MonitorAuthThrottle("200/h").scope)

    def test_same_class_shares_one_bucket_regardless_of_rate(self):
        # Documents the hazard the per-route scopes exist to avoid.
        self.assertEqual(CrawlRunThrottle("10/h").scope, CrawlRunThrottle("5/h").scope)


@override_settings(DISABLE_THROTTLING=False)
class ThrottleIsolationEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        # Throttle history lives in the cache, which is not rolled back with the
        # test transaction, so drop it again after the test to keep later
        # throttling suites from inheriting this class's spent budget.
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("throttleuser", "t@example.com", "Str0ng-Pass!")
        self.access = create_access_token(self.user)
        self.auth = {"Authorization": f"Bearer {self.access}"}
        self.monitor = Monitor.objects.create(owner=self.user, name="Site", url="https://example.com")
        self.channel = MonitorNotificationChannel.objects.create(
            user=self.user, monitor=self.monitor, kind="email", address="t@example.com"
        )

    def _test_url(self) -> str:
        return f"/api/notifications/channels/{self.channel.pk}/test"

    def test_monitor_traffic_does_not_consume_the_test_email_budget(self):
        """Ten monitor reads used to starve the shared monitor_auth bucket."""
        for _ in range(10):
            response = self.client.get("/api/monitors", headers=self.auth)
            self.assertEqual(response.status_code, 200)
        response = self.client.post(self._test_url(), headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["detail"], "Test message delivered.")

    def test_test_email_keeps_its_own_hourly_budget(self):
        for _ in range(10):
            self.assertEqual(self.client.post(self._test_url(), headers=self.auth).status_code, 200)
        self.assertEqual(self.client.post(self._test_url(), headers=self.auth).status_code, 429)


class PolarApiBaseTests(SimpleTestCase):
    """`POLAR_API_BASE_URL` is the only knob; the default is always the live API."""

    def test_default_is_the_live_api(self):
        self.assertEqual(resolve_polar_api_base(""), "https://api.polar.sh/v1")
        self.assertEqual(resolve_polar_api_base(None), "https://api.polar.sh/v1")
        self.assertEqual(resolve_polar_api_base("   "), "https://api.polar.sh/v1")

    def test_override_with_a_path_is_used_as_given(self):
        self.assertEqual(
            resolve_polar_api_base("https://api.polar.sh/v1"),
            "https://api.polar.sh/v1",
        )
        self.assertEqual(
            resolve_polar_api_base("https://proxy.internal/polar/v1"),
            "https://proxy.internal/polar/v1",
        )

    # A bare host would otherwise produce /checkout-sessions at the root.
    def test_bare_host_gets_the_v1_segment(self):
        self.assertEqual(
            resolve_polar_api_base("https://sandbox-api.polar.sh"),
            "https://sandbox-api.polar.sh/v1",
        )
        self.assertEqual(
            resolve_polar_api_base("https://sandbox-api.polar.sh/"),
            "https://sandbox-api.polar.sh/v1",
        )

    def test_whitespace_and_trailing_slash_are_stripped(self):
        self.assertEqual(
            resolve_polar_api_base("  https://api.polar.sh/v1/  "),
            "https://api.polar.sh/v1",
        )

    def test_sandbox_host_is_detected(self):
        self.assertTrue(is_sandbox_base("https://sandbox-api.polar.sh/v1"))
        self.assertFalse(is_sandbox_base("https://api.polar.sh/v1"))
        self.assertFalse(is_sandbox_base("https://proxy.internal/polar/v1"))
        self.assertFalse(is_sandbox_base(""))
