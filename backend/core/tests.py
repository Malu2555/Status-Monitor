"""SSRF guard tests: validation, one-shot resolution and connection pinning."""

import socket
from unittest.mock import patch

import httpx
from django.test import SimpleTestCase, override_settings

from core import mailer
from core.net import PinnedTarget, pinned_request_parts, resolve_pinned_target, validate_target_url

PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"


def _infos(*addresses, family=socket.AF_INET):
    return [(family, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses]


class ValidateTargetUrlTests(SimpleTestCase):
    def test_rejects_non_http_and_private_targets(self):
        with self.assertRaises(ValueError):
            validate_target_url("ftp://example.com/file")
        with patch("core.net.socket.getaddrinfo", return_value=_infos("127.0.0.1")):
            with self.assertRaises(ValueError):
                validate_target_url("http://internal.example.com/")
        with patch("core.net.socket.getaddrinfo", return_value=_infos("169.254.169.254")):
            with self.assertRaises(ValueError):
                validate_target_url("http://metadata.example.com/")

    def test_accepts_public_targets(self):
        with patch("core.net.socket.getaddrinfo", return_value=_infos(PUBLIC_V4)):
            self.assertEqual(validate_target_url("https://example.com/path"), "https://example.com/path")


class PinnedTargetTests(SimpleTestCase):
    def test_resolves_once_and_prefers_ipv4(self):
        with patch(
            "core.net.socket.getaddrinfo",
            side_effect=[
                _infos(PUBLIC_V4),
                [
                    *[(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (PUBLIC_V6, 0, 0, 0))],
                    *_infos(PUBLIC_V4),
                ],
            ],
        ):
            target = resolve_pinned_target("https://example.com/path?q=1")
        self.assertEqual(target.ip, PUBLIC_V4)
        self.assertEqual(target.host, "example.com")
        self.assertEqual(target.port, 443)
        self.assertTrue(target.https)
        self.assertEqual(target.host_header(), "example.com")

    def test_host_header_keeps_non_default_port(self):
        with patch("core.net.socket.getaddrinfo", return_value=_infos(PUBLIC_V4)):
            target = resolve_pinned_target("http://example.com:8080/")
        self.assertEqual(target.port, 8080)
        self.assertEqual(target.host_header(), "example.com:8080")

    def test_request_parts_pin_ip_and_keep_sni(self):
        target = PinnedTarget(
            url="https://example.com/page",
            host="example.com",
            port=443,
            ip=PUBLIC_V4,
            family=socket.AF_INET,
            https=True,
        )
        url, headers, extensions = pinned_request_parts(target, {"User-Agent": "test"})
        self.assertEqual(httpx.URL(url).host, PUBLIC_V4)
        self.assertEqual(httpx.URL(url).path, "/page")
        self.assertEqual(headers["Host"], "example.com")
        self.assertEqual(headers["User-Agent"], "test")
        self.assertEqual(extensions["sni_hostname"], "example.com")

    def test_request_parts_bracket_ipv6_and_skip_sni_for_http(self):
        target = PinnedTarget(
            url="http://example.com/",
            host="example.com",
            port=80,
            ip=PUBLIC_V6,
            family=socket.AF_INET6,
            https=False,
        )
        url, headers, extensions = pinned_request_parts(target)
        self.assertIn(f"[{PUBLIC_V6}]", url)
        self.assertEqual(httpx.URL(url).host, PUBLIC_V6)
        self.assertEqual(headers["Host"], "example.com")
        self.assertEqual(extensions, {})

    def test_private_target_never_resolves(self):
        with patch("core.net.socket.getaddrinfo", return_value=_infos("10.0.0.5")):
            with self.assertRaises(ValueError):
                resolve_pinned_target("https://rebind.example.com/")


@override_settings(
    BREVO_API_KEY="xkeysib-test",
    DEFAULT_FROM_EMAIL="Status Monitor <alerts@example.com>",
    EMAIL_TIMEOUT=20,
)
class BrevoMailerTests(SimpleTestCase):
    def test_sends_via_brevo_api(self):
        with patch("core.mailer.httpx.post") as post:
            mailer.send("Subject", "Body", ["user@example.com"])
        url = post.call_args.args[0]
        kwargs = post.call_args.kwargs
        self.assertEqual(url, mailer.BREVO_API_URL)
        self.assertEqual(kwargs["headers"]["api-key"], "xkeysib-test")
        payload = kwargs["json"]
        self.assertEqual(payload["sender"], {"name": "Status Monitor", "email": "alerts@example.com"})
        self.assertEqual(payload["to"], [{"email": "user@example.com"}])
        self.assertEqual(payload["subject"], "Subject")
        self.assertEqual(payload["textContent"], "Body")
        self.assertEqual(kwargs["timeout"], 20)

    @override_settings(BREVO_API_KEY="")
    def test_falls_back_to_smtp_without_key(self):
        with patch("core.mailer.send_mail") as smtp:
            mailer.send("Subject", "Body", ["user@example.com"])
        smtp.assert_called_once()
        self.assertEqual(smtp.call_args.args[3], ["user@example.com"])
