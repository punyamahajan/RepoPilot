"""Controlled entry point for the single persistent CodeImpact Watchdog owner."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import threading

from .api import STATE, atomic_json, resolve_repository
from .engine import analyze
from .notify import configured_channels, dispatch_pending
from .observability import check_resources, configure_json_logging, validate_startup
from .operations import OperationalStore
from .watchdog import WatchdogWorker


class ExistingEngineRunner:
    """Persist a Watchdog report produced by the existing analysis engine."""

    def __init__(self, state_dir: Path):
        self.state_dir = state_dir

    def __call__(self, repository: Path, changed_files: list[str], commit_sha: str) -> str:
        report = analyze(
            repository,
            self.state_dir,
            description=f"Watchdog detected commit {commit_sha}",
            changed_files=changed_files,
            use_git=False,
            semantic=True,
            use_llm=False,
        )
        report["trigger"] = "watchdog"
        report["commit"] = commit_sha
        atomic_json(self.state_dir / "reports" / f"{report['id']}.json", report)
        return report["id"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the persistent CodeImpact Watchdog worker.")
    parser.add_argument("--once", action="store_true", help="Run one scan/processing iteration and exit.")
    parser.add_argument(
        "--interval",
        type=int,
        default=int(os.getenv("CODEIMPACT_WATCHDOG_INTERVAL", "15")),
        help="Seconds between iterations (1-300).",
    )
    arguments = parser.parse_args(argv)
    if not 1 <= arguments.interval <= 300:
        parser.error("--interval must be between 1 and 300 seconds")

    logger = configure_json_logging("codeimpact.worker")
    STATE.mkdir(parents=True, exist_ok=True)
    store = OperationalStore(STATE / "operations.sqlite3")
    startup = validate_startup(STATE, store)
    logger.info("startup_validation", extra={"event": "startup_validation", **startup})
    if not startup["ready"]:
        logger.error("startup_failed", extra={"event": "startup_failed"})
        return 2

    try:
        channels = configured_channels()
    except ValueError as exc:
        logger.error("notification_channel_invalid", extra={"event": "notification_channel_invalid", "error": str(exc)})
        return 2
    worker = WatchdogWorker(store, resolve_repository, ExistingEngineRunner(STATE))
    stopping = threading.Event()

    def stop(_signum=None, _frame=None):
        logger.info("shutdown_requested", extra={"event": "shutdown_requested", "signal": _signum})
        stopping.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)

    logger.info("worker_started", extra={"event": "worker_started", "owner": worker.owner_id, "interval": arguments.interval})
    try:
        while not stopping.is_set():
            try:
                result = worker.run_once()
                if result.get("owner"):
                    resources = check_resources(store, STATE)
                    result["resource_breaches"] = resources["breaches"]
                    if channels:
                        result["notifications"] = dispatch_pending(store, channels)
                logger.info("watchdog_iteration", extra={"event": "watchdog_iteration", **result})
            except Exception:
                # One failed iteration must not end monitoring; the next one retries.
                logger.exception("watchdog_iteration_failed", extra={"event": "watchdog_iteration_failed"})
            if arguments.once:
                break
            stopping.wait(arguments.interval)
    finally:
        released = store.release_lease("watchdog", worker.owner_id)
        logger.info("worker_stopped", extra={"event": "worker_stopped", "lease_released": released})
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
