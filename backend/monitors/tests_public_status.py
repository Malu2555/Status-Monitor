"""Public status surfaces: overall banner, incidents, maintenance, history."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from monitors.models import Check, Incident, MaintenanceWindow, Monitor, StatusPage


class PublicFeedTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("feeduser", "feed@example.com", "CorrectHorse1")
        # The seed migration may publish the operator's own monitor (SELF_MONITOR_URL).
        Monitor.objects.update(is_public=False)
        self.up = Monitor.objects.create(
            owner=self.user, name="Website", url="https://example.com", last_status=Monitor.Status.UP
        )
        self.pending = Monitor.objects.create(
            owner=self.user, name="API", url="https://api.example.com", last_status=Monitor.Status.UNKNOWN
        )

    def test_overall_degraded_when_a_monitor_is_pending(self):
        response = self.client.get("/api/public/monitors")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["overall"], "degraded")
        self.assertEqual(len(body["monitors"]), 2)
        self.assertEqual(body["active_incidents"], [])
        self.assertEqual(body["past_incidents"], [])
        self.assertEqual(body["maintenance"], [])

    def test_overall_down_when_a_monitor_is_down(self):
        self.up.last_status = Monitor.Status.DOWN
        self.up.save(update_fields=["last_status"])
        body = self.client.get("/api/public/monitors").json()
        self.assertEqual(body["overall"], "down")

    def test_overall_unknown_without_public_monitors(self):
        Monitor.objects.update(is_public=False)
        body = self.client.get("/api/public/monitors").json()
        self.assertEqual(body["overall"], "unknown")
        self.assertEqual(body["monitors"], [])

    def test_feed_lists_active_past_incidents_and_maintenance(self):
        now = timezone.now()
        Incident.objects.create(monitor=self.up, started_at=now - timedelta(minutes=5), checks_down=3)
        Incident.objects.create(monitor=self.up, started_at=now - timedelta(days=1), ended_at=now - timedelta(hours=23))
        MaintenanceWindow.objects.create(
            monitor=self.up,
            starts_at=now - timedelta(minutes=1),
            ends_at=now + timedelta(minutes=30),
            note="DB upgrade",
        )
        body = self.client.get("/api/public/monitors").json()
        self.assertEqual(body["active_incidents"][0]["monitor_name"], "Website")
        self.assertEqual(body["active_incidents"][0]["checks_down"], 3)
        self.assertEqual(body["past_incidents"][0]["monitor_name"], "Website")
        self.assertEqual(body["maintenance"][0]["note"], "DB upgrade")

    def test_feed_monitor_history_fields(self):
        check = Check.objects.create(monitor=self.up, is_up=True)
        Check.objects.filter(pk=check.pk).update(checked_at=timezone.now() - timedelta(days=2))
        body = self.client.get("/api/public/monitors").json()
        monitor = next(item for item in body["monitors"] if item["id"] == self.up.pk)
        self.assertEqual(monitor["uptime_7d"], 100.0)
        self.assertEqual(monitor["uptime_30d"], 100.0)
        self.assertEqual(len(monitor["uptime_30d_series"]), 1)
        self.assertEqual(monitor["uptime_30d_series"][0]["samples"], 1)


class PublicStatusPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("pageuser", "page@example.com", "CorrectHorse1")
        self.monitor = Monitor.objects.create(
            owner=self.user, name="Checkout", url="https://shop.example.com", last_status=Monitor.Status.UP
        )
        self.hidden = Monitor.objects.create(
            owner=self.user, name="Internal", url="https://internal.example.com", is_active=False
        )
        self.page = StatusPage.objects.create(owner=self.user, slug="acme", title="Acme Status")
        self.page.monitors.set([self.monitor, self.hidden])

    def test_payload_has_banner_incidents_and_maintenance(self):
        now = timezone.now()
        Incident.objects.create(monitor=self.monitor, started_at=now - timedelta(minutes=10), checks_down=2)
        MaintenanceWindow.objects.create(
            monitor=self.monitor, starts_at=now - timedelta(minutes=1), ends_at=now + timedelta(minutes=20)
        )
        body = self.client.get("/api/public/statuspages/acme").json()
        self.assertEqual(body["slug"], "acme")
        self.assertEqual(body["overall"], "up")
        # Inactive monitors never leak onto a public page.
        self.assertEqual([monitor["name"] for monitor in body["monitors"]], ["Checkout"])
        self.assertEqual(len(body["active_incidents"]), 1)
        self.assertEqual(len(body["maintenance"]), 1)

    def test_payload_includes_daily_history(self):
        check = Check.objects.create(monitor=self.monitor, is_up=False)
        Check.objects.filter(pk=check.pk).update(checked_at=timezone.now() - timedelta(days=1))
        body = self.client.get("/api/public/statuspages/acme").json()
        monitor = body["monitors"][0]
        self.assertEqual(monitor["uptime_30d"], 0.0)
        self.assertEqual(len(monitor["uptime_30d_series"]), 1)
        self.assertEqual(monitor["uptime_30d_series"][0]["up_ratio"], 0.0)

    def test_private_page_returns_404(self):
        self.page.is_public = False
        self.page.save(update_fields=["is_public"])
        self.assertEqual(self.client.get("/api/public/statuspages/acme").status_code, 404)
