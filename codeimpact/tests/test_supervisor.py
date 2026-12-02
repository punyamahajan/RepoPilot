"""Real-process tests for the opt-in Watchdog worker supervisor and its API controls."""

import os
from pathlib import Path
import subprocess
import sys
import time

from flask import Flask
import psutil
import pytest

from codeimpact.auth import AuthService
from codeimpact.operations import OperationalStore
from codeimpact.supervisor import SETTING, WorkerSupervisor

ROOT = Path(__file__).resolve().parents[2]


def wait_for(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("CODEIMPACT_STATE_DIR", str(state))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    store = OperationalStore(state / "operations.sqlite3")
    supervisor = WorkerSupervisor(store, project_root=ROOT, log_directory=state / "logs",
                                  interval_seconds=1, stop_timeout_seconds=20)
    yield store, supervisor, state
    try:
        supervisor.stop()
    except ValueError:
        pass


def test_start_stop_restart_a_real_worker_gracefully(isolated):
    store, supervisor, state = isolated
    started = supervisor.start()
    assert wait_for(lambda: supervisor.status()["lease_active"]), (state / "logs" / "watchdog-worker.log").read_text()
    with pytest.raises(ValueError, match="already running"):
        supervisor.start()

    restarted = supervisor.restart()
    assert restarted["stopped"]["graceful"] is True
    assert restarted["started"]["pid"] != started["pid"]
    assert not psutil.pid_exists(started["pid"]) or psutil.Process(started["pid"]).status() == psutil.STATUS_ZOMBIE

    stopped = supervisor.stop()
    assert stopped["graceful"] is True
    assert supervisor.status() == {"supervised_pid": None, "running_under_supervisor": False, "lease_active": False}
    log = (state / "logs" / "watchdog-worker.log").read_text(encoding="utf-8")
    assert '"event": "worker_stopped"' in log and '"lease_released": true' in log


def test_a_worker_started_elsewhere_is_never_signalled(isolated):
    store, supervisor, state = isolated
    foreign = subprocess.Popen([sys.executable, "-m", "codeimpact.worker", "--interval", "1"], cwd=ROOT,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_for(lambda: supervisor.status()["lease_active"])
        with pytest.raises(ValueError, match="outside the dashboard"):
            supervisor.start()
        with pytest.raises(ValueError, match="No Watchdog worker started by the dashboard"):
            supervisor.stop()
        assert foreign.poll() is None  # untouched
    finally:
        foreign.terminate()
        foreign.wait(20)


def test_reused_pid_of_another_program_is_not_signalled(isolated):
    store, supervisor, _ = isolated
    me = psutil.Process(os.getpid())
    store.set_setting(SETTING, {"pid": me.pid, "create_time": me.create_time()})  # pytest, not a worker
    with pytest.raises(ValueError):
        supervisor.stop()
    assert me.is_running()


def test_api_controls_are_authorised_confirmed_and_audited(tmp_path, monkeypatch):
    from dashboard.mobile_api import create_mobile_blueprint
    state = tmp_path / "state"
    monkeypatch.setenv("CODEIMPACT_STATE_DIR", str(state))
    monkeypatch.setenv("CODEIMPACT_MANAGE_WORKER", "1")
    monkeypatch.setenv("CODEIMPACT_WATCHDOG_INTERVAL", "1")
    store = OperationalStore(state / "operations.sqlite3")
    auth = AuthService(store)
    app = Flask(__name__)
    app.register_blueprint(create_mobile_blueprint(store, auth, state_dir=state,
                                                   repository_resolver=lambda v: tmp_path, evaluation_path=tmp_path / "e"))
    auth.bootstrap("admin", "admin has a long password")
    auth.create_user("ops", "ops has a long password", "operational")

    def client_for(username, password):
        client = app.test_client()
        token = client.post("/api/mobile/v1/auth/login", json={"username": username, "password": password}).get_json()["data"]["csrf_token"]
        return client, {"X-CSRF-Token": token}

    admin, headers = client_for("admin", "admin has a long password")
    ops, ops_headers = client_for("ops", "ops has a long password")
    inventory = admin.get("/api/mobile/v1/services").get_json()["data"]["items"]
    worker = next(item for item in inventory if item["id"] == "watchdog_worker")
    assert {op["id"]: op["supported"] for op in worker["operations"]} == {
        "health_check": True, "start": True, "stop": True, "restart": True}
    flask_row = next(item for item in inventory if item["id"] == "flask")
    assert not any(op["supported"] for op in flask_row["operations"] if op["id"] != "health_check")

    assert ops.post("/api/mobile/v1/services/watchdog_worker/start", json={"confirm": True}, headers=ops_headers).status_code == 403
    assert admin.post("/api/mobile/v1/services/watchdog_worker/start", json={}, headers=headers).status_code == 400
    assert admin.post("/api/mobile/v1/services/watchdog_worker/format-disk", json={"confirm": True}, headers=headers).status_code == 400
    try:
        started = admin.post("/api/mobile/v1/services/watchdog_worker/start", json={"confirm": True}, headers=headers)
        assert started.status_code == 200 and started.get_json()["data"]["status"] == "succeeded"
    finally:
        stopped = admin.post("/api/mobile/v1/services/watchdog_worker/stop", json={"confirm": True}, headers=headers)
    assert stopped.get_json()["data"]["status"] == "succeeded"
    unsupported = admin.post("/api/mobile/v1/services/flask/restart", json={"confirm": True}, headers=headers)
    assert unsupported.status_code == 409 and unsupported.get_json()["data"]["status"] == "unavailable"
    actions = [entry["action"] for entry in store.list_audit()]
    assert "service.start" in actions and "service.stop" in actions
