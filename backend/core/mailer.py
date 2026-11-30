"""Email delivery: Brevo's HTTPS API when configured, Django SMTP otherwise.

SMTP relaying from PaaS hosts (Render and friends) stalls unpredictably — the
HTTPS API on port 443 avoids SMTP egress entirely. Set ``BREVO_API_KEY`` (the
xkeysib- key from Brevo's "SMTP & API" page) to use it; without it the app
falls back to Django's SMTP backend using the ``EMAIL_*`` settings.
"""

import logging
from email.utils import parseaddr

import httpx
from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger("core")

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"


def _sender() -> dict:
    """``DEFAULT_FROM_EMAIL`` → Brevo's {"name", "email"} sender object."""
    name, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
    sender = {"email": address or settings.DEFAULT_FROM_EMAIL}
    if name:
        sender["name"] = name
    return sender


def send(subject: str, message: str, recipient_list: list[str]) -> None:
    """Deliver one plain-text email; raises on failure so callers can log/retry."""
    key = getattr(settings, "BREVO_API_KEY", "")
    if not key:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            recipient_list,
            fail_silently=False,
        )
        return
    response = httpx.post(
        BREVO_API_URL,
        headers={
            "api-key": key,
            "accept": "application/json",
            "content-type": "application/json",
        },
        json={
            "sender": _sender(),
            "to": [{"email": address} for address in recipient_list],
            "subject": subject,
            "textContent": message,
        },
        timeout=settings.EMAIL_TIMEOUT or 20,
    )
    response.raise_for_status()
    logger.info("brevo email sent: recipients=%d subject=%s", len(recipient_list), subject[:80])
