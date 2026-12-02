"""Authentication and role-policy tests without Flask globals."""

from datetime import timedelta

import pytest

from codeimpact.auth import AuthService
from codeimpact.operations import OperationalStore


@pytest.fixture
def auth(tmp_path):
    return AuthService(OperationalStore(tmp_path / "operations.sqlite3"), session_ttl=timedelta(minutes=5))


def test_bootstrap_login_csrf_and_logout(auth):
    admin = auth.bootstrap("admin", "correct horse battery staple")
    credentials = auth.login("ADMIN", "correct horse battery staple")

    session = auth.authenticate(credentials["session_token"])

    assert admin == {"id": session["user_id"], "username": "admin", "role": "administrator"}
    assert "password_hash" not in credentials["user"]
    assert auth.verify_csrf(session, credentials["csrf_token"]) is True
    assert auth.verify_csrf(session, "wrong") is False
    auth.logout(credentials["session_token"])
    assert auth.authenticate(credentials["session_token"]) is None


def test_bootstrap_is_one_time_and_password_policy_is_enforced(auth):
    with pytest.raises(ValueError, match="at least 12"):
        auth.bootstrap("admin", "short")

    auth.bootstrap("admin", "a sufficiently long password")
    with pytest.raises(ValueError, match="already initialized"):
        auth.bootstrap("other", "another sufficiently long password")


def test_invalid_login_does_not_reveal_whether_user_exists(auth):
    auth.bootstrap("admin", "correct horse battery staple")

    with pytest.raises(ValueError, match="Invalid username or password"):
        auth.login("admin", "totally incorrect password")
    with pytest.raises(ValueError, match="Invalid username or password"):
        auth.login("missing", "totally incorrect password")


def test_role_matrix_requires_explicit_permission(auth):
    auth.bootstrap("admin", "correct horse battery staple")
    operator = auth.create_user("operator", "another secure password", "operational")
    reader = auth.create_user("reader", "yet another password", "read_only")

    assert auth.role_allows("administrator", "restore") is True
    assert auth.role_allows(operator["role"], "monitoring.write") is True
    assert auth.role_allows(operator["role"], "restore") is False
    assert auth.role_allows(reader["role"], "reports.read") is True
    assert auth.role_allows(reader["role"], "monitoring.write") is False
    assert auth.role_allows("unknown", "reports.read") is False
