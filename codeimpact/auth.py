"""Framework-neutral password, session, CSRF, and role policy services."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

from .operations import OperationalStore, ROLES


SESSION_BYTES = 32
_USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_DUMMY_PASSWORD_HASH = generate_password_hash("not-a-real-account-password", method="scrypt")

ALL_PERMISSIONS = frozenset(
    {
        "dashboard.read",
        "reports.read",
        "insights.read",
        "monitoring.read",
        "monitoring.write",
        "alerts.read",
        "alerts.write",
        "services.read",
        "services.health",
        "services.control",
        "backup.read",
        "backup.create",
        "backup.verify",
        "restore",
        "users.manage",
        "audit.read",
        "repository.read",
        "repository.manage",
        "analysis.run",
        "llm.configure",
    }
)
ROLE_PERMISSIONS = {
    "administrator": ALL_PERMISSIONS,
    "operational": frozenset(
        permission
        for permission in ALL_PERMISSIONS
        if permission
        not in {"services.control", "restore", "users.manage", "audit.read", "llm.configure"}
    ),
    "read_only": frozenset(
        {
            "dashboard.read",
            "reports.read",
            "insights.read",
            "monitoring.read",
            "alerts.read",
            "services.read",
            "backup.read",
            "repository.read",
        }
    ),
}


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {key: user[key] for key in ("id", "username", "role")}


class AuthService:
    """Authentication logic shared by HTTP adapters and tests."""

    def __init__(self, store: OperationalStore, *, session_ttl: timedelta = timedelta(hours=8)):
        if session_ttl <= timedelta(0) or session_ttl > timedelta(days=30):
            raise ValueError("session_ttl must be between zero and 30 days.")
        self.store = store
        self.session_ttl = session_ttl

    @staticmethod
    def _validate_username(username: object) -> str:
        if not isinstance(username, str) or not _USERNAME.fullmatch(username.strip()):
            raise ValueError("Username may contain letters, numbers, dot, underscore, and hyphen.")
        return username.strip()

    @staticmethod
    def _validate_password(password: object) -> str:
        if not isinstance(password, str) or len(password) < 12:
            raise ValueError("Password must contain at least 12 characters.")
        if len(password) > 512:
            raise ValueError("Password must contain at most 512 characters.")
        return password

    def bootstrap(self, username: object, password: object) -> dict[str, Any]:
        username_value = self._validate_username(username)
        password_value = self._validate_password(password)
        user = self.store.create_initial_administrator(
            username_value,
            generate_password_hash(password_value, method="scrypt"),
        )
        return _public_user(user)

    def create_user(self, username: object, password: object, role: object) -> dict[str, Any]:
        username_value = self._validate_username(username)
        password_value = self._validate_password(password)
        if not isinstance(role, str) or role not in ROLES:
            raise ValueError(f"role must be one of: {', '.join(ROLES)}.")
        user = self.store.create_user(
            username_value,
            generate_password_hash(password_value, method="scrypt"),
            role,
        )
        return _public_user(user)

    def set_password(self, username: object, password: object) -> dict[str, Any]:
        user = self.store.find_user(self._validate_username(username))
        if user is None:
            raise ValueError("User not found.")
        self.store.set_password_hash(
            user["id"], generate_password_hash(self._validate_password(password), method="scrypt")
        )
        return _public_user(user)

    def login(self, username: object, password: object) -> dict[str, Any]:
        # Invalid-looking credentials follow the same public error path.
        username_value = username.strip() if isinstance(username, str) else ""
        password_value = password if isinstance(password, str) else ""
        user = self.store.find_user(username_value) if username_value else None
        password_hash = user["password_hash"] if user else _DUMMY_PASSWORD_HASH
        valid = check_password_hash(password_hash, password_value)
        if not valid or user is None or not user["active"]:
            raise ValueError("Invalid username or password.")

        session_token = secrets.token_urlsafe(SESSION_BYTES)
        csrf_token = secrets.token_urlsafe(SESSION_BYTES)
        expires = datetime.now(timezone.utc) + self.session_ttl
        self.store.create_session(
            _hash_secret(session_token),
            user["id"],
            _hash_secret(csrf_token),
            expires.isoformat(),
        )
        self.store.mark_login(user["id"])
        return {
            "session_token": session_token,
            "csrf_token": csrf_token,
            "expires_at": expires.isoformat(),
            "user": _public_user(user),
        }

    def authenticate(self, session_token: object) -> dict[str, Any] | None:
        if not isinstance(session_token, str) or not session_token:
            return None
        session = self.store.get_session(_hash_secret(session_token))
        if session is None:
            return None
        return {
            "session_hash": session["id_hash"],
            "user_id": session["user_id"],
            "username": session["username"],
            "role": session["role"],
            "csrf_hash": session["csrf_hash"],
            "expires_at": session["expires_at"],
        }

    @staticmethod
    def verify_csrf(session: dict[str, Any], csrf_token: object) -> bool:
        if not isinstance(csrf_token, str) or not csrf_token:
            return False
        return hmac.compare_digest(session["csrf_hash"], _hash_secret(csrf_token))

    def logout(self, session_token: object) -> None:
        if isinstance(session_token, str) and session_token:
            self.store.revoke_session(_hash_secret(session_token))

    def refresh_csrf(self, session: dict[str, Any]) -> str:
        token = secrets.token_urlsafe(SESSION_BYTES)
        if not self.store.rotate_session_csrf(session["session_hash"], _hash_secret(token)):
            raise ValueError("Session is no longer active.")
        session["csrf_hash"] = _hash_secret(token)
        return token

    @staticmethod
    def role_allows(role: object, permission: object) -> bool:
        return (
            isinstance(role, str)
            and isinstance(permission, str)
            and permission in ROLE_PERMISSIONS.get(role, frozenset())
        )
