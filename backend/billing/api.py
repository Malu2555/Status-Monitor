"""Polar.sh billing endpoints: checkout, customer portal, verified webhook.

HTTP status codes: 200 OK · 400 unknown plan / missing product / no customer ·
401 missing/invalid access token · 403 email not verified · 502 Polar rejected
the request or was unreachable · 503 Polar not configured. Webhook: 200
received · 400 invalid payload/signature · 503 not configured.

The webhook is mounted twice, both to the same receiver:
  POST /api/webhooks/polar   — canonical path configured in the Polar dashboard
  POST /api/billing/webhook  — legacy path, kept so old dashboard configs work
"""

import json
import logging

from django.conf import settings
from django.http import HttpResponse
from ninja import Router
from ninja.errors import HttpError

from accounts.auth import AuthBearer
from audit.services import audit_log
from config.throttling import BillingActionThrottle, PublicAnonThrottle, SessionAuthThrottle

from . import services as billing
from .schemas import BillingSummaryOut, CheckoutIn, CheckoutOut

router = Router(auth=None)
# Mounted at /api/webhooks — keeps the signature scheme's canonical path
# (/api/webhooks/polar) independent of where the billing router lives.
webhooks_router = Router(auth=None)

logger = logging.getLogger("billing")


@router.post(
    "/checkout",
    auth=AuthBearer(),
    response=CheckoutOut,
    throttle=[BillingActionThrottle("20/h")],
    url_name="billing_checkout",
)
def checkout(request, payload: CheckoutIn):
    logger.info("checkout session requested: user=%s plan=%s", request.auth.username, payload.plan)
    audit_log(request, "billing.checkout_requested", user=request.auth, plan=payload.plan)
    if not request.auth.email_verified:
        raise HttpError(403, "Verify your email address before upgrading.")
    try:
        url = billing.create_checkout_session(request.auth, payload.plan)
    except billing.PolarNotConfigured as exc:
        raise HttpError(503, str(exc)) from exc
    except billing.PolarAPIError as exc:
        # Polar answered (or timed out) — a bad product id / wrong-environment
        # token used to escape as an opaque 500. 502 keeps the failure upstream.
        raise HttpError(502, str(exc)) from exc
    except ValueError as exc:
        raise HttpError(400, str(exc)) from exc
    return {"url": url}


@router.post(
    "/portal",
    auth=AuthBearer(),
    response=CheckoutOut,
    throttle=[BillingActionThrottle("20/h")],
    url_name="billing_portal",
)
def portal(request):
    logger.info("billing portal requested: user=%s", request.auth.username)
    audit_log(request, "billing.portal_requested", user=request.auth)
    try:
        url = billing.create_portal_session(request.auth)
    except billing.PolarNotConfigured as exc:
        raise HttpError(503, str(exc)) from exc
    except billing.PolarAPIError as exc:
        raise HttpError(502, str(exc)) from exc
    except ValueError as exc:
        raise HttpError(400, str(exc)) from exc
    return {"url": url}


@router.get(
    "/summary",
    auth=AuthBearer(),
    response=BillingSummaryOut,
    throttle=[SessionAuthThrottle("60/m")],
    url_name="billing_summary",
)
def summary(request):
    return billing.get_plan_summary(request.auth)


def receive_polar_webhook(request) -> HttpResponse:
    """Verify and apply one Polar delivery (Standard Webhooks scheme).

    ``request.body`` is the raw, unparsed payload — Django caches it, so the
    HMAC is always computed over the exact bytes Polar signed (re-serialising a
    dict would change whitespace/key order and break the signature). The
    ``webhook-id`` / ``webhook-timestamp`` / ``webhook-signature`` headers are
    verified *before* the body is parsed, so a tampered payload never reaches
    ``json.loads``; ``webhook-id`` doubles as the idempotency key.
    """
    raw_body = request.body
    delivery_id = request.headers.get("webhook-id", "")
    timestamp = request.headers.get("webhook-timestamp", "")
    has_signature = bool(request.headers.get("webhook-signature", ""))
    if not settings.POLAR_WEBHOOK_SECRET:
        logger.warning("polar webhook: POLAR_WEBHOOK_SECRET is unset — rejecting delivery %s", delivery_id or "-")
        return HttpResponse("Webhook verification is not configured.", status=503)
    try:
        billing.verify_signature(raw_body, request.headers)
    except billing.SignatureError:
        logger.warning(
            "polar webhook: signature verification failed (id=%s ts=%s signature=%s)",
            delivery_id or "-",
            timestamp or "-",
            "present" if has_signature else "missing",
        )
        return HttpResponse("Invalid signature.", status=400)
    except billing.PolarNotConfigured as exc:
        return HttpResponse(str(exc), status=503)
    try:
        event = json.loads(raw_body)
    except (ValueError, TypeError):
        logger.warning("polar webhook: unreadable payload (id=%s)", delivery_id or "-")
        return HttpResponse("Invalid payload.", status=400)
    logger.info("polar webhook: type=%s id=%s", event.get("type"), delivery_id)
    billing.handle_webhook_event(event, delivery_id)
    return HttpResponse("received")


@router.post(
    "/webhook",
    auth=None,
    throttle=[PublicAnonThrottle("30/m")],
    url_name="billing_webhook",
)
def webhook(request):
    """Legacy path: POST /api/billing/webhook."""
    return receive_polar_webhook(request)


@webhooks_router.post(
    "/polar",
    auth=None,
    throttle=[PublicAnonThrottle("30/m")],
    url_name="polar_webhook",
)
def polar_webhook(request):
    """Canonical path configured in Polar: POST /api/webhooks/polar."""
    return receive_polar_webhook(request)
