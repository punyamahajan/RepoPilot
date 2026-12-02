"""Route-level security regression tests for the whole Flask application.

Remote personas use a non-loopback Host (as through a reverse proxy or VPN) and a
temporary operations database, so no test account is written to the real state.
"""

from unittest.mock import patch

from flask import Flask
import pytest

from codeimpact.auth import AuthService, ROLE_PERMISSIONS
from codeimpact.operations import OperationalStore
from dashboard import security
from dashboard.app import OPS_AUTH, app

REMOTE = {"Host": "codeimpact.example", "REMOTE_ADDR": "10.8.0.5"}
LOCAL = {"Host": "127.0.0.1:5050", "REMOTE_ADDR": "127.0.0.1"}
COOKIE = "codeimpact_ops_session"

# (method, path, json body, permission). Bodies are deliberately invalid where an
# authorised call would otherwise start real work (analysis, clone, network).
LEGACY_ROUTES = [
    ("GET", "/api/benchmark/series", None, "insights.read"),
    ("GET", "/api/repository?repository=../outside", None, "repository.read"),
    ("POST", "/api/analyses", {}, "analysis.run"),
    ("POST", "/api/ask", {}, "analysis.run"),
    ("GET", "/api/jobs", None, "reports.read"),
    ("GET", "/api/jobs/missing", None, "reports.read"),
    ("GET", "/api/reports", None, "reports.read"),
    ("GET", "/api/reports/missing", None, "reports.read"),
    ("GET", "/api/reports/missing/markdown", None, "reports.read"),
    ("GET", "/api/watch", None, "monitoring.read"),
    ("POST", "/api/watch", {"repository": "../outside", "enabled": True}, "monitoring.write"),
    ("GET", "/api/llm/providers", None, "dashboard.read"),
    ("GET", "/api/llm/config", None, "dashboard.read"),
    ("POST", "/api/llm/config", {"provider": "not-a-provider"}, "llm.configure"),
    ("DELETE", "/api/llm/config", None, "llm.configure"),
    ("POST", "/api/llm/models", {"provider": "not-a-provider"}, "llm.configure"),
    ("POST", "/api/repositories/branches", {"url": "http://169.254.169.254/latest"}, "repository.manage"),
    ("GET", "/api/repositories/remote", None, "repository.read"),
    ("POST", "/api/repositories/remote", {"url": "file:///etc"}, "repository.manage"),
    ("DELETE", "/api/repositories/remote", {"repository": "../../"}, "repository.manage"),
]
ROLES = ("read_only", "operational", "administrator")


@pytest.fixture
def personas(tmp_path, monkeypatch):
    store = OperationalStore(tmp_path / "ops.sqlite3")
    monkeypatch.setattr(OPS_AUTH, "store", store)
    monkeypatch.setattr("dashboard.app.ALLOWED_HOSTS", {"codeimpact.example", "127.0.0.1", "localhost", "::1"})
    monkeypatch.delenv("CODEIMPACT_AUTH_MODE", raising=False)
    auth = AuthService(store)
    sessions = {}
    for role in ROLES:
        auth.create_user(f"user-{role}", f"{role} has a long password", role)
        sessions[role] = auth.login(f"user-{role}", f"{role} has a long password")
    return sessions


def call(method, path, body=None, *, environ=REMOTE, session=None, csrf=True, extra=None):
    client = app.test_client(use_cookies=False)
    headers = {"Host": environ["Host"], **(extra or {})}
    if session:
        headers["Cookie"] = f"{COOKIE}={session['session_token']}"
        if csrf:
            headers["X-CSRF-Token"] = session["csrf_token"]
    kwargs = {"json": body} if body is not None else {}
    return client.open(path, method=method, headers=headers,
                       environ_base={"REMOTE_ADDR": environ["REMOTE_ADDR"]}, **kwargs)


def test_every_registered_route_is_classified():
    unclassified = [
        f"{rule.rule} {sorted(rule.methods - {'HEAD', 'OPTIONS'})}"
        for rule in app.url_map.iter_rules()
        for method in rule.methods - {"HEAD", "OPTIONS"}
        if security.classify(rule.endpoint, method) is None
    ]
    assert unclassified == []


def test_unclassified_routes_fail_closed():
    probe = Flask(__name__)
    store_auth = AuthService.__new__(AuthService)
    security.install(probe, store_auth)

    @probe.get("/new-feature")
    def new_feature():
        return "should not be reachable"

    response = probe.test_client().get("/new-feature", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert response.status_code == 403 and response.get_json()["code"] == "unclassified_route"


@pytest.mark.parametrize("method,path,body,permission", LEGACY_ROUTES)
def test_remote_anonymous_access_is_refused(personas, method, path, body, permission):
    response = call(method, path, body)
    assert response.status_code == 401, (path, response.status_code)
    assert response.get_json()["code"] == "authentication_required"
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("method,path,body,permission", LEGACY_ROUTES)
def test_role_matrix_on_every_legacy_route(personas, role, method, path, body, permission):
    response = call(method, path, body, session=personas[role])
    if AuthService.role_allows(role, permission):
        assert response.status_code not in {401, 403}, (role, path, response.status_code, response.get_data(as_text=True)[:200])
    else:
        assert response.status_code == 403, (role, path, response.status_code)
        assert response.get_json()["code"] == "forbidden"


@pytest.mark.parametrize("method,path,body,permission", [r for r in LEGACY_ROUTES if r[0] != "GET"])
def test_remote_writes_require_the_sessions_csrf_token(personas, method, path, body, permission):
    admin = personas["administrator"]
    missing = call(method, path, body, session=admin, csrf=False)
    foreign = call(method, path, body, session=admin, csrf=False,
                   extra={"X-CSRF-Token": personas["operational"]["csrf_token"]})
    assert missing.status_code == 403 and missing.get_json()["code"] == "csrf_failed"
    assert foreign.status_code == 403 and foreign.get_json()["code"] == "csrf_failed"


def test_expected_role_boundaries_for_sensitive_capabilities():
    assert not AuthService.role_allows("operational", "llm.configure")  # API keys: administrators only
    assert not AuthService.role_allows("read_only", "analysis.run")
    assert not AuthService.role_allows("read_only", "repository.manage")
    assert AuthService.role_allows("operational", "analysis.run")
    assert AuthService.role_allows("read_only", "repository.read")
    assert ROLE_PERMISSIONS["administrator"] >= ROLE_PERMISSIONS["operational"] >= ROLE_PERMISSIONS["read_only"]


# --- Local trust boundary ---------------------------------------------------------------

def test_trusted_local_workflow_is_preserved(personas):
    for method, path, body, _ in LEGACY_ROUTES:
        response = call(method, path, body, environ=LOCAL)
        assert response.status_code not in {401, 403}, (path, response.status_code)


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "X-Real-IP", "X-Forwarded-Host"])
def test_a_local_reverse_proxy_cannot_masquerade_as_local(personas, header):
    response = call("GET", "/api/llm/config", environ=LOCAL, extra={header: "203.0.113.7"})
    assert response.status_code == 401


def test_loopback_client_with_a_public_host_is_not_local(personas):
    assert call("GET", "/api/jobs", environ={"Host": "codeimpact.example", "REMOTE_ADDR": "127.0.0.1"}).status_code == 401


def test_required_mode_disables_local_trust(personas, monkeypatch):
    monkeypatch.setenv("CODEIMPACT_AUTH_MODE", "required")
    assert call("GET", "/api/jobs", environ=LOCAL).status_code == 401
    assert call("GET", "/api/jobs", environ=LOCAL, session=personas["read_only"]).status_code == 200


def test_unknown_auth_mode_fails_closed(personas, monkeypatch):
    monkeypatch.setenv("CODEIMPACT_AUTH_MODE", "lol")
    assert call("GET", "/api/jobs", environ=LOCAL).status_code == 401


def test_local_cross_site_writes_are_refused(personas):
    response = call("POST", "/api/analyses", {}, environ=LOCAL, extra={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403 and response.get_json()["code"] == "cross_site"
    origin = call("POST", "/api/analyses", {}, environ=LOCAL, extra={"Origin": "https://evil.example"})
    assert origin.status_code == 403


# --- Bootstrap and privilege escalation ------------------------------------------------

@pytest.mark.parametrize("environ,extra", [
    (LOCAL, {"X-Forwarded-For": "203.0.113.7"}),
    ({"Host": "codeimpact.example", "REMOTE_ADDR": "127.0.0.1"}, {}),
    (REMOTE, {}),
])
def test_first_admin_bootstrap_cannot_be_reached_through_a_proxy(tmp_path, environ, extra):
    from dashboard.mobile_api import create_mobile_blueprint
    store = OperationalStore(tmp_path / "fresh.sqlite3")
    probe = Flask(__name__)
    probe.register_blueprint(create_mobile_blueprint(store, AuthService(store), state_dir=tmp_path,
                                                     repository_resolver=lambda v: tmp_path, evaluation_path=tmp_path / "x"))
    response = probe.test_client().post("/api/mobile/v1/auth/bootstrap",
                                        json={"username": "attacker", "password": "attacker password 1"},
                                        headers={"Host": environ["Host"], **extra},
                                        environ_base={"REMOTE_ADDR": environ["REMOTE_ADDR"]})
    assert response.status_code == 403 and store.user_count() == 0


def test_privilege_escalation_attempts_are_refused(personas):
    operator = personas["operational"]
    reader = personas["read_only"]
    mobile = "/api/mobile/v1"
    escalate = call("POST", f"{mobile}/users", {"username": "evil", "password": "a long password 123", "role": "administrator"},
                    environ=REMOTE, session=operator)
    assert escalate.status_code == 403
    me = operator["user"]["id"]
    assert call("POST", f"{mobile}/users/{me}/active", {"active": True}, session=operator).status_code == 403
    assert call("POST", "/api/llm/config", {"provider": "openai", "api_key": "sk-x"}, session=reader).status_code == 403
    assert call("POST", f"{mobile}/services/flask/restart", {"confirm": True}, session=operator).status_code == 403


def test_deactivated_or_revoked_sessions_lose_legacy_access(personas):
    reader = personas["read_only"]
    assert call("GET", "/api/jobs", session=reader).status_code == 200
    OPS_AUTH.store.set_user_active(reader["user"]["id"], False)
    assert call("GET", "/api/jobs", session=reader).status_code == 401
    admin = personas["administrator"]
    OPS_AUTH.logout(admin["session_token"])
    assert call("GET", "/api/jobs", session=admin).status_code == 401


def test_forged_cookie_is_rejected(personas):
    assert call("GET", "/api/jobs", session={"session_token": "forged", "csrf_token": "x"}).status_code == 401


# --- Page shell and response hardening ---------------------------------------------------

def test_remote_signed_out_page_contains_no_private_evidence(personas):
    remote = call("GET", "/").get_data(as_text=True)
    signed_in = call("GET", "/", session=personas["read_only"]).get_data(as_text=True)
    local = call("GET", "/", environ=LOCAL).get_data(as_text=True)
    assert 'data-restricted="true"' in remote
    assert 'id="commandCentre"' in remote and 'id="ccAuthDialog"' in remote
    assert 'data-restricted="false"' in signed_in and 'data-restricted="false"' in local
    assert "benchmark-matrix.csv" not in remote
    assert "const rawData = null" in remote


def test_security_headers_and_no_store_on_private_responses(personas):
    page = call("GET", "/")
    api_response = call("GET", "/api/jobs", session=personas["read_only"])
    for response in (page, api_response):
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["Cache-Control"] == "no-store"
    static = call("GET", "/static/command-centre.css")
    assert static.status_code == 200 and static.headers.get("Cache-Control") != "no-store"


def test_public_routes_expose_no_private_data(personas):
    for path in ("/health", "/ready", "/manifest.webmanifest", "/service-worker.js", "/offline"):
        response = call("GET", path)
        assert response.status_code in {200, 503}, path
        assert "password" not in response.get_data(as_text=True).lower()


@pytest.mark.parametrize("host,allowed", [("127.0.0.1", True), ("::1", True), ("localhost", True),
                                          ("0.0.0.0", False), ("192.168.1.20", False), ("codeimpact.example", False)])
def test_development_server_refuses_non_loopback_binds(monkeypatch, host, allowed):
    from dashboard.app import _development_bind_host
    monkeypatch.setenv("BIND_HOST", host)
    if allowed:
        assert _development_bind_host() == host
    else:
        with pytest.raises(SystemExit):
            _development_bind_host()


def test_dashboard_refuses_to_start_beside_another_server_on_its_port():
    import socket
    from dashboard.app import _ensure_port_free
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = listener.getsockname()[1]
        with pytest.raises(SystemExit, match="already in use"):
            _ensure_port_free("127.0.0.1", busy)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        unused = free.getsockname()[1]
    _ensure_port_free("127.0.0.1", unused)  # nothing listening: no error
