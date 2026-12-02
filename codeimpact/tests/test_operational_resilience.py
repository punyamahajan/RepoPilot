"""Ownership, restart recovery, persistence, observability, and real-engine Watchdog tests."""

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import threading
import time

import pytest

from codeimpact import worker as worker_module
from codeimpact.auth import AuthService
from codeimpact.observability import JsonFormatter, check_resources, validate_startup
from codeimpact.operations import OperationalStore
from codeimpact.tests.test_watchdog import commit, repository
from codeimpact.watchdog import WatchdogWorker


def ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


# --- Scheduler ownership ----------------------------------------------------------------

def test_only_one_worker_owns_the_schedule_and_takeover_needs_release_or_expiry(tmp_path):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    noop = lambda *args: "r"
    first = WatchdogWorker(store, lambda v: tmp_path, noop, owner_id="first", lease_seconds=60)
    second = WatchdogWorker(store, lambda v: tmp_path, noop, owner_id="second", lease_seconds=60)

    assert first.run_once()["owner"] is True
    assert second.run_once()["owner"] is False
    assert store.release_lease("watchdog", "first")
    assert second.run_once()["owner"] is True
    # An expired lease can be taken over (owner crashed without releasing).
    store.acquire_lease("watchdog", "second", ago(seconds=1))
    assert first.run_once()["owner"] is True


def test_lease_is_renewed_while_a_long_analysis_runs(tmp_path):
    root = repository(tmp_path)
    store = OperationalStore(tmp_path / "ops.sqlite3")
    store.create_monitoring_target("repo", ".")
    contender = WatchdogWorker(store, lambda v: root, lambda *a: "x", owner_id="contender", lease_seconds=1)
    contender_results = []

    def slow_analysis(repo, changed, sha):
        # Wait well past the lease length, checking a rival cannot take ownership.
        for _ in range(5):
            time.sleep(0.5)
            contender_results.append(contender.run_once()["owner"])
        return "report-slow"

    owner = WatchdogWorker(store, lambda v: root, slow_analysis, owner_id="owner", lease_seconds=1)
    owner.run_once()  # records the initial commit
    commit(root, "second.py", "two\n")
    owner.run_once()  # enqueues
    owner.run_once()  # processes (slow)

    assert contender_results and not any(contender_results)
    assert store.list_watchdog_jobs()[0]["status"] == "succeeded"
    assert not any("lease renewal failed" in a["title"].lower() for a in store.list_alerts())


# --- Restart recovery and persistence ---------------------------------------------------

def test_job_interrupted_by_a_crash_is_recovered_after_restart_exactly_once(tmp_path):
    path = tmp_path / "ops.sqlite3"
    store = OperationalStore(path)
    target = store.create_monitoring_target("repo", ".")
    job, created = store.enqueue_watchdog_job(target["id"], "b" * 40, ["a.py"])
    assert created
    _, duplicate = store.enqueue_watchdog_job(target["id"], "b" * 40, ["a.py"])
    assert duplicate is False  # idempotent enqueue
    # A worker claims it, then the process dies (no completion, no lease release).
    claimed = store.claim_watchdog_job("crashed-worker")
    assert claimed["status"] == "running"
    with store.transaction() as connection:  # the crash happened ten minutes ago
        connection.execute("UPDATE watchdog_jobs SET started_at=? WHERE id=?", (ago(minutes=10), job["id"]))
    store.acquire_lease("watchdog", "crashed-worker", ago(minutes=9))
    del store

    restarted = OperationalStore(path)  # application/worker restart: fresh connection
    calls = []
    worker = WatchdogWorker(restarted, lambda v: tmp_path, lambda *a: calls.append(a) or "report-recovered",
                            owner_id="new-worker", retry_base_seconds=0)
    worker.run_once()
    worker.run_once()

    final = restarted.get_watchdog_job(job["id"])
    assert final["status"] == "succeeded" and final["report_id"] == "report-recovered"
    assert len(calls) == 1
    assert final["attempts"] == 2


def test_sessions_alerts_and_audit_survive_a_restart(tmp_path):
    path = tmp_path / "ops.sqlite3"
    store = OperationalStore(path)
    auth = AuthService(store)
    auth.bootstrap("admin", "a sufficiently long password")
    credentials = auth.login("admin", "a sufficiently long password")
    store.create_alert(severity="high", category="c", title="t", message="m", source="s")
    store.record_audit(None, "test.action", "thing", "1", "success")
    del store, auth

    reopened = OperationalStore(path)
    session = AuthService(reopened).authenticate(credentials["session_token"])
    assert session is not None and session["username"] == "admin"
    assert reopened.list_alerts()[0]["title"] == "t"
    assert reopened.list_audit()[0]["action"] == "test.action"
    assert reopened.health()["available"] is True


# --- Worker entry point and graceful shutdown -------------------------------------------

def test_worker_entrypoint_validates_startup_runs_and_releases_its_lease(tmp_path, monkeypatch, capsys):
    root = repository(tmp_path)
    state = tmp_path / "state"
    monkeypatch.setattr(worker_module, "STATE", state)
    monkeypatch.setattr(worker_module, "resolve_repository", lambda value: root)
    store = OperationalStore(state / "operations.sqlite3")
    store.create_monitoring_target("repo", ".")

    assert worker_module.main(["--once", "--interval", "1"]) == 0
    # Graceful exit released ownership: a different worker can take over immediately.
    assert WatchdogWorker(store, lambda v: root, lambda *a: "x", owner_id="next").run_once()["owner"] is True
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    events = [line.get("event") for line in lines]
    assert events[:2] == ["startup_validation", "worker_started"]
    assert "watchdog_iteration" in events and events[-1] == "worker_stopped"
    assert lines[-1]["lease_released"] is True


def test_worker_refuses_to_start_when_state_is_unusable(tmp_path, monkeypatch):
    state = tmp_path / "state"
    OperationalStore(state / "operations.sqlite3")
    monkeypatch.setattr(worker_module, "STATE", state)
    monkeypatch.setattr(worker_module, "validate_startup",
                        lambda *a: {"ready": False, "checks": [{"name": "x", "ok": False}]})
    assert worker_module.main(["--once"]) == 2


# --- Observability ----------------------------------------------------------------------

def test_json_formatter_emits_one_parseable_object_with_extra_fields():
    record = logging.makeLogRecord({"name": "codeimpact.test", "levelname": "INFO", "msg": "hello",
                                    "event": "unit", "request_id": "abc"})
    entry = json.loads(JsonFormatter().format(record))
    assert entry["message"] == "hello" and entry["event"] == "unit" and entry["request_id"] == "abc"


def test_startup_validation_reports_each_check(tmp_path):
    store = OperationalStore(tmp_path / "state" / "operations.sqlite3")
    result = validate_startup(tmp_path / "state", store)
    names = {check["name"] for check in result["checks"]}
    assert result["ready"] is True
    assert {"state_directory_writable", "operational_database", "free_disk_space", "operations_account"} <= names
    assert next(c for c in result["checks"] if c["name"] == "operations_account")["warning"]

    blocked = tmp_path / "blocked"
    blocked.write_text("a file where a directory should be", encoding="utf-8")
    assert validate_startup(blocked, store)["ready"] is False


def test_resource_thresholds_raise_one_deduplicated_alert(tmp_path, monkeypatch):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    monkeypatch.setenv("CODEIMPACT_DISK_ALERT_PERCENT", "1")
    monkeypatch.setenv("CODEIMPACT_MEMORY_ALERT_PERCENT", "100")
    first = check_resources(store, tmp_path)
    check_resources(store, tmp_path)
    assert "Operational disk nearly full" in first["breaches"]
    alerts = [a for a in store.list_alerts() if a["category"] == "resources"]
    assert len(alerts) == 1 and alerts[0]["source"] == "resource-monitor"


# --- End to end with the existing analysis engine ---------------------------------------

def test_watchdog_runs_the_real_engine_on_a_new_commit_and_report_is_listed(tmp_path):
    from flask import Flask
    from dashboard.mobile_api import create_mobile_blueprint

    root = repository(tmp_path)
    commit(root, "service.py", "def handler():\n    return 1\n")
    commit(root, "test_service.py", "from service import handler\n\ndef test_handler():\n    assert handler() == 1\n")
    state = tmp_path / "state"
    store = OperationalStore(state / "operations.sqlite3")
    store.create_monitoring_target("repo", ".")
    runner = worker_module.ExistingEngineRunner(state)
    worker = WatchdogWorker(store, lambda v: root, runner, retry_base_seconds=0)

    worker.run_once()
    new_commit = commit(root, "service.py", "def handler():\n    return 2\n")
    worker.run_once()
    worker.run_once()

    job = store.list_watchdog_jobs()[0]
    assert job["status"] == "succeeded", job
    report = json.loads((state / "reports" / f"{job['report_id']}.json").read_text(encoding="utf-8"))
    assert report["trigger"] == "watchdog" and report["commit"] == new_commit
    assert "service.py" in json.dumps(report)

    auth = AuthService(store)
    auth.bootstrap("admin", "a sufficiently long password")
    app = Flask(__name__)
    app.register_blueprint(create_mobile_blueprint(
        store, auth, state_dir=state, repository_resolver=lambda v: root, evaluation_path=tmp_path / "none.json"))
    client = app.test_client()
    client.post("/api/mobile/v1/auth/login", json={"username": "admin", "password": "a sufficiently long password"})
    listed = client.get("/api/mobile/v1/reports").get_json()["data"]
    assert job["report_id"] in [item["id"] for item in listed["items"]]


# --- Host-local account recovery --------------------------------------------------------

def test_admin_cli_recovers_access_and_never_takes_password_arguments(tmp_path, monkeypatch, capsys):
    import io
    from codeimpact import admin

    store = OperationalStore(tmp_path / "ops.sqlite3")
    feed = lambda text: monkeypatch.setattr("sys.stdin", io.StringIO(text))

    feed("first admin password\n")
    assert admin.main(["create-user", "root", "--password-stdin"], store=store) == 0
    assert store.find_user("root")["role"] == "administrator"  # first account is bootstrapped as admin
    auth = AuthService(store)
    old = auth.login("root", "first admin password")

    feed("replacement password!\n")
    assert admin.main(["set-password", "root", "--password-stdin"], store=store) == 0
    assert auth.authenticate(old["session_token"]) is None  # reset signs out existing sessions
    assert auth.login("root", "replacement password!")

    feed("viewer password 1234\n")
    assert admin.main(["create-user", "viewer", "--role", "read_only", "--password-stdin"], store=store) == 0
    assert admin.main(["set-active", "root", "--inactive"], store=store) == 1  # last admin protected
    assert admin.main(["revoke-sessions", "nobody"], store=store) == 1
    assert admin.main(["list-users"], store=store) == 0
    assert "viewer" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        admin.main(["set-password", "root", "--password", "inline"], store=store)
    assert {entry["action"] for entry in store.list_audit()} >= {"admin_cli.create_user", "admin_cli.set_password"}
