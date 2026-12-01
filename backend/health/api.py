"""GET/HEAD /api/health — unauthenticated liveness probe for orchestrators.

Runs a DB query (SELECT 1) and a cache set/get round-trip, returning 200 with
a JSON body when everything is fine or 503 naming the failing component.
Auth and throttling are bypassed so load balancers and k8s probes can hit it
freely — this is intentionally separate from the public status feed.
"""

import json
import logging
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.cache import caches
from django.db import connection
from django.http import HttpResponse
from ninja import Router

from core.telemetry import SCHEDULER_HEARTBEAT_KEY

logger = logging.getLogger("health")

router = Router(auth=None)

#: A pass older than this (interval 60s + slack) means the loop is not running.
SCHEDULER_STALE_AFTER = timedelta(minutes=5)


def _first_error_line(exc: Exception) -> str:
    lines = str(exc).splitlines() or [""]
    return lines[0][:120]


def _database_ok() -> tuple[bool, str]:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return True, "ok"
    except Exception as exc:  # DatabaseError / OperationalError / InterfaceError …
        return False, f"{type(exc).__name__}: {_first_error_line(exc)}"


def _cache_ok() -> tuple[bool, str]:
    try:
        cache = caches["default"]
        cache.set("__health__", "ok", timeout=10)
        if cache.get("__health__") != "ok":
            return False, "round-trip mismatch"
        return True, "ok"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {_first_error_line(exc)}"


def _scheduler_state() -> str:
    """Age of the scheduler's last pass — diagnostic, never fails the probe.

    A stale value means the background loop died; the container either restarts
    it (watchdog) or the instance should be recycled. Reporting it here keeps
    the failure visible in the health payload and the logs.
    """
    try:
        last = caches["default"].get(SCHEDULER_HEARTBEAT_KEY)
    except Exception:
        return "unknown"
    if not last:
        return "unknown"
    try:
        last_at = datetime.fromisoformat(str(last))
    except (TypeError, ValueError):
        return "unknown"
    age = datetime.now(UTC) - last_at
    if age <= SCHEDULER_STALE_AFTER:
        return "ok"
    minutes = int(age.total_seconds() // 60)
    logger.warning("scheduler heartbeat is stale: last pass %s minute(s) ago", minutes)
    return f"stale {minutes}m"


# HEAD is registered alongside GET so HEAD-only probes (UptimeRobot, some load
# balancers) get the same 200/503 instead of the 405 ninja returns for an
# unregistered verb. Gunicorn strips the body from HEAD responses.
@router.api_operation(["GET", "HEAD"], "/health", auth=None, throttle=[], url_name="health")
def health(request):
    db_ok, db_detail = _database_ok()
    cache_ok, cache_detail = _cache_ok()
    healthy = db_ok and cache_ok
    body: dict = {
        "db": "ok" if db_ok else "err",
        "cache": "ok" if cache_ok else "err",
        "scheduler": _scheduler_state(),
        "status": "ok" if healthy else "degraded",
        "ts": datetime.now(UTC).isoformat(),
    }
    if not healthy:
        # Never leak driver/host details to anonymous callers; logs keep them.
        if settings.HEALTH_VERBOSE:
            body["details"] = {
                "db": "ok" if db_ok else db_detail,
                "cache": "ok" if cache_ok else cache_detail,
            }
        logger.error(
            "health probe degraded: db=%s cache=%s db-detail=%s cache-detail=%s",
            db_ok,
            cache_ok,
            db_detail,
            cache_detail,
        )
        return HttpResponse(json.dumps(body), status=503, content_type="application/json")
    logger.info("health probe ok")
    return HttpResponse(json.dumps(body), status=200, content_type="application/json")
