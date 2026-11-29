"""Cron entrypoint: check every monitor whose interval has elapsed.

Probes are I/O-bound, so they run concurrently: a slow or timing-out target can
no longer stretch one pass past the cron minute. Each worker thread owns its own
Django connection, which is closed when that probe finishes.

Schedule this every minute via cron (Linux) or Task Scheduler (Windows) — see
scripts/run_checks_scheduled.ps1 and scripts/crontab.example.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed

from django.core.management.base import BaseCommand
from django.db import connections

from monitors.models import Monitor
from monitors.services import evaluate_heartbeat, run_check, should_check

DEFAULT_WORKERS = 8
MAX_WORKERS = 32


class Command(BaseCommand):
    help = "Run all due monitor checks (schedule every minute)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Check every active monitor regardless of its interval.",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=None,
            help=f"Concurrent probes (1-{MAX_WORKERS}; default {DEFAULT_WORKERS}, or 1 on SQLite).",
        )

    def _probe(self, monitor: Monitor):
        """Probe one monitor inside a worker thread (its own DB connection)."""
        try:
            if monitor.kind == "heartbeat":
                return monitor, evaluate_heartbeat(monitor)
            return monitor, run_check(monitor)
        finally:
            connections.close_all()

    def _run_inline(self, monitors: list[Monitor]) -> list:
        """Sequential probes on the caller's connection (SQLite single writer)."""
        results = []
        for monitor in monitors:
            try:
                if monitor.kind == "heartbeat":
                    results.append((monitor, evaluate_heartbeat(monitor)))
                else:
                    results.append((monitor, run_check(monitor)))
            except Exception as exc:  # one bad probe must not abort the pass
                self.stderr.write(f"check failed: {exc}")
        return results

    def _run_parallel(self, monitors: list[Monitor], workers: int) -> list:
        results = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="probe") as pool:
            futures = [pool.submit(self._probe, monitor) for monitor in monitors]
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:  # one bad probe must not abort the pass
                    self.stderr.write(f"check failed: {exc}")
        return results

    @staticmethod
    def _default_workers() -> int:
        """SQLite allows a single writer — serialize there; Postgres runs parallel."""
        from django.db import connection

        return 1 if connection.vendor == "sqlite" else DEFAULT_WORKERS

    def handle(self, *args, **options):
        monitors = list(Monitor.objects.filter(is_active=True))
        # Domain-expiry and broken-link monitors run from their own daily
        # commands (RDAP sweeps and crawls are far too heavy for every minute).
        monitors = [monitor for monitor in monitors if monitor.kind not in ("domain", "broken_links")]
        if not options["force"]:
            # Heartbeat monitors are always evaluated (they compare ping age),
            # HTTP/keyword monitors only when their own interval has elapsed.
            monitors = [monitor for monitor in monitors if monitor.kind == "heartbeat" or should_check(monitor)]

        workers = options.get("workers") or self._default_workers()
        workers = max(1, min(int(workers), MAX_WORKERS))
        results = self._run_inline(monitors) if workers == 1 else self._run_parallel(monitors, workers)

        for monitor, result in sorted(results, key=lambda item: item[0].name.lower()):
            status = "up" if result["is_up"] else "down"
            detail = result["status_code"] or result["error"] or "unknown"
            self.stdout.write(f"{monitor.name}: {status} ({detail}, {result['response_ms']}ms)")

        self.stdout.write(self.style.SUCCESS(f"Checked {len(monitors)} monitor(s)."))
