from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core.telemetry import SCHEDULER_HEARTBEAT_KEY


class HealthEndpointTests(TestCase):
    def get(self):
        return self.client.get("/api/health")

    def test_health_ok(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["db"], "ok")
        self.assertEqual(body["cache"], "ok")

    def test_health_head_ok(self):
        """HEAD-only probes (UptimeRobot) get the same 200 as GET, body stripped."""
        response = self.client.head("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response.content, b"")

    @override_settings(HEALTH_VERBOSE=False)
    def test_health_head_reports_degraded(self):
        with mock.patch("health.api._database_ok", return_value=(False, "RuntimeError: db down")):
            with self.assertLogs("health", level="ERROR"):
                response = self.client.head("/api/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"")

    @override_settings(HEALTH_VERBOSE=True)
    def test_health_db_down(self):
        with mock.patch("health.api._database_ok", return_value=(False, "RuntimeError: db down")):
            with self.assertLogs("health", level="ERROR"):
                response = self.get()
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["status"], "degraded")
        self.assertEqual(body["db"], "err")
        self.assertIn("RuntimeError", body["details"]["db"])

    @override_settings(HEALTH_VERBOSE=True)
    def test_health_cache_down(self):
        with mock.patch("health.api._cache_ok", return_value=(False, "RuntimeError: cache down")):
            with self.assertLogs("health", level="ERROR"):
                response = self.get()
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["cache"], "err")
        self.assertIn("RuntimeError", body["details"]["cache"])

    @override_settings(HEALTH_VERBOSE=False)
    def test_failure_details_are_hidden_in_production(self):
        with mock.patch("health.api._database_ok", return_value=(False, "OperationalError: secret-host")):
            with self.assertLogs("health", level="ERROR"):
                response = self.get()
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["db"], "err")
        self.assertNotIn("details", body)
        self.assertNotIn("secret-host", response.content.decode())

    def test_health_reports_ok_scheduler(self):
        cache.set(SCHEDULER_HEARTBEAT_KEY, timezone.now().isoformat(), 60)
        body = self.get().json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["scheduler"], "ok")

    def test_health_reports_unknown_scheduler(self):
        cache.delete(SCHEDULER_HEARTBEAT_KEY)
        body = self.get().json()
        self.assertEqual(body["scheduler"], "unknown")

    def test_health_reports_stale_scheduler(self):
        cache.set(SCHEDULER_HEARTBEAT_KEY, (timezone.now() - timedelta(minutes=30)).isoformat(), 60)
        with self.assertLogs("health", level="WARNING"):
            body = self.get().json()
        self.assertTrue(body["scheduler"].startswith("stale"))
        # Diagnostic only — the probe itself stays healthy.
        self.assertEqual(body["status"], "ok")
