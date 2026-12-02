"""Structured logging, startup validation, and host resource monitoring.

Everything here measures the real host and the real state directory. Nothing is
simulated: when a measurement is unavailable the result says so.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Any

import psutil

from .operations import OperationalStore


_RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line; extra fields passed via ``extra=`` are included."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, sort_keys=True)


def configure_json_logging(name: str = "codeimpact", level: str | None = None) -> logging.Logger:
    """Attach a single JSON stream handler to the named logger (idempotent)."""

    logger = logging.getLogger(name)
    if not any(getattr(handler, "_codeimpact_json", False) for handler in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        handler._codeimpact_json = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.setLevel((level or os.getenv("CODEIMPACT_LOG_LEVEL", "INFO")).upper())
    logger.propagate = False
    return logger


def _percent_threshold(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        return default
    return min(max(value, 1.0), 100.0)


def resource_snapshot(state_directory: str | Path) -> dict[str, Any]:
    """Measure CPU, memory, and the disk holding operational state."""

    directory = Path(state_directory)
    directory.mkdir(parents=True, exist_ok=True)
    disk = psutil.disk_usage(str(directory))
    memory = psutil.virtual_memory()
    return {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "cpu_percent": psutil.cpu_percent(interval=None),
        "memory_percent": memory.percent,
        "memory_available_bytes": memory.available,
        "disk_percent": disk.percent,
        "disk_free_bytes": disk.free,
        "thresholds": {
            "disk_percent": _percent_threshold("CODEIMPACT_DISK_ALERT_PERCENT", 90.0),
            "memory_percent": _percent_threshold("CODEIMPACT_MEMORY_ALERT_PERCENT", 92.0),
        },
    }


def check_resources(store: OperationalStore, state_directory: str | Path) -> dict[str, Any]:
    """Raise one de-duplicated alert per exceeded threshold and return the snapshot."""

    snapshot = resource_snapshot(state_directory)
    thresholds = snapshot["thresholds"]
    breaches = []
    if snapshot["disk_percent"] >= thresholds["disk_percent"]:
        breaches.append(("Operational disk nearly full", f"Disk usage is {snapshot['disk_percent']}% (threshold {thresholds['disk_percent']}%)."))
    if snapshot["memory_percent"] >= thresholds["memory_percent"]:
        breaches.append(("Host memory pressure", f"Memory usage is {snapshot['memory_percent']}% (threshold {thresholds['memory_percent']}%)."))
    for title, message in breaches:
        store.create_alert(
            severity="high", category="resources", title=title, message=message,
            source="resource-monitor", deduplicate=True,
        )
    snapshot["breaches"] = [title for title, _ in breaches]
    return snapshot


def validate_startup(state_directory: str | Path, store: OperationalStore) -> dict[str, Any]:
    """Check what the application needs before it reports itself ready.

    Returns ``{"ready": bool, "checks": [...]}``; each check has ``name``, ``ok`` and
    ``detail``. Warnings (``ok`` true, ``warning`` set) do not block readiness.
    """

    directory = Path(state_directory)
    checks: list[dict[str, Any]] = []

    try:
        directory.mkdir(parents=True, exist_ok=True)
        # A fixed probe file is overwritten each time, so checks never accumulate files
        # and do not depend on delete permission.
        (directory / ".write-probe").write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
        checks.append({"name": "state_directory_writable", "ok": True, "detail": str(directory)})
    except OSError as exc:
        checks.append({"name": "state_directory_writable", "ok": False, "detail": str(exc)[:300]})

    database = store.health()
    checks.append({
        "name": "operational_database",
        "ok": bool(database.get("available")),
        "detail": database.get("integrity") or database.get("error"),
    })

    try:
        free = shutil.disk_usage(directory).free
        checks.append({
            "name": "free_disk_space",
            "ok": free >= 50 * 1024 * 1024,
            "detail": f"{free} bytes free",
        })
    except OSError as exc:
        checks.append({"name": "free_disk_space", "ok": False, "detail": str(exc)[:300]})

    users = store.user_count() if database.get("available") else 0
    checks.append({
        "name": "operations_account",
        "ok": True,
        "warning": None if users else "No operations account exists; create one from the machine running CodeImpact.",
        "detail": f"{users} account(s)",
    })

    return {"ready": all(check["ok"] for check in checks), "checks": checks}
