"""Opt-in supervision of the Watchdog worker by the dashboard process.

Safety properties:

* The only program ever started is ``<this Python> -m codeimpact.worker`` with fixed
  arguments, without a shell. No caller supplies a command, path or argument.
* ``stop``/``restart`` act only on the PID this supervisor recorded, and only after
  confirming that PID's command line is still the worker (PIDs can be reused).
* A worker started some other way (a terminal, Docker, a service manager) is never
  signalled; ``start`` refuses while any worker holds the single-owner lease.
* Stop is graceful first (SIGTERM, or CTRL_BREAK on Windows, which the worker handles
  by finishing its iteration and releasing its lease), then forced after a timeout.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any

import psutil

from .operations import OperationalStore

SETTING = "watchdog_supervisor"
WORKER_MODULE = "codeimpact.worker"


def _is_worker(process: psutil.Process) -> bool:
    try:
        command = process.cmdline()
    except (psutil.Error, OSError):
        return False
    return "-m" in command and WORKER_MODULE in command


class WorkerSupervisor:
    def __init__(self, store: OperationalStore, *, project_root: str | Path, log_directory: str | Path,
                 interval_seconds: int = 15, stop_timeout_seconds: float = 30.0):
        self.store = store
        self.project_root = Path(project_root).resolve()
        self.log_directory = Path(log_directory).resolve()
        self.interval_seconds = int(interval_seconds)
        self.stop_timeout_seconds = stop_timeout_seconds
        if not 1 <= self.interval_seconds <= 300:
            raise ValueError("interval_seconds must be between 1 and 300.")

    def _recorded_process(self) -> psutil.Process | None:
        record = self.store.get_setting(SETTING) or {}
        pid = record.get("pid")
        if not isinstance(pid, int):
            return None
        try:
            process = psutil.Process(pid)
        except (psutil.Error, OSError):
            return None
        if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE or not _is_worker(process):
            return None
        if record.get("create_time") and abs(process.create_time() - record["create_time"]) > 1:
            return None  # PID was reused by a different process
        return process

    def _lease_active(self) -> bool:
        lease = self.store.get_lease("watchdog")
        return bool(lease and lease["expires_at"] > datetime.now(timezone.utc).isoformat())

    def status(self) -> dict[str, Any]:
        process = self._recorded_process()
        return {
            "supervised_pid": process.pid if process else None,
            "running_under_supervisor": process is not None,
            "lease_active": self._lease_active(),
        }

    def start(self) -> dict[str, Any]:
        if self._recorded_process() is not None:
            raise ValueError("The supervised Watchdog worker is already running.")
        if self._lease_active():
            raise ValueError("A Watchdog worker started outside the dashboard is running; stop it where it was started.")
        self.log_directory.mkdir(parents=True, exist_ok=True)
        log = open(self.log_directory / "watchdog-worker.log", "ab")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", WORKER_MODULE, "--interval", str(self.interval_seconds)],
                cwd=self.project_root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                close_fds=True, creationflags=flags, start_new_session=(os.name != "nt"),
            )
        finally:
            log.close()
        time.sleep(0.5)
        if process.poll() is not None:
            raise ValueError(f"The Watchdog worker exited immediately (code {process.returncode}); see watchdog-worker.log.")
        self.store.set_setting(SETTING, {
            "pid": process.pid, "create_time": psutil.Process(process.pid).create_time(),
            "started_at": datetime.now(timezone.utc).isoformat(),
        })
        return {"pid": process.pid, "log": "watchdog-worker.log"}

    def stop(self) -> dict[str, Any]:
        process = self._recorded_process()
        if process is None:
            self.store.set_setting(SETTING, {})
            raise ValueError("No Watchdog worker started by the dashboard is running.")
        graceful = True
        try:
            if os.name == "nt":
                os.kill(process.pid, signal.CTRL_BREAK_EVENT)
            else:
                process.send_signal(signal.SIGTERM)
            process.wait(timeout=self.stop_timeout_seconds)
        except psutil.TimeoutExpired:
            graceful = False
            process.kill()
            process.wait(timeout=10)
        except (psutil.NoSuchProcess, ProcessLookupError):
            pass
        self.store.set_setting(SETTING, {})
        return {"pid": process.pid, "graceful": graceful}

    def restart(self) -> dict[str, Any]:
        stopped = self.stop() if self._recorded_process() is not None else None
        started = self.start()
        return {"stopped": stopped, "started": started}

    def controllers(self) -> dict[str, dict[str, Any]]:
        return {"watchdog_worker": {"start": self.start, "stop": self.stop, "restart": self.restart}}
