"""Contract, authentication, authorization, and validation tests for the Flask adapter."""

from pathlib import Path

from flask import Flask
import pytest

from codeimpact.auth import AuthService
from codeimpact.operations import OperationalStore
from dashboard.mobile_api import create_mobile_blueprint


@pytest.fixture
def api(tmp_path):
    store = OperationalStore(tmp_path / "state" / "operations.sqlite3")
    auth = AuthService(store)
    app = Flask(__name__)
    app.config.update(TESTING=True)

    def resolver(value):
        if value not in {".", "demo"}:
            raise ValueError("Choose an existing configured repository.")
        return tmp_path / value

    app.register_blueprint(
        create_mobile_blueprint(
            store,
            auth,
            state_dir=tmp_path / "state",
            repository_resolver=resolver,
            evaluation_path=tmp_path / "evaluation.json",
        )
    )
    return app.test_client(), store, auth


def bootstrap(client):
    response = client.post(
        "/api/mobile/v1/auth/bootstrap",
        json={"username": "admin", "password": "correct horse battery staple"},
    )
    assert response.status_code == 201
    return response.get_json()["data"]


def login(client, username="admin", password="correct horse battery staple"):
    response = client.post(
        "/api/mobile/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200
    return response.get_json()["data"]


def test_authentication_bootstrap_session_refresh_and_logout(api):
    client, _, _ = api

    assert client.get("/api/mobile/v1/overview").status_code == 401
    bootstrap(client)
    credentials = login(client)
    status = client.get("/api/mobile/v1/auth/status")

    assert credentials["user"]["role"] == "administrator"
    assert status.get_json()["data"]["authenticated"] is True
    refreshed_csrf = status.get_json()["data"]["csrf_token"]
    logout = client.post(
        "/api/mobile/v1/auth/logout", headers={"X-CSRF-Token": refreshed_csrf}
    )
    assert logout.status_code == 204
    assert client.get("/api/mobile/v1/overview").status_code == 401


def test_mutations_require_csrf_and_explicit_role_permission(api):
    client, _, auth = api
    bootstrap(client)
    auth.create_user("reader", "a secure reader password", "read_only")
    reader = login(client, "reader", "a secure reader password")

    assert client.get("/api/mobile/v1/overview").status_code == 200
    no_csrf = client.post(
        "/api/mobile/v1/monitoring/targets", json={"name": "Demo", "repository": "demo"}
    )
    forbidden = client.post(
        "/api/mobile/v1/monitoring/targets",
        json={"name": "Demo", "repository": "demo"},
        headers={"X-CSRF-Token": reader["csrf_token"]},
    )

    assert no_csrf.status_code == 403
    assert no_csrf.get_json()["error"]["code"] == "csrf_failed"
    assert forbidden.status_code == 403
    assert forbidden.get_json()["error"]["code"] == "forbidden"


def test_operator_can_register_only_server_validated_monitoring_targets(api):
    client, _, auth = api
    bootstrap(client)
    auth.create_user("operator", "a secure operator password", "operational")
    credentials = login(client, "operator", "a secure operator password")
    headers = {"X-CSRF-Token": credentials["csrf_token"]}

    created = client.post(
        "/api/mobile/v1/monitoring/targets",
        json={"name": "Demo", "repository": "demo"},
        headers=headers,
    )
    escaped = client.post(
        "/api/mobile/v1/monitoring/targets",
        json={"name": "Escape", "repository": "../"},
        headers=headers,
    )

    assert created.status_code == 201
    assert created.get_json()["data"]["repository"] == "demo"
    assert escaped.status_code == 400
    assert "configured repository" in escaped.get_json()["error"]["message"]


def test_company_and_roi_endpoints_preserve_estimate_labels(api):
    client, _, _ = api
    bootstrap(client)
    credentials = login(client)
    headers = {"X-CSRF-Token": credentials["csrf_token"]}

    profile = client.post(
        "/api/mobile/v1/company/fit", json={"profile": "startup"}, headers=headers
    )
    roi = client.post(
        "/api/mobile/v1/company/roi",
        json={"parameters": {}, "scenario": "expected", "currency": "USD"},
        headers=headers,
    )

    assert profile.get_json()["data"]["fit"]["classification"] == "illustrative_fit_estimate"
    assert roi.get_json()["data"]["classification"] == "illustrative_roi_estimate"
    assert profile.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in profile.headers["Content-Security-Policy"]


def test_api_returns_consistent_validation_and_request_size_errors(api):
    client, _, _ = api
    bootstrap(client)
    credentials = login(client)
    headers = {"X-CSRF-Token": credentials["csrf_token"]}

    invalid = client.post(
        "/api/mobile/v1/company/roi", json={"currency": "EUR"}, headers=headers
    )
    too_large = client.post(
        "/api/mobile/v1/company/roi",
        data=b"x" * 1_000_001,
        content_type="application/json",
        headers=headers,
    )

    assert invalid.status_code == 400
    assert invalid.get_json()["error"]["code"] == "validation_error"
    assert too_large.status_code == 413
    assert too_large.get_json()["error"]["code"] == "request_too_large"


def test_admin_can_create_verify_and_restore_test_a_real_backup(api):
    client, _, _ = api
    bootstrap(client)
    credentials = login(client)
    headers = {"X-CSRF-Token": credentials["csrf_token"]}

    created = client.post("/api/mobile/v1/backups", headers=headers)
    backup_id = created.get_json()["data"]["id"]
    verified = client.post(f"/api/mobile/v1/backups/{backup_id}/verify", headers=headers)
    restored = client.post(
        f"/api/mobile/v1/backups/{backup_id}/test-restore", headers=headers
    )

    assert created.status_code == 201
    assert verified.get_json()["data"]["valid"] is True
    assert restored.get_json()["data"]["database"] == "ok"


def test_service_inventory_is_real_and_unconfigured_controls_are_honest(api):
    client, _, _ = api
    bootstrap(client)
    credentials = login(client)
    headers = {"X-CSRF-Token": credentials["csrf_token"]}

    inventory = client.get("/api/mobile/v1/services")
    control = client.post(
        "/api/mobile/v1/services/watchdog_worker/restart",
        json={"confirm": True},
        headers=headers,
    )

    ids = {item["id"] for item in inventory.get_json()["data"]["items"]}
    assert {"flask", "operational_database", "watchdog_worker", "backup"} <= ids
    assert control.status_code == 409
    assert control.get_json()["data"]["status"] == "unavailable"
