"""Authenticated same-origin Flask API for the unified mobile command centre."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping
from functools import wraps
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable
import uuid

from flask import Blueprint, Response, g, jsonify, request

from codeimpact.auth import ROLE_PERMISSIONS, AuthService
from codeimpact.backup import BackupManager
from codeimpact.companies import COMPANY_PROFILES, calculate_company_fit, calculate_profile_fit
from codeimpact.metrics import aggregate_evaluation_metrics, load_report_metrics
from codeimpact.notify import channel_status
from codeimpact.observability import configure_json_logging, resource_snapshot
from codeimpact.operations import ROLES, OperationalStore
from codeimpact.roi import calculate_roi, calculate_roi_scenarios
from codeimpact.services import ServiceManager
from dashboard.mobile_data import ReportIndex, activity_feed, repository_summary, since
from dashboard.security import is_local_request


API_PREFIX = "/api/mobile/v1"
OPS_COOKIE = "codeimpact_ops_session"
MAX_REQUEST_BYTES = 1_000_000


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


class _LoginLimiter:
    def __init__(self, attempts: int = 5, window_seconds: int = 60):
        self.attempts = attempts
        self.window_seconds = window_seconds
        self.events: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def allowed(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            events = self.events[key]
            while events and events[0] <= now - self.window_seconds:
                events.popleft()
            if len(events) >= self.attempts:
                return False
            events.append(now)
            return True


def create_mobile_blueprint(
    store: OperationalStore,
    auth: AuthService,
    *,
    state_dir: str | Path,
    repository_resolver: Callable[[str], Path],
    evaluation_path: str | Path,
) -> Blueprint:
    """Create the mobile adapter with fixed server-owned storage dependencies."""

    state = Path(state_dir).resolve()
    reports_directory = state / "reports"
    mirror = os.getenv("CODEIMPACT_BACKUP_MIRROR_DIR")
    backups = BackupManager(
        store, state, state / "backups", mirror_directory=Path(mirror) if mirror else None
    )
    request_log = configure_json_logging("codeimpact.mobile_api")
    controllers = {}
    if os.getenv("CODEIMPACT_MANAGE_WORKER") == "1":
        # Opt-in: the dashboard may start/stop/restart a Watchdog worker it launched.
        from codeimpact.supervisor import WorkerSupervisor

        controllers = WorkerSupervisor(
            store,
            project_root=Path(__file__).resolve().parents[1],
            log_directory=state / "logs",
            interval_seconds=int(os.getenv("CODEIMPACT_WATCHDOG_INTERVAL", "15")),
        ).controllers()
    services = ServiceManager(
        store,
        state,
        flask_pid=os.getpid(),
        fastapi_url=os.getenv("CODEIMPACT_FASTAPI_URL"),
        controllers=controllers,
    )
    evaluation_file = Path(evaluation_path).resolve()
    report_index = ReportIndex(reports_directory)
    limiter = _LoginLimiter()
    bp = Blueprint("mobile_api", __name__, url_prefix=API_PREFIX)

    def error(message: str, status: int, code: str) -> tuple[Response, int]:
        return jsonify(
            {
                "error": {"code": code, "message": message},
                "request_id": getattr(g, "request_id", None),
            }
        ), status

    def ok(data: Any, status: int = 200) -> tuple[Response, int]:
        return jsonify(
            {"data": data, "request_id": getattr(g, "request_id", None)}
        ), status

    def payload() -> dict[str, Any]:
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise ValueError("Request body must be a JSON object.")
        return value

    @bp.before_request
    def request_limits():
        g.request_id = uuid.uuid4().hex
        g.request_started = time.perf_counter()
        if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
            return error("Request body exceeds the 1 MB limit.", 413, "request_too_large")
        return None

    @bp.after_request
    def security_headers(response: Response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = g.request_id
        session = getattr(g, "mobile_session", None)
        started = getattr(g, "request_started", None)
        request_log.log(
            logging.WARNING if response.status_code >= 500 else logging.INFO,
            "mobile_api_request",
            extra={
                "event": "mobile_api_request",
                "request_id": g.request_id,
                "method": request.method,
                "path": request.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2) if started else None,
                "user_id": session["user_id"] if session else None,
                "remote_addr": request.remote_addr,
            },
        )
        return response

    def require(permission: str):
        def decorator(function):
            @wraps(function)
            def wrapped(*args, **kwargs):
                session = auth.authenticate(request.cookies.get(OPS_COOKIE))
                if session is None:
                    return error("Authentication is required.", 401, "authentication_required")
                g.mobile_session = session
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    if not auth.verify_csrf(session, request.headers.get("X-CSRF-Token")):
                        return error("A valid CSRF token is required.", 403, "csrf_failed")
                if not auth.role_allows(session["role"], permission):
                    return error("Your role does not permit this operation.", 403, "forbidden")
                return function(*args, **kwargs)

            return wrapped

        return decorator

    def audit(action: str, object_type: str, object_id: str | None, outcome: str, detail=None):
        session = getattr(g, "mobile_session", None)
        store.record_audit(
            session["user_id"] if session else None,
            action,
            object_type,
            object_id,
            outcome,
            detail=detail,
            remote_addr=request.remote_addr,
        )

    @bp.get("/auth/status")
    def auth_status():
        initialized = store.user_count() > 0
        session = auth.authenticate(request.cookies.get(OPS_COOKIE))
        data: dict[str, Any] = {"initialized": initialized, "authenticated": session is not None}
        if session is not None:
            data.update(
                {
                    "user": {
                        "id": session["user_id"],
                        "username": session["username"],
                        "role": session["role"],
                    },
                    "csrf_token": auth.refresh_csrf(session),
                    "expires_at": session["expires_at"],
                    "permissions": sorted(ROLE_PERMISSIONS.get(session["role"], ())),
                }
            )
        return ok(data)

    @bp.post("/auth/bootstrap")
    def bootstrap():
        # A loopback remote_addr alone is not enough: a reverse proxy on this host makes
        # every visitor look local. is_local_request also requires a loopback Host and no
        # forwarding headers.
        if not is_local_request():
            return error("Initial account setup is restricted to the local machine.", 403, "local_only")
        if not limiter.allowed(f"bootstrap:{request.remote_addr}"):
            return error("Too many authentication attempts. Try again later.", 429, "rate_limited")
        try:
            value = payload()
            user = auth.bootstrap(value.get("username"), value.get("password"))
        except ValueError as exc:
            audit("auth.bootstrap", "user", None, "failed")
            return error(str(exc), 400, "validation_error")
        audit("auth.bootstrap", "user", user["id"], "success")
        return ok({"user": user}, 201)

    @bp.post("/auth/login")
    def login():
        if not limiter.allowed(f"login:{request.remote_addr}"):
            return error("Too many authentication attempts. Try again later.", 429, "rate_limited")
        try:
            value = payload()
            credentials = auth.login(value.get("username"), value.get("password"))
        except ValueError as exc:
            store.record_audit(None, "auth.login", "session", None, "failed", remote_addr=request.remote_addr)
            return error(str(exc), 401, "invalid_credentials")
        store.record_audit(
            credentials["user"]["id"], "auth.login", "session", None, "success", remote_addr=request.remote_addr
        )
        response, status = ok(
            {
                "user": credentials["user"],
                "csrf_token": credentials["csrf_token"],
                "expires_at": credentials["expires_at"],
                "permissions": sorted(ROLE_PERMISSIONS.get(credentials["user"]["role"], ())),
            }
        )
        response.set_cookie(
            OPS_COOKIE,
            credentials["session_token"],
            max_age=int(auth.session_ttl.total_seconds()),
            httponly=True,
            secure=request.is_secure or os.getenv("CODEIMPACT_COOKIE_SECURE") == "1",
            samesite="Strict",
            path="/",
        )
        return response, status

    @bp.post("/auth/logout")
    @require("dashboard.read")
    def logout():
        token = request.cookies.get(OPS_COOKIE)
        audit("auth.logout", "session", None, "success")
        auth.logout(token)
        response = Response(status=204)
        response.delete_cookie(OPS_COOKIE, path="/", samesite="Strict", secure=request.is_secure)
        return response

    @bp.get("/overview")
    @require("dashboard.read")
    def overview():
        report_metrics = load_report_metrics(reports_directory, recent_limit=5)
        targets = store.list_monitoring_targets()
        jobs = store.list_watchdog_jobs(limit=20)
        active_alerts = store.list_alerts(limit=20, active_only=True)
        resources = resource_snapshot(state)
        return ok(
            {
                "status": "attention" if active_alerts or not store.health().get("available") else "healthy",
                "reports": report_metrics,
                "monitoring": {
                    "targets": len(targets),
                    "enabled": sum(bool(item["enabled"]) for item in targets),
                    "pending_jobs": sum(job["status"] in {"queued", "retrying", "running"} for job in jobs),
                    "failed_jobs": sum(job["status"] == "failed" for job in jobs),
                },
                "alerts": {"active": len(active_alerts), "recent": active_alerts[:5]},
                "system": {
                    "database": store.health(),
                    "cpu_percent": resources["cpu_percent"],
                    "memory_percent": resources["memory_percent"],
                    "disk_percent": resources["disk_percent"],
                    "disk_free_bytes": resources["disk_free_bytes"],
                    "thresholds": resources["thresholds"],
                    "measured_at": resources["measured_at"],
                },
                "notifications": {
                    "unread": store.count_unread_notifications(g.mobile_session["user_id"])
                },
                "activity_7d": _activity_counts(),
            }
        )

    def _activity_counts():
        week = since(7)
        recent = [a for a in report_index.summaries() if a["created_at"] >= week]
        return {
            "analyses": len(recent),
            "high_risk": sum(a["risk"] == "High" for a in recent),
            "watchdog": sum(a["trigger"] == "watchdog" for a in recent),
            "questions": store.count_questions_since(week),
        }

    def _int_arg(name, default, low, high):
        value = int(request.args.get(name, str(default)))
        if not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}.")
        return value

    @bp.get("/analyses")
    @require("reports.read")
    def analyses():
        try:
            limit = _int_arg("limit", 50, 1, 200)
        except (TypeError, ValueError) as exc:
            return error(str(exc), 400, "validation_error")
        risk = request.args.get("risk")
        trigger = request.args.get("trigger")
        repository = request.args.get("repository")
        items = report_index.summaries()
        total = len(items)
        if risk:
            items = [a for a in items if a["risk"] == risk]
        if trigger in {"website", "watchdog"}:
            items = [a for a in items if a["trigger"] == trigger]
        if repository:
            items = [a for a in items if a["repository"] == repository]
        return ok({"items": items[:limit], "matching": len(items), "total": total})

    @bp.get("/analyses/<report_id>")
    @require("reports.read")
    def analysis_detail(report_id: str):
        try:
            detail = report_index.detail(report_id)
        except (OSError, UnicodeError, ValueError):
            return error("This report could not be read.", 422, "report_unreadable")
        if detail is None:
            return error("Analysis not found.", 404, "not_found")
        return ok(detail)

    @bp.get("/questions")
    @require("reports.read")
    def questions():
        try:
            limit = _int_arg("limit", 50, 1, 200)
        except (TypeError, ValueError) as exc:
            return error(str(exc), 400, "validation_error")
        return ok({"items": store.list_questions(limit=limit)})

    @bp.get("/questions/<int:question_id>")
    @require("reports.read")
    def question_detail(question_id: int):
        item = store.get_question(question_id)
        if item is None:
            return error("Question not found.", 404, "not_found")
        return ok(item)

    @bp.get("/activity")
    @require("reports.read")
    def activity():
        try:
            limit = _int_arg("limit", 30, 1, 100)
        except (TypeError, ValueError) as exc:
            return error(str(exc), 400, "validation_error")
        return ok({"items": activity_feed(
            report_index.summaries(), store.list_questions(limit=limit), store.list_watchdog_jobs(limit=limit),
            store.list_alerts(limit=min(limit, 200)), store.list_backups(limit=limit), limit=limit)})

    @bp.get("/repositories")
    @require("reports.read")
    def repositories():
        return ok({"items": repository_summary(
            report_index.summaries(), store.list_questions(limit=200), store.list_monitoring_targets())})

    @bp.get("/reports")
    @require("reports.read")
    def report_history():
        try:
            limit = int(request.args.get("limit", "50"))
            if not 1 <= limit <= 100:
                raise ValueError("limit must be between 1 and 100.")
        except (TypeError, ValueError) as exc:
            return error(str(exc), 400, "validation_error")
        result = load_report_metrics(reports_directory, limit=max(limit, 500), recent_limit=limit)
        return ok(
            {
                "items": result["recent_reports"],
                "total": result["reports"],
                "available": result["available"],
                "storage_status": result["storage_status"],
                "data_quality": result["data_quality"],
            }
        )

    @bp.get("/metrics")
    @require("insights.read")
    def metrics():
        records: list[dict[str, Any]] = []
        evaluation_status = "missing"
        try:
            if evaluation_file.is_file():
                value = json.loads(evaluation_file.read_text(encoding="utf-8"))
                candidate = value.get("results", value) if isinstance(value, dict) else value
                if isinstance(candidate, list):
                    records = candidate
                    evaluation_status = "available"
                else:
                    evaluation_status = "invalid"
        except (OSError, UnicodeError, ValueError):
            evaluation_status = "unreadable"
        evaluation = aggregate_evaluation_metrics(records)
        evaluation["storage_status"] = evaluation_status
        return ok(
            {
                "reports": load_report_metrics(reports_directory),
                "evaluation": evaluation,
            }
        )

    @bp.get("/company/profiles")
    @require("insights.read")
    def company_profiles():
        return ok(_plain(COMPANY_PROFILES))

    @bp.post("/company/fit")
    @require("insights.read")
    def company_fit():
        try:
            value = payload()
            result = (
                calculate_profile_fit(value["profile"])
                if "profile" in value
                else calculate_company_fit(value.get("attributes"))
            )
            return ok(result)
        except (KeyError, ValueError) as exc:
            return error(str(exc), 400, "validation_error")

    @bp.post("/company/roi")
    @require("insights.read")
    def company_roi():
        try:
            value = payload()
            parameters = value.get("parameters")
            currency = value.get("currency", "USD")
            exchange_rate = value.get("usd_to_inr", 88.0)
            if value.get("all_scenarios"):
                result = calculate_roi_scenarios(
                    parameters, currency=currency, usd_to_inr=exchange_rate
                )
            else:
                result = calculate_roi(
                    parameters,
                    value.get("scenario", "expected"),
                    currency=currency,
                    usd_to_inr=exchange_rate,
                )
            return ok(result)
        except ValueError as exc:
            return error(str(exc), 400, "validation_error")

    @bp.get("/monitoring/targets")
    @require("monitoring.read")
    def monitoring_targets():
        return ok({"items": store.list_monitoring_targets()})

    @bp.post("/monitoring/targets")
    @require("monitoring.write")
    def create_monitoring_target():
        try:
            value = payload()
            repository = value.get("repository")
            if not isinstance(repository, str):
                raise ValueError("repository is required.")
            repository_resolver(repository)
            target = store.create_monitoring_target(
                value.get("name", ""), repository, enabled=value.get("enabled", True)
            )
        except ValueError as exc:
            audit("monitoring.create", "target", None, "failed")
            return error(str(exc), 400, "validation_error")
        audit("monitoring.create", "target", target["id"], "success")
        return ok(target, 201)

    @bp.patch("/monitoring/targets/<target_id>")
    @require("monitoring.write")
    def update_monitoring_target(target_id: str):
        try:
            value = payload()
            if set(value) != {"enabled"} or not isinstance(value["enabled"], bool):
                raise ValueError("Only the boolean field 'enabled' can be changed.")
            if store.get_monitoring_target(target_id) is None:
                return error("Monitoring target not found.", 404, "not_found")
            target = store.update_monitoring_target(target_id, enabled=value["enabled"])
        except ValueError as exc:
            return error(str(exc), 400, "validation_error")
        audit("monitoring.update", "target", target_id, "success", {"enabled": value["enabled"]})
        return ok(target)

    @bp.delete("/monitoring/targets/<target_id>")
    @require("monitoring.write")
    def delete_monitoring_target(target_id: str):
        if store.get_monitoring_target(target_id) is None:
            return error("Monitoring target not found.", 404, "not_found")
        running = [
            job for job in store.list_watchdog_jobs(limit=200)
            if job["target_id"] == target_id and job["status"] == "running"
        ]
        if running:
            return error("An analysis is running for this target; disable it and retry later.", 409, "target_busy")
        store.delete_monitoring_target(target_id)
        audit("monitoring.delete", "target", target_id, "success")
        return ok({"deleted": target_id})

    @bp.get("/monitoring/jobs")
    @require("monitoring.read")
    def monitoring_jobs():
        try:
            limit = int(request.args.get("limit", "100"))
            return ok({"items": store.list_watchdog_jobs(limit=limit)})
        except (ValueError, TypeError) as exc:
            return error(str(exc), 400, "validation_error")

    @bp.get("/alerts")
    @require("alerts.read")
    def alerts():
        try:
            limit = int(request.args.get("limit", "50"))
            active = request.args.get("active", "false").lower() == "true"
            return ok({"items": store.list_alerts(limit=limit, active_only=active)})
        except (ValueError, TypeError) as exc:
            return error(str(exc), 400, "validation_error")

    @bp.post("/alerts/<int:alert_id>/acknowledge")
    @require("alerts.write")
    def acknowledge_alert(alert_id: int):
        if not store.acknowledge_alert(alert_id, g.mobile_session["user_id"]):
            return error("Alert not found.", 404, "not_found")
        audit("alert.acknowledge", "alert", str(alert_id), "success")
        return ok(store.get_alert(alert_id))

    @bp.post("/alerts/<int:alert_id>/resolve")
    @require("alerts.write")
    def resolve_alert(alert_id: int):
        if not store.resolve_alert(alert_id, g.mobile_session["user_id"]):
            return error("Alert not found.", 404, "not_found")
        audit("alert.resolve", "alert", str(alert_id), "success")
        return ok(store.get_alert(alert_id))

    @bp.get("/notifications")
    @require("alerts.read")
    def notifications():
        user_id = g.mobile_session["user_id"]
        return ok(
            {
                "items": store.list_notifications(user_id),
                "unread": store.count_unread_notifications(user_id),
                "push": _push_summary(),
            }
        )

    def _push_summary():
        status = channel_status(store)
        webhook = status["webhook"]
        if webhook["configured"]:
            detail = f"Alerts are also sent to the configured {webhook['style']} webhook by the Watchdog worker."
        elif webhook["error"]:
            detail = f"Alert webhook misconfigured: {webhook['error']}"
        else:
            detail = "No external channel is configured; in-app notifications are the active channel. Browser Web Push is not implemented."
        return {"configured": webhook["configured"], "detail": detail, "channels": status}

    @bp.post("/notifications/<int:notification_id>/read")
    @require("alerts.read")
    def read_notification(notification_id: int):
        if not store.mark_notification_read(notification_id, g.mobile_session["user_id"]):
            return error("Notification not found.", 404, "not_found")
        return ok({"id": notification_id, "unread": store.count_unread_notifications(g.mobile_session["user_id"])})

    @bp.get("/audit")
    @require("audit.read")
    def audit_log():
        return ok({"items": store.list_audit(limit=100)})

    @bp.get("/users")
    @require("users.manage")
    def list_users():
        return ok({"items": store.list_users(), "roles": list(ROLES)})

    @bp.post("/users")
    @require("users.manage")
    def create_user():
        try:
            value = payload()
            user = auth.create_user(value.get("username"), value.get("password"), value.get("role"))
        except ValueError as exc:
            audit("user.create", "user", None, "failed")
            return error(str(exc), 400, "validation_error")
        audit("user.create", "user", user["id"], "success", {"role": user["role"]})
        return ok(user, 201)

    @bp.post("/users/<user_id>/active")
    @require("users.manage")
    def set_user_active(user_id: str):
        try:
            value = payload()
            active = value.get("active")
            if not isinstance(active, bool):
                raise ValueError("active must be a boolean.")
            if not active and user_id == g.mobile_session["user_id"]:
                raise ValueError("You cannot deactivate your own account.")
            if not store.set_user_active(user_id, active):
                return error("User not found.", 404, "not_found")
        except ValueError as exc:
            return error(str(exc), 400, "validation_error")
        audit("user.activate" if active else "user.deactivate", "user", user_id, "success")
        return ok({"id": user_id, "active": active})

    @bp.post("/users/<user_id>/revoke-sessions")
    @require("users.manage")
    def revoke_user_sessions(user_id: str):
        if store.get_user(user_id) is None:
            return error("User not found.", 404, "not_found")
        revoked = store.revoke_user_sessions(user_id)
        audit("user.revoke_sessions", "user", user_id, "success", {"revoked": revoked})
        return ok({"id": user_id, "revoked": revoked})

    @bp.get("/backups")
    @require("backup.read")
    def backup_history():
        return ok(
            {
                "items": store.list_backups(limit=100),
                "mirror": backups.mirror_status(),
            }
        )

    @bp.post("/backups")
    @require("backup.create")
    def create_backup():
        try:
            result = backups.create()
        except (OSError, ValueError) as exc:
            audit("backup.create", "backup", None, "failed", {"error": str(exc)[:300]})
            store.create_alert(
                severity="high",
                category="backup",
                title="Backup failed",
                message=str(exc)[:500],
                source="backup",
            )
            return error(str(exc), 409, "backup_failed")
        audit("backup.create", "backup", result["id"], "success")
        return ok(result, 201)

    @bp.post("/backups/<backup_id>/verify")
    @require("backup.verify")
    def verify_backup(backup_id: str):
        try:
            result = backups.verify(backup_id)
            result["mirror"] = backups.verify_mirror(backup_id)
        except ValueError as exc:
            audit("backup.verify", "backup", backup_id, "failed")
            return error(str(exc), 400, "backup_invalid")
        audit("backup.verify", "backup", backup_id, "success")
        return ok(result)

    @bp.post("/backups/<backup_id>/test-restore")
    @require("backup.verify")
    def test_restore(backup_id: str):
        try:
            result = backups.test_restore(backup_id)
        except (OSError, ValueError) as exc:
            audit("backup.test_restore", "backup", backup_id, "failed")
            return error(str(exc), 400, "restore_test_failed")
        audit("backup.test_restore", "backup", backup_id, "success")
        return ok(result)

    @bp.post("/backups/retention")
    @require("backup.create")
    def backup_retention():
        try:
            removed = backups.apply_retention(keep=int(payload().get("keep", 7)))
        except (TypeError, ValueError) as exc:
            return error(str(exc), 400, "validation_error")
        audit("backup.retention", "backup", None, "success", {"pruned": removed})
        return ok({"pruned": removed})

    @bp.get("/services")
    @require("services.read")
    def service_inventory():
        return ok(
            {
                "items": services.inventory(),
                "recent_operations": store.list_service_operations(limit=50),
            }
        )

    @bp.post("/services/<service_id>/health-check")
    @require("services.health")
    def service_health_check(service_id: str):
        try:
            result = services.operate(
                service_id, "health_check", requested_by=g.mobile_session["user_id"]
            )
        except ValueError as exc:
            return error(str(exc), 400, "validation_error")
        audit("service.health_check", "service", service_id, result["status"])
        return ok(result)

    @bp.post("/services/<service_id>/<operation>")
    @require("services.control")
    def service_control(service_id: str, operation: str):
        try:
            value = payload()
            result = services.operate(
                service_id,
                operation,
                requested_by=g.mobile_session["user_id"],
                confirmed=value.get("confirm") is True,
            )
        except ValueError as exc:
            return error(str(exc), 400, "validation_error")
        audit(f"service.{operation}", "service", service_id, result["status"])
        status = 200 if result["status"] == "succeeded" else 409
        return ok(result, status)

    return bp
