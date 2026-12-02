"""Command-centre API: users, RBAC/CSRF matrix, reports, notifications, targets, backups."""

import hashlib
import json

from flask import Flask
import pytest

from codeimpact.auth import AuthService
from codeimpact.operations import OperationalStore
from dashboard.mobile_api import create_mobile_blueprint

PREFIX = "/api/mobile/v1"
ADMIN_PASSWORD = "correct horse battery staple"


@pytest.fixture
def system(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEIMPACT_BACKUP_MIRROR_DIR", raising=False)
    return build(tmp_path)


def build(tmp_path):
    state = tmp_path / "state"
    store = OperationalStore(state / "operations.sqlite3")
    auth = AuthService(store)
    app = Flask(__name__)
    app.config.update(TESTING=True)

    def resolver(value):
        if value not in {".", "demo"}:
            raise ValueError("Choose an existing configured repository.")
        return tmp_path / value

    app.register_blueprint(
        create_mobile_blueprint(
            store, auth, state_dir=state, repository_resolver=resolver,
            evaluation_path=tmp_path / "evaluation.json",
        )
    )
    admin = app.test_client()
    assert admin.post(f"{PREFIX}/auth/bootstrap", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 201
    return {"app": app, "store": store, "auth": auth, "state": state, "admin": signed_in(app, "admin", ADMIN_PASSWORD)}


def signed_in(app, username, password):
    client = app.test_client()
    response = client.post(f"{PREFIX}/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.get_json()
    client.csrf = response.get_json()["data"]["csrf_token"]
    client.permissions = set(response.get_json()["data"]["permissions"])
    return client


def post(client, path, body=None, method="POST"):
    return client.open(f"{PREFIX}{path}", method=method, json=body if body is not None else {},
                       headers={"X-CSRF-Token": client.csrf})


def make_user(system, username, role):
    password = f"{username} has a long password"
    system["auth"].create_user(username, password, role)
    return signed_in(system["app"], username, password)


# --- Authentication and authorization ------------------------------------------------

READ_ROUTES = ["/overview", "/reports", "/metrics", "/monitoring/targets", "/monitoring/jobs",
               "/alerts", "/notifications", "/audit", "/backups", "/services", "/users",
               "/company/profiles"]


@pytest.mark.parametrize("route", READ_ROUTES)
def test_every_read_route_requires_a_session(system, route):
    response = system["app"].test_client().get(f"{PREFIX}{route}")
    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "authentication_required"
    assert response.headers["Cache-Control"] == "no-store"


def test_role_matrix_is_enforced_server_side(system):
    reader = make_user(system, "reader", "read_only")
    operator = make_user(system, "operator", "operational")
    admin = system["admin"]

    expectations = [
        # (client, method, path, expected status)
        (reader, "POST", "/backups", 403),
        (reader, "POST", "/monitoring/targets", 403),
        (reader, "GET", "/audit", 403),
        (reader, "GET", "/users", 403),
        (operator, "GET", "/users", 403),
        (operator, "GET", "/audit", 403),
        (operator, "POST", "/users", 403),
        (operator, "POST", "/services/flask/restart", 403),
        (admin, "GET", "/users", 200),
        (admin, "GET", "/audit", 200),
    ]
    for client, method, path, status in expectations:
        response = client.get(f"{PREFIX}{path}") if method == "GET" else post(client, path)
        assert response.status_code == status, (path, client.permissions, response.get_json())
    assert "users.manage" not in operator.permissions
    assert "backup.create" not in reader.permissions


def test_csrf_token_must_match_the_session(system):
    other = make_user(system, "operator", "operational")
    admin = system["admin"]
    stolen = admin.post(f"{PREFIX}/backups", headers={"X-CSRF-Token": other.csrf})
    missing = admin.post(f"{PREFIX}/backups")
    assert stolen.status_code == 403 and missing.status_code == 403
    assert stolen.get_json()["error"]["code"] == "csrf_failed"


def test_status_rotates_csrf_and_old_token_is_rejected(system):
    admin = system["admin"]
    old = admin.csrf
    fresh = admin.get(f"{PREFIX}/auth/status").get_json()["data"]["csrf_token"]
    assert fresh != old
    assert admin.post(f"{PREFIX}/backups", headers={"X-CSRF-Token": old}).status_code == 403
    assert admin.post(f"{PREFIX}/backups", headers={"X-CSRF-Token": fresh}).status_code == 201


def test_bootstrap_is_local_only_and_single_use(system):
    remote = system["app"].test_client().post(
        f"{PREFIX}/auth/bootstrap", json={"username": "x", "password": "a long enough password"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    again = system["app"].test_client().post(
        f"{PREFIX}/auth/bootstrap", json={"username": "second", "password": "a long enough password"}
    )
    assert remote.status_code == 403 and remote.get_json()["error"]["code"] == "local_only"
    assert again.status_code == 400 and "already initialized" in again.get_json()["error"]["message"]


def test_login_rate_limit(system):
    client = system["app"].test_client()
    remote = {"REMOTE_ADDR": "198.51.100.7"}  # fresh limiter bucket
    codes = [client.post(f"{PREFIX}/auth/login", json={"username": "admin", "password": "wrong password!!"},
                         environ_base=remote).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    # Even the correct password is refused while the bucket is exhausted.
    blocked = client.post(f"{PREFIX}/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD},
                          environ_base=remote)
    assert blocked.status_code == 429


# --- User and session management ------------------------------------------------------

def test_admin_manages_users_and_deactivation_revokes_sessions(system):
    admin = system["admin"]
    created = post(admin, "/users", {"username": "ops", "password": "ops has a long password", "role": "operational"})
    assert created.status_code == 201
    assert "password_hash" not in created.get_json()["data"]
    ops = signed_in(system["app"], "ops", "ops has a long password")
    assert ops.get(f"{PREFIX}/overview").status_code == 200

    listing = admin.get(f"{PREFIX}/users").get_json()["data"]
    row = next(item for item in listing["items"] if item["username"] == "ops")
    assert row["active_sessions"] == 1
    assert all("password_hash" not in item for item in listing["items"])

    assert post(admin, f"/users/{row['id']}/active", {"active": False}).status_code == 200
    assert ops.get(f"{PREFIX}/overview").status_code == 401
    with pytest.raises(AssertionError):
        signed_in(system["app"], "ops", "ops has a long password")

    assert post(admin, f"/users/{row['id']}/active", {"active": True}).status_code == 200
    again = signed_in(system["app"], "ops", "ops has a long password")
    assert post(admin, f"/users/{row['id']}/revoke-sessions").get_json()["data"]["revoked"] == 1
    assert again.get(f"{PREFIX}/overview").status_code == 401

    actions = [entry["action"] for entry in admin.get(f"{PREFIX}/audit").get_json()["data"]["items"]]
    assert {"user.create", "user.deactivate", "user.activate", "user.revoke_sessions"} <= set(actions)


def test_user_management_validation_and_lockout_protection(system):
    admin = system["admin"]
    status = admin.get(f"{PREFIX}/auth/status").get_json()["data"]
    me = status["user"]["id"]
    admin.csrf = status["csrf_token"]  # /auth/status rotates the CSRF token
    assert post(admin, f"/users/{me}/active", {"active": False}).status_code == 400
    assert post(admin, "/users", {"username": "x", "password": "short", "role": "operational"}).status_code == 400
    assert post(admin, "/users", {"username": "y", "password": "a long enough password", "role": "root"}).status_code == 400
    assert post(admin, "/users/nope/active", {"active": False}).status_code == 404
    with pytest.raises(ValueError, match="last active administrator"):
        system["store"].set_user_active(me, False)


# --- Reports ----------------------------------------------------------------------------

def test_report_history_reads_real_files_and_reports_skipped_ones(system):
    reports = system["state"] / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    for index in range(3):
        (reports / f"r{index}.json").write_text(json.dumps({
            "id": f"r{index}", "created_at": f"2026-12-0{index + 1}T00:00:00+00:00",
            "summary": f"Report {index}", "risk": "Low", "repository": "demo",
            "changed_files": ["a.py"], "affected": [], "recommended_tests": [],
            "duration_seconds": 1.5, "coverage": {"files": 3},
            "ai": {"status": "disabled", "findings": []},
        }), encoding="utf-8")
    (reports / "broken.json").write_text("{not json", encoding="utf-8")

    data = system["admin"].get(f"{PREFIX}/reports?limit=2").get_json()["data"]
    assert data["available"] is True
    assert data["total"] == 3
    assert [item["id"] for item in data["items"]] == ["r2", "r1"]  # newest first, limited
    assert data["data_quality"]["read_errors"] == 1
    assert system["admin"].get(f"{PREFIX}/reports?limit=0").status_code == 400
    assert system["admin"].get(f"{PREFIX}/reports?limit=abc").status_code == 400


def test_report_history_distinguishes_missing_storage(system):
    data = system["admin"].get(f"{PREFIX}/reports").get_json()["data"]
    assert data == {**data, "available": False, "storage_status": "missing", "items": []}


# --- Notifications ----------------------------------------------------------------------

def test_broadcast_notifications_are_read_per_user(system):
    store = system["store"]
    reader = make_user(system, "reader", "read_only")
    store.create_alert(severity="high", category="test", title="Disk", message="m", source="t")

    admin_view = system["admin"].get(f"{PREFIX}/notifications").get_json()["data"]
    assert admin_view["unread"] == 1 and admin_view["push"]["configured"] is False
    notification_id = admin_view["items"][0]["id"]
    assert post(system["admin"], f"/notifications/{notification_id}/read").get_json()["data"]["unread"] == 0

    # Reading as the administrator must not mark it read for anyone else.
    assert reader.get(f"{PREFIX}/notifications").get_json()["data"]["unread"] == 1
    assert post(reader, "/notifications/999999/read").status_code == 404


def test_alert_deduplication_keeps_one_active_alert(system):
    store = system["store"]
    first = store.create_alert(severity="high", category="x", title="Same", message="1", source="s", deduplicate=True)
    second = store.create_alert(severity="high", category="x", title="Same", message="2", source="s", deduplicate=True)
    assert first["id"] == second["id"] and second["message"] == "2"
    admin_id = store.find_user("admin")["id"]
    store.resolve_alert(first["id"], admin_id)
    third = store.create_alert(severity="high", category="x", title="Same", message="3", source="s", deduplicate=True)
    assert third["id"] != first["id"]


# --- Monitoring targets -----------------------------------------------------------------

def test_targets_can_be_paused_resumed_and_removed_with_validation(system):
    operator = make_user(system, "operator", "operational")
    reader = make_user(system, "reader", "read_only")
    target = post(operator, "/monitoring/targets", {"name": "Demo", "repository": "demo"}).get_json()["data"]
    path = f"/monitoring/targets/{target['id']}"

    assert post(operator, path, {"enabled": False}, method="PATCH").get_json()["data"]["enabled"] == 0
    assert post(operator, path, {"enabled": "no"}, method="PATCH").status_code == 400
    assert post(operator, path, {"enabled": True, "repository": "../"}, method="PATCH").status_code == 400
    assert post(reader, path, {"enabled": True}, method="PATCH").status_code == 403

    job, created = system["store"].enqueue_watchdog_job(target["id"], "a" * 40, ["x.py"])
    assert created
    system["store"].claim_watchdog_job("worker-1")
    assert post(operator, path, method="DELETE").status_code == 409
    system["store"].complete_watchdog_job(job["id"], report_id="r1")
    assert post(operator, path, method="DELETE").status_code == 200
    assert post(operator, path, method="DELETE").status_code == 404


# --- Backups ----------------------------------------------------------------------------

def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_restore_test_is_isolated_from_the_live_database(system):
    admin = system["admin"]
    backup = post(admin, "/backups").get_json()["data"]
    live = system["store"].path
    before_users = system["store"].user_count()
    result = post(admin, f"/backups/{backup['id']}/test-restore").get_json()["data"]
    assert result["database"] == "ok"
    assert system["store"].user_count() == before_users
    assert system["store"].health()["available"]
    assert live.exists()
    assert backup["mirror"] == {"configured": False}
    status = admin.get(f"{PREFIX}/backups").get_json()["data"]["mirror"]
    assert status["configured"] is False and "this host only" in status["detail"]


def test_backup_mirror_copy_is_checksum_verified(tmp_path, monkeypatch):
    mirror = tmp_path / "mirror"
    monkeypatch.setenv("CODEIMPACT_BACKUP_MIRROR_DIR", str(mirror))
    system = build(tmp_path)
    backup = post(system["admin"], "/backups").get_json()["data"]
    copied = mirror / backup["filename"]
    assert backup["mirror"]["verified"] is True
    assert _sha(copied) == backup["sha256"]
    assert system["admin"].get(f"{PREFIX}/backups").get_json()["data"]["mirror"]["reachable"] is True


def test_backup_mirror_failure_alerts_but_keeps_local_backup(tmp_path, monkeypatch):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("file in the way", encoding="utf-8")
    monkeypatch.setenv("CODEIMPACT_BACKUP_MIRROR_DIR", str(blocked))
    system = build(tmp_path)
    response = post(system["admin"], "/backups")
    backup = response.get_json()["data"]
    assert response.status_code == 201 and backup["status"] == "completed"
    assert backup["mirror"]["verified"] is False
    titles = [alert["title"] for alert in system["store"].list_alerts()]
    assert "Backup mirror copy failed" in titles


def test_mirror_cannot_be_inside_primary_backups(tmp_path):
    from codeimpact.backup import BackupManager
    store = OperationalStore(tmp_path / "s" / "operations.sqlite3")
    with pytest.raises(ValueError):
        BackupManager(store, tmp_path / "s", tmp_path / "b", mirror_directory=tmp_path / "b" / "copy")


def test_api_errors_are_structured_and_unknown_backup_ids_rejected(system):
    response = post(system["admin"], "/backups/../../etc/verify")
    assert response.status_code in {400, 404}
    bad = post(system["admin"], "/backups/does-not-exist/verify")
    assert bad.status_code == 400
    body = bad.get_json()
    assert set(body) == {"error", "request_id"} and body["error"]["code"] == "backup_invalid"


def test_login_rate_limit_is_shared_by_every_web_container(tmp_path):
    """Two app instances on one database (two load-balanced containers) share one limit."""
    state = tmp_path / "shared"
    first, second = build(state.parent / "a"), None
    # Point a second, independent app at the SAME database to mimic a second container.
    store = OperationalStore(state.parent / "a" / "state" / "operations.sqlite3")
    other = Flask("second-container")
    other.register_blueprint(create_mobile_blueprint(store, AuthService(store), state_dir=state.parent / "a" / "state",
                                                     repository_resolver=lambda v: tmp_path, evaluation_path=tmp_path / "e"))
    remote = {"REMOTE_ADDR": "198.51.100.9"}
    wrong = {"username": "admin", "password": "wrong password!!"}
    codes = []
    for index in range(6):
        app = first["app"] if index % 2 == 0 else other
        codes.append(app.test_client().post(f"{PREFIX}/auth/login", json=wrong, environ_base=remote).status_code)
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_rate_limit_window_expires(tmp_path):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    assert all(store.allow_attempt("k", attempts=2, window_seconds=60, now=1000 + i) for i in range(2))
    assert store.allow_attempt("k", attempts=2, window_seconds=60, now=1010) is False
    assert store.allow_attempt("k", attempts=2, window_seconds=60, now=1100) is True  # window passed
    assert store.allow_attempt("other", attempts=2, window_seconds=60, now=1010) is True
