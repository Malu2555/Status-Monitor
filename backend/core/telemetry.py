"""Cross-process telemetry keys shared by the scheduler and the health probe."""

#: ISO timestamp of the scheduler's last completed pass (written every cycle).
SCHEDULER_HEARTBEAT_KEY = "scheduler:last_pass"
