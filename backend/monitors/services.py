"""Check engine: SSRF-safe fetching, uptime stats, due-check logic."""

import ipaddress
import logging
import re
import socket
import ssl
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlparse

import httpx
from django.conf import settings
from django.db.models import Count, F, Q
from django.db.models.functions import TruncDay
from django.utils import timezone

from core.net import (  # noqa: F401 — re-exported for api/crawling
    pinned_request_parts,
    resolve_pinned_target,
    validate_target_url,
)

from .models import (
    BrokenLink,
    Check,
    DomainRegistration,
    Incident,
    MaintenanceWindow,
    Monitor,
    SslCertificate,
)

logger = logging.getLogger("monitors")


def should_check(monitor: Monitor) -> bool:
    if not monitor.last_checked_at:
        return True
    elapsed = timezone.now() - monitor.last_checked_at
    return elapsed.total_seconds() >= monitor.check_interval_seconds


def record_check_result(
    monitor: Monitor,
    *,
    is_up: bool,
    status_code: int | None = None,
    response_ms: int | None = None,
    error: str = "",
    region: str | None = None,
    detail: dict | None = None,
) -> dict:
    """Persist one probe result, refresh cached state, and enqueue alerts.

    Shared by HTTP/keyword probes and the daily domain/broken-link sweeps so a
    down transition always opens an incident and a recovery always closes it.
    """
    region = region or settings.REGION_NAME
    previous_status = monitor.last_status
    Check.objects.create(
        monitor=monitor,
        is_up=is_up,
        status_code=status_code,
        response_ms=response_ms,
        error=error,
        detail=detail or {},
        region=region,
    )
    monitor.last_status = Monitor.Status.UP if is_up else Monitor.Status.DOWN
    monitor.last_status_code = status_code
    monitor.last_response_ms = response_ms
    monitor.last_checked_at = timezone.now()
    monitor.save(
        update_fields=[
            "last_status",
            "last_status_code",
            "last_response_ms",
            "last_checked_at",
            "updated_at",
        ]
    )
    logger.info(
        "check: monitor=%s name=%s ok=%s code=%s ms=%s error=%s",
        monitor.pk,
        monitor.name,
        is_up,
        status_code,
        response_ms,
        error[:80],
    )
    now = timezone.now()
    if previous_status != monitor.last_status:
        # Track outage windows: open on down transition, close on recovery.
        if monitor.last_status == Monitor.Status.DOWN:
            Incident.objects.create(monitor=monitor, started_at=now, last_status_code=status_code)
        else:
            Incident.objects.filter(monitor=monitor, ended_at=None).update(ended_at=now)
        if (
            monitor.last_status == Monitor.Status.DOWN
            and MaintenanceWindow.objects.filter(monitor=monitor, starts_at__lte=now, ends_at__gte=now).exists()
        ):
            logger.info("check: monitor=%s down during maintenance — alert suppressed", monitor.pk)
        else:
            from notifications.services import enqueue_state_transition

            enqueue_state_transition(
                monitor,
                previous_status,
                monitor.last_status,
                {"status_code": status_code, "response_ms": response_ms, "error": error},
            )
    elif not is_up:
        # Still down (no status change): keep the open incident current.
        Incident.objects.filter(monitor=monitor, ended_at=None).update(
            checks_down=F("checks_down") + 1, last_status_code=status_code
        )
    return {
        "is_up": is_up,
        "status_code": status_code,
        "response_ms": response_ms,
        "error": error,
        "detail": detail or {},
    }


def run_check(monitor: Monitor, region: str | None = None) -> dict:
    """Probe one HTTP or keyword monitor and persist the result.

    Redirects are followed manually (max CHECK_MAX_REDIRECTS) with full SSRF
    re-validation on every hop, and each hop is pinned to its validated address
    so DNS rebinding cannot redirect the probe into private space. ``region``
    stamps the probe so multiple runners can report independently.
    """
    region = region or settings.REGION_NAME
    started = time.monotonic()
    status_code = None
    is_up = False
    error = ""
    detail: dict = {}
    response = None
    try:
        with httpx.Client(timeout=settings.CHECK_TIMEOUT_SECONDS, follow_redirects=False) as client:
            current = monitor.url
            for _ in range(settings.CHECK_MAX_REDIRECTS + 1):
                target = resolve_pinned_target(current)
                current = target.url
                pinned_url, request_headers, extensions = pinned_request_parts(
                    target, {"User-Agent": "StatusMonitor/1.0", "Accept": "*/*"}
                )
                response = client.get(pinned_url, headers=request_headers, extensions=extensions)
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if location:
                        current = urljoin(current, location)
                        continue
                status_code = response.status_code
                break
        is_up = status_code is not None and 200 <= status_code < 400
        if status_code is not None and not is_up:
            error = f"HTTP {status_code}"
        if is_up and monitor.kind == "keyword":
            is_up, error, detail = _assert_keyword(monitor, response)
    except (httpx.HTTPError, ValueError, OSError) as exc:
        # Timeouts + TLS/DNS failures (httpx/OSError) and SSRF rejections (ValueError).
        error = str(exc)[:400]
        is_up = False

    response_ms = int((time.monotonic() - started) * 1000)
    return record_check_result(
        monitor,
        is_up=is_up,
        status_code=status_code,
        response_ms=response_ms,
        error=error,
        region=region,
        detail=detail,
    )


def _assert_keyword(monitor: Monitor, response) -> tuple[bool, str, dict]:
    """Evaluate a keyword/content assertion against the fetched page."""
    config = monitor.config or {}
    phrase = str(config.get("keyword", "")).strip()
    match = str(config.get("match", "contains")).lower()
    if match not in ("contains", "not_contains"):
        match = "contains"
    case_sensitive = bool(config.get("case_sensitive", False))
    text = getattr(response, "text", "") or ""
    text = text[: settings.CHECK_MAX_BODY_BYTES]
    detail = {
        "keyword": phrase[:200],
        "match": match,
        "found": False,
        "body_bytes": len(text),
    }
    if not phrase:
        return False, "Keyword is not configured.", detail
    haystack = text if case_sensitive else text.casefold()
    needle = phrase if case_sensitive else phrase.casefold()
    found = needle in haystack
    detail["found"] = found
    if match == "contains" and not found:
        return False, f"Keyword not found: {phrase[:100]}", detail
    if match == "not_contains" and found:
        return False, f"Unexpected keyword present: {phrase[:100]}", detail
    return True, "", detail


def uptime_stats(monitor: Monitor, hours: int = 24) -> dict:
    """Percentages + per-hour buckets for the last ``hours``."""
    cutoff = timezone.now() - timedelta(hours=hours)
    checks = list(Check.objects.filter(monitor=monitor, checked_at__gte=cutoff).order_by("checked_at"))
    total = len(checks)
    up_count = sum(1 for check in checks if check.is_up)

    buckets: dict = {}
    for check in checks:
        key = timezone.localtime(check.checked_at).replace(minute=0, second=0, microsecond=0)
        info = buckets.setdefault(key, {"up": 0, "samples": 0})
        info["samples"] += 1
        if check.is_up:
            info["up"] += 1

    series = []
    if buckets:
        cursor = min(buckets)
        end = max(buckets)
        while cursor <= end:
            info = buckets.get(cursor, {"up": 0, "samples": 0})
            ratio = round(info["up"] / info["samples"], 3) if info["samples"] else 0.0
            series.append({"bucket": cursor.isoformat(), "up_ratio": ratio, "samples": info["samples"]})
            cursor += timedelta(hours=1)

    return {
        "uptime_percent": round(up_count / total * 100, 2) if total else None,
        "total_checks": total,
        "up_checks": up_count,
        "series": series,
    }


def bulk_uptime(monitor_ids: list[int], hours: int = 24) -> dict:
    """{monitor_id: uptime_percent} over the last ``hours`` in one query."""
    if not monitor_ids:
        return {}
    cutoff = timezone.now() - timedelta(hours=hours)
    rows = (
        Check.objects.filter(monitor_id__in=monitor_ids, checked_at__gte=cutoff)
        .values("monitor_id")
        .annotate(total=Count("id"), up=Count("id", filter=Q(is_up=True)))
    )
    return {row["monitor_id"]: (round(row["up"] / row["total"] * 100, 2) if row["total"] else None) for row in rows}


def bulk_uptime_series(monitor_ids: list[int], hours: int = 720) -> dict:
    """{monitor_id: [{bucket, up_ratio, samples}]} — daily buckets, one query.

    Powers the 30-day history strip on public status pages without loading raw
    checks into Python: the aggregation happens in the database.
    """
    if not monitor_ids:
        return {}
    cutoff = timezone.now() - timedelta(hours=hours)
    rows = (
        Check.objects.filter(monitor_id__in=monitor_ids, checked_at__gte=cutoff)
        .annotate(day=TruncDay("checked_at"))
        .values("monitor_id", "day")
        .annotate(total=Count("id"), up=Count("id", filter=Q(is_up=True)))
        .order_by("monitor_id", "day")
    )
    series: dict = {}
    for row in rows:
        series.setdefault(row["monitor_id"], []).append(
            {
                "bucket": row["day"].isoformat(),
                "up_ratio": round(row["up"] / row["total"], 3) if row["total"] else 0.0,
                "samples": row["total"],
            }
        )
    return series


def overall_status(monitors: list[Monitor]) -> str:
    """Page-level health derived from the monitors a public page publishes.

    ``down`` = at least one monitor is down; ``unknown`` = no monitors or all
    still awaiting their first checks; ``degraded`` = no downs but at least one
    monitor pending; ``up`` = every published monitor is up.
    """
    statuses = [monitor.last_status for monitor in monitors]
    if "down" in statuses:
        return "down"
    if not statuses or all(status != Monitor.Status.UP for status in statuses):
        return "unknown"
    if any(status != Monitor.Status.UP for status in statuses):
        return "degraded"
    return "up"


def active_incidents(monitors: list[Monitor], limit: int = 5) -> list[Incident]:
    """Ongoing incidents across ``monitors``, newest first."""
    if not monitors:
        return []
    return list(
        Incident.objects.filter(monitor__in=monitors, ended_at=None)
        .select_related("monitor")
        .order_by("-started_at")[:limit]
    )


def past_incidents(monitors: list[Monitor], limit: int = 5) -> list[Incident]:
    """Most recently resolved incidents across ``monitors``."""
    if not monitors:
        return []
    return list(
        Incident.objects.filter(monitor__in=monitors, ended_at__isnull=False)
        .select_related("monitor")
        .order_by("-started_at")[:limit]
    )


def active_maintenance(monitors: list[Monitor]) -> list[MaintenanceWindow]:
    """Maintenance windows covering ``monitors`` right now, soonest end first."""
    if not monitors:
        return []
    now = timezone.now()
    return list(
        MaintenanceWindow.objects.filter(monitor__in=monitors, starts_at__lte=now, ends_at__gte=now)
        .select_related("monitor")
        .order_by("ends_at")
    )


def uptime_buckets(monitor: Monitor, hours: int = 24, bucket_hours: int = 1) -> list[dict]:
    """Contiguous per-bucket uptime + latency series for the detail-page graph.

    One entry per ``bucket_hours`` block across the whole ``hours`` window, so
    the frontend can render a bar per bucket (green healthy / amber degraded /
    red down / neutral when no checks ran). ``response_avg_ms`` is the mean
    latency of up (and down) checks that reported a timing.
    """
    hours = max(1, min(hours, 720))
    bucket_hours = max(1, min(bucket_hours, hours))
    now = timezone.now().replace(minute=0, second=0, microsecond=0)
    if bucket_hours > 1:
        now = now.replace(hour=(now.hour // bucket_hours) * bucket_hours)
    span = timedelta(hours=bucket_hours * max(1, hours // bucket_hours))
    start = now - span

    agg: dict = {}
    checks = Check.objects.filter(monitor=monitor, checked_at__gte=start).only("checked_at", "is_up", "response_ms")
    for check in checks:
        bucket = check.checked_at.replace(minute=0, second=0, microsecond=0)
        if bucket_hours > 1:
            bucket = bucket.replace(hour=(bucket.hour // bucket_hours) * bucket_hours)
        entry = agg.setdefault(bucket, {"up": 0, "samples": 0, "ms_sum": 0, "ms_n": 0})
        entry["samples"] += 1
        if check.is_up:
            entry["up"] += 1
        if check.response_ms is not None:
            entry["ms_sum"] += check.response_ms
            entry["ms_n"] += 1

    series: list[dict] = []
    cursor = start
    while cursor <= now:
        entry = agg.get(cursor)
        samples = entry["samples"] if entry else 0
        series.append(
            {
                "bucket": cursor.isoformat(),
                "up_ratio": round(entry["up"] / samples, 3) if entry and samples else 0.0,
                "response_avg_ms": (round(entry["ms_sum"] / entry["ms_n"]) if entry and entry["ms_n"] else None),
                "samples": samples,
            }
        )
        cursor += timedelta(hours=bucket_hours)
    return series


# --------------------------------------------------------------------------
# Domain expiry monitoring (RDAP — no API key, no extra dependency)
# --------------------------------------------------------------------------
def normalize_domain(value: str) -> str:
    """Validate/normalize a domain name (IDN → punycode)."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("A domain name is required.")
    if "://" in raw:
        host = urlparse(raw).hostname or ""
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0]
    host = host.strip(".").lower()
    if not host or "." not in host:
        raise ValueError("Enter a full domain name, e.g. example.com.")
    if any(ch.isspace() for ch in host):
        raise ValueError("The domain name cannot contain spaces.")
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("That domain name is not valid.") from exc
    if len(ascii_host) > 253 or not re.fullmatch(r"[a-z0-9.-]+", ascii_host):
        raise ValueError("That domain name is not valid.")
    labels = ascii_host.split(".")
    if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-") for label in labels):
        raise ValueError("That domain name is not valid.")
    try:
        ipaddress.ip_address(ascii_host)
    except ValueError:
        pass
    else:
        raise ValueError("Enter a domain name, not an IP address.")
    return ascii_host


def domain_alert_level(days: int | None) -> str:
    if days is None:
        return ""
    if days <= settings.DOMAIN_CRITICAL_DAYS:
        return "critical"
    if days <= settings.DOMAIN_WARN_DAYS:
        return "warn"
    return ""


def _rdap_datetime(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _rdap_registrar(payload: dict) -> str:
    for entity in payload.get("entities") or []:
        if "registrar" not in (entity.get("roles") or []):
            continue
        vcard = entity.get("vcardArray")
        if isinstance(vcard, list) and len(vcard) > 1:
            for item in vcard[1]:
                if isinstance(item, list) and item and item[0] == "fn" and len(item) > 3:
                    return str(item[3])[:255]
        if entity.get("handle"):
            return str(entity["handle"])[:255]
    return ""


def check_domain(monitor: Monitor) -> dict:
    """Look up a domain's registration expiry via RDAP and persist it."""
    domain = normalize_domain((monitor.config or {}).get("domain") or monitor.url)
    expires_at = None
    days_remaining = None
    registrar = ""
    error = ""
    try:
        with httpx.Client(
            timeout=settings.CHECK_TIMEOUT_SECONDS,
            follow_redirects=True,
            headers={
                "User-Agent": "StatusMonitor/1.0",
                "Accept": "application/rdap+json, application/json",
            },
        ) as client:
            response = client.get(f"https://rdap.org/domain/{domain}")
            response.raise_for_status()
            payload = response.json()
        for event in payload.get("events") or []:
            action = str(event.get("eventAction", "")).lower()
            if action in ("expiration", "expiry", "registration expiration"):
                expires_at = _rdap_datetime(event.get("eventDate"))
                if expires_at is not None:
                    break
        registrar = _rdap_registrar(payload)
        if expires_at is None:
            error = "RDAP response did not include an expiration date."
        else:
            days_remaining = (expires_at - datetime.now(UTC)).days
    except (httpx.HTTPError, ValueError, OSError, AttributeError) as exc:
        error = str(exc)[:400]

    previous = getattr(monitor, "domain", None)
    if expires_at is None and previous is not None:
        expires_at = previous.expires_at
        days_remaining = previous.days_remaining
    if days_remaining is None:
        status = "unknown"
    elif days_remaining < 0:
        status = "expired"
    elif days_remaining <= settings.DOMAIN_CRITICAL_DAYS:
        status = "critical"
    elif days_remaining <= settings.DOMAIN_WARN_DAYS:
        status = "expiring"
    else:
        status = "ok"
    record, _ = DomainRegistration.objects.update_or_create(
        monitor=monitor,
        defaults={
            "domain": domain,
            "expires_at": expires_at,
            "days_remaining": days_remaining,
            "registrar": registrar,
            "status": status,
            "error": error,
        },
    )
    return {
        "domain": domain,
        "expires_at": expires_at,
        "days_remaining": days_remaining,
        "registrar": registrar,
        "status": status,
        "error": error,
        "alert_level": record.alert_level,
    }


def record_domain_result(monitor: Monitor, result: dict, region: str | None = None) -> dict:
    """Record a domain sweep as a check; only an expired domain is 'down'."""
    days = result.get("days_remaining")
    is_up = days is None or days >= 0
    return record_check_result(
        monitor,
        is_up=is_up,
        status_code=None,
        response_ms=None,
        error=result.get("error", ""),
        region=region,
        detail={
            "domain": result.get("domain", ""),
            "days_remaining": days,
            "registrar": result.get("registrar", ""),
        },
    )


# --------------------------------------------------------------------------
# TLS certificate expiry monitoring
# --------------------------------------------------------------------------
def _require_https(url: str) -> None:
    if urlparse(url).scheme != "https":
        raise ValueError("TLS checks require an https:// URL.")


def _cert_name(name) -> str:
    if not name or not isinstance(name, (tuple, list)):
        return ""
    values = [value for rdn in name for key, value in rdn if key == "commonName"]
    return ", ".join(values)


def _cert_time(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(value), tz=UTC)
    except (ValueError, TypeError):
        return None


def check_ssl(monitor: Monitor) -> dict:
    """Fetch the TLS certificate for an https monitor and persist its expiry.

    The URL is validated and resolved once, then the socket connects to the
    pinned address while SNI/certificate validation stays on the hostname — so
    a rebinding DNS answer cannot point the TLS probe at private space.
    """
    _require_https(monitor.url)
    target = resolve_pinned_target(monitor.url)
    subject = issuer = ""
    not_before = not_after = None
    days_remaining = None
    error = ""
    try:
        context = ssl.create_default_context()
        with socket.create_connection((target.ip, target.port), timeout=settings.CHECK_TIMEOUT_SECONDS) as raw:
            with context.wrap_socket(raw, server_hostname=target.host) as tls:
                cert = tls.getpeercert() or {}
        subject = _cert_name(cert.get("subject"))
        issuer = _cert_name(cert.get("issuer"))
        not_before = _cert_time(cert.get("notBefore"))
        not_after = _cert_time(cert.get("notAfter"))
        if not_after is not None:
            days_remaining = (not_after - datetime.now(UTC)).days
    except (ssl.SSLError, OSError, ValueError) as exc:
        error = str(exc)[:400]

    record, _ = SslCertificate.objects.update_or_create(
        monitor=monitor,
        defaults={
            "subject": subject,
            "issuer": issuer,
            "not_before": not_before,
            "not_after": not_after,
            "days_remaining": days_remaining,
            "error": error,
        },
    )
    return {
        "subject": subject,
        "issuer": issuer,
        "not_before": not_before,
        "not_after": not_after,
        "days_remaining": days_remaining,
        "error": error,
        "alert_level": record.alert_level,
    }


def regional_statuses(monitor: Monitor, hours: int = 24) -> list[dict]:
    """Latest probe per region plus uptime over ``hours`` (multi-region view)."""
    cutoff = timezone.now() - timedelta(hours=hours)
    checks = Check.objects.filter(monitor=monitor, checked_at__gte=cutoff).order_by("region", "-checked_at")
    per_region: dict[str, dict] = {}
    for check in checks:
        entry = per_region.setdefault(check.region, {"total": 0, "up": 0, "latest": check})
        entry["total"] += 1
        if check.is_up:
            entry["up"] += 1
    result = []
    for region, entry in sorted(per_region.items()):
        latest = entry["latest"]
        result.append(
            {
                "region": region,
                "last_status": "up" if latest.is_up else "down",
                "last_checked_at": latest.checked_at,
                "last_response_ms": latest.response_ms,
                "uptime_percent": (round(entry["up"] / entry["total"] * 100, 2) if entry["total"] else None),
            }
        )
    return result


# --------------------------------------------------------------------------
# Heartbeat (cron-job) monitors
# --------------------------------------------------------------------------
def record_heartbeat_ping(monitor: Monitor) -> dict:
    """Record an inbound ping; flip a down monitor back to up."""
    now = timezone.now()
    previous = monitor.last_status
    monitor.last_ping_at = now
    monitor.last_checked_at = now
    monitor.last_status = Monitor.Status.UP
    monitor.save(update_fields=["last_ping_at", "last_checked_at", "last_status", "updated_at"])
    Check.objects.create(monitor=monitor, is_up=True, error="heartbeat", region=settings.REGION_NAME)
    if previous == Monitor.Status.DOWN:
        Incident.objects.filter(monitor=monitor, ended_at=None).update(ended_at=now)
        from notifications.services import enqueue_state_transition

        enqueue_state_transition(monitor, previous, Monitor.Status.UP, {"error": "heartbeat resumed"})
        logger.info("heartbeat resumed: monitor=%s", monitor.pk)
    return {"is_up": True, "status_code": None, "response_ms": None, "error": "heartbeat"}


def evaluate_heartbeat(monitor: Monitor) -> dict:
    """Mark a heartbeat monitor down when no ping arrived within interval+grace."""
    now = timezone.now()
    last = monitor.last_ping_at or monitor.created_at
    deadline = last + timedelta(seconds=monitor.check_interval_seconds + monitor.heartbeat_grace_seconds)
    if now <= deadline:
        return {"is_up": True, "status_code": None, "response_ms": None, "error": "heartbeat ok"}

    if monitor.last_status != Monitor.Status.DOWN:
        previous = monitor.last_status
        monitor.last_status = Monitor.Status.DOWN
        monitor.last_checked_at = now
        monitor.save(update_fields=["last_status", "last_checked_at", "updated_at"])
        Check.objects.create(monitor=monitor, is_up=False, error="heartbeat missed", region=settings.REGION_NAME)
        Incident.objects.create(monitor=monitor, started_at=now)
        suppressed = MaintenanceWindow.objects.filter(monitor=monitor, starts_at__lte=now, ends_at__gte=now).exists()
        if not suppressed:
            from notifications.services import enqueue_state_transition

            enqueue_state_transition(monitor, previous, Monitor.Status.DOWN, {"error": "heartbeat missed"})
        logger.warning("heartbeat missed: monitor=%s", monitor.pk)
    return {"is_up": False, "status_code": None, "response_ms": None, "error": "heartbeat missed"}


# --------------------------------------------------------------------------
# Incident postmortem drafts (deterministic — no external AI dependency)
# --------------------------------------------------------------------------
def draft_postmortem(incident: Incident) -> str:
    """Build a customer-facing postmortem draft from the incident timeline."""
    monitor = incident.monitor
    ended = incident.ended_at or timezone.now()
    minutes = max(1, int((ended - incident.started_at).total_seconds() // 60))
    lines = [
        f"## Incident summary — {monitor.name}",
        "",
        f"Status: {'resolved' if incident.ended_at else 'ongoing'}",
        f"Started: {incident.started_at:%Y-%m-%d %H:%M} UTC",
        f"Resolved: {incident.ended_at:%Y-%m-%d %H:%M} UTC" if incident.ended_at else "Resolved: —",
        f"Duration: ~{minutes} minute(s)",
        f"Failed checks: {incident.checks_down}",
    ]
    if incident.last_status_code:
        lines.append(f"Last HTTP status: {incident.last_status_code}")
    lines += [
        "",
        "### What happened",
        f"{monitor.name} ({monitor.url}) stopped responding as expected and our monitor "
        f"recorded {incident.checks_down} consecutive failed check(s).",
        "",
        "### Impact",
        f"Availability of {monitor.name} was affected for approximately {minutes} minute(s).",
        "",
        "### Next steps",
        "- Confirm the service is fully healthy (see the live status above).",
        "- Add a follow-up note here with the root cause and prevention.",
    ]
    return "\n".join(lines)


def overview(user) -> dict:
    """One-shot aggregate for the dashboard overview page.

    Batches uptime (bulk), SSL expiry and open-broken-link counts so the page
    is served in a single request (no per-monitor N+1).
    """
    monitors = list(Monitor.objects.filter(owner=user))
    ids = [m.pk for m in monitors]
    uptime_24 = bulk_uptime(ids, hours=24)
    uptime_7 = bulk_uptime(ids, hours=168)

    if ids:
        cutoff = timezone.now() - timedelta(hours=24)
        agg = Check.objects.filter(monitor_id__in=ids, checked_at__gte=cutoff).aggregate(
            total=Count("id"), up=Count("id", filter=Q(is_up=True))
        )
    else:
        agg = {"total": 0, "up": 0}
    overall = round(agg["up"] / agg["total"] * 100, 2) if agg["total"] else None

    ssl_map = {
        row["monitor_id"]: row["days_remaining"]
        for row in SslCertificate.objects.filter(monitor_id__in=ids).values("monitor_id", "days_remaining")
    }
    broken_map = {
        row["monitor_id"]: row["count"]
        for row in BrokenLink.objects.filter(monitor_id__in=ids, resolved_at__isnull=True)
        .values("monitor_id")
        .annotate(count=Count("id"))
    }

    now = timezone.now()
    checks = []
    for m in monitors:
        cron_late = None
        if m.kind == "heartbeat":
            last = m.last_ping_at or m.created_at
            deadline = last + timedelta(seconds=m.check_interval_seconds + m.heartbeat_grace_seconds)
            cron_late = now > deadline
        checks.append(
            {
                "id": m.pk,
                "name": m.name,
                "kind": m.kind,
                "last_status": m.last_status,
                "uptime_24h": uptime_24.get(m.pk),
                "uptime_7d": uptime_7.get(m.pk),
                "last_checked_at": m.last_checked_at,
                "ssl_days_remaining": ssl_map.get(m.pk) if m.kind in ("http", "keyword") else None,
                "broken_links": broken_map.get(m.pk, 0) if m.kind == "broken_links" else None,
                "cron_late": cron_late,
            }
        )

    up = sum(1 for m in monitors if m.last_status == Monitor.Status.UP)
    down = sum(1 for m in monitors if m.last_status == Monitor.Status.DOWN)
    return {
        "monitors_total": len(monitors),
        "monitors_up": up,
        "monitors_down": down,
        "monitors_unknown": len(monitors) - up - down,
        "overall_uptime_24h": overall,
        "checks": checks,
    }
