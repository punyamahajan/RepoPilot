"""Real service/component inventory with explicitly allowlisted control callbacks."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
from typing import Any, Callable, Mapping

import psutil
import requests

from .operations import OperationalStore


Control = Callable[[], dict[str, Any] | None]


class ServiceManager:
    """Inspect actual deployment components; never accepts a command or executable."""

    def __init__(
        self,
        store: OperationalStore,
        state_directory: str | Path,
        *,
        flask_pid: int | None = None,
        flask_port: int = 5050,
        fastapi_url: str | None = None,
        controllers: Mapping[str, Mapping[str, Control]] | None = None,
    ):
        self.store = store
        self.state_directory = Path(state_directory).resolve()
        self.flask_pid = flask_pid or os.getpid()
        self.flask_port = flask_port
        self.fastapi_url = fastapi_url
        self.controllers = {key: dict(value) for key, value in (controllers or {}).items()}

    def _definitions(self) -> dict[str, dict[str, Any]]:
        definitions = {
            "flask": {
                "name": "Primary Flask application",
                "description": "Unified dashboard, authenticated mobile API, and analysis routes.",
                "identity": f"pid:{self.flask_pid}",
                "port": self.flask_port,
                "dependencies": ["operational_database", "analysis_engine"],
                "critical": True,
            },
            "operational_database": {
                "name": "Operational database",
                "description": "SQLite state for sessions, monitoring, alerts, audit, and backups.",
                "identity": self.store.path.name,
                "port": None,
                "dependencies": [],
                "critical": True,
            },
            "analysis_engine": {
                "name": "Analysis engine",
                "description": "Existing CodeImpact repository graph and impact-analysis engine.",
                "identity": "in-process module",
                "port": None,
                "dependencies": [],
                "critical": True,
            },
            "retrieval": {
                "name": "Retrieval / RAG component",
                "description": "Existing lexical retrieval and optional semantic index support.",
                "identity": "in-process module",
                "port": None,
                "dependencies": ["analysis_engine"],
                "critical": False,
            },
            "watchdog_worker": {
                "name": "Persistent Watchdog worker",
                "description": "Single-owner commit scanner and durable analysis-job processor.",
                "identity": "database lease:watchdog",
                "port": None,
                "dependencies": ["operational_database", "analysis_engine"],
                "critical": False,
            },
            "backup": {
                "name": "Backup and recovery",
                "description": "On-demand atomic backup, verification, retention, and restore testing.",
                "identity": "in-process on demand",
                "port": None,
                "dependencies": ["operational_database"],
                "critical": False,
            },
        }
        if self.fastapi_url:
            definitions["fastapi"] = {
                "name": "Optional FastAPI application",
                "description": "Optional secondary API configured by deployment environment.",
                "identity": self.fastapi_url,
                "port": None,
                "dependencies": ["analysis_engine"],
                "critical": False,
            }
        return definitions

    def _status(self, service_id: str) -> dict[str, Any]:
        checked_at = datetime.now(timezone.utc).isoformat()
        if service_id == "flask":
            try:
                process = psutil.Process(self.flask_pid)
                running = process.is_running()
                return {
                    "state": "running" if running else "stopped",
                    "health": "healthy" if running else "unavailable",
                    "process_id": self.flask_pid,
                    "memory_bytes": process.memory_info().rss if running else None,
                    "cpu_percent": process.cpu_percent(interval=None) if running else None,
                    "last_health_check": checked_at,
                    "latest_error": None if running else "Process is not running.",
                }
            except (psutil.Error, OSError) as exc:
                return {"state": "stopped", "health": "unavailable", "process_id": self.flask_pid,
                        "last_health_check": checked_at, "latest_error": str(exc)[:300]}
        if service_id == "operational_database":
            health = self.store.health()
            return {
                "state": "running" if health.get("available") else "unavailable",
                "health": "healthy" if health.get("available") else "unhealthy",
                "last_health_check": checked_at,
                "latest_error": health.get("error"),
                "detail": health,
            }
        if service_id in {"analysis_engine", "retrieval"}:
            try:
                __import__("codeimpact.engine" if service_id == "analysis_engine" else "codeimpact.retrieval")
                return {"state": "available", "health": "healthy", "last_health_check": checked_at, "latest_error": None}
            except Exception as exc:
                return {"state": "unavailable", "health": "unhealthy", "last_health_check": checked_at,
                        "latest_error": str(exc)[:300]}
        if service_id == "watchdog_worker":
            lease = self.store.get_lease("watchdog")
            active = bool(lease and lease["expires_at"] > checked_at)
            return {
                "state": "running" if active else "stopped",
                "health": "healthy" if active else "unavailable",
                "last_health_check": checked_at,
                "latest_error": None if active else "No active Watchdog lease; start codeimpact.worker if monitoring is required.",
                "owner": lease["owner_id"] if active else None,
            }
        if service_id == "backup":
            self.state_directory.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.state_directory).free
            latest = next((item for item in self.store.list_backups(limit=10) if item["status"] != "pruned"), None)
            return {
                "state": "on_demand",
                "health": "healthy" if free >= 10 * 1024 * 1024 else "unhealthy",
                "last_health_check": checked_at,
                "latest_error": None if free >= 10 * 1024 * 1024 else "Less than 10 MiB free storage remains.",
                "free_bytes": free,
                "latest_backup": latest,
            }
        if service_id == "fastapi":
            try:
                response = requests.get(f"{self.fastapi_url.rstrip('/')}/health", timeout=2)
                response.raise_for_status()
                return {"state": "running", "health": "healthy", "last_health_check": checked_at, "latest_error": None}
            except requests.RequestException as exc:
                return {"state": "unavailable", "health": "unhealthy", "last_health_check": checked_at,
                        "latest_error": str(exc)[:300]}
        raise ValueError(f"Unknown service: {service_id}.")

    def check(self, service_id: str) -> dict[str, Any]:
        definition = self._definitions().get(service_id)
        if definition is None:
            raise ValueError(f"Unknown service: {service_id}.")
        controls = self.controllers.get(service_id, {})
        operations = [
            {"id": "health_check", "supported": True, "confirmation_required": False},
            *[
                {"id": name, "supported": name in controls, "confirmation_required": True}
                for name in ("start", "stop", "restart")
            ],
        ]
        return {"id": service_id, **definition, **self._status(service_id), "operations": operations}

    def inventory(self) -> list[dict[str, Any]]:
        return [self.check(service_id) for service_id in self._definitions()]

    def operate(
        self,
        service_id: str,
        operation: str,
        *,
        requested_by: str | None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        if service_id not in self._definitions():
            raise ValueError(f"Unknown service: {service_id}.")
        if operation not in {"health_check", "start", "stop", "restart"}:
            raise ValueError("Unknown service operation.")
        if operation != "health_check" and not confirmed:
            raise ValueError("Explicit confirmation is required for service controls.")
        record = self.store.create_service_operation(service_id, operation, requested_by)
        if operation == "health_check":
            result = self.check(service_id)
            self.store.finish_service_operation(record["id"], "succeeded", "Health check completed.")
            return {"id": record["id"], "status": "succeeded", "supported": True, "result": result}
        controller = self.controllers.get(service_id, {}).get(operation)
        if controller is None:
            detail = "This operation is not configured for the current host deployment."
            self.store.finish_service_operation(record["id"], "unavailable", detail)
            return {"id": record["id"], "status": "unavailable", "supported": False, "detail": detail}
        try:
            result = controller() or {}
        except Exception as exc:
            detail = str(exc)[:1000]
            self.store.finish_service_operation(record["id"], "failed", detail)
            return {"id": record["id"], "status": "failed", "supported": True, "detail": detail}
        self.store.finish_service_operation(record["id"], "succeeded", "Operation completed.")
        return {"id": record["id"], "status": "succeeded", "supported": True, "result": result}
