"""Persistent operational state for the unified CodeImpact application.

The analysis engine remains the source of analysis truth.  This SQLite store holds
only operational state: identities and sessions, monitoring jobs, alerts,
notifications, audit events, service operations, and backup metadata.  Connections
are short-lived so the store is safe to use from Flask request and worker threads.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator
import uuid


ROLES = ("administrator", "operational", "read_only")
JOB_STATES = ("queued", "running", "retrying", "succeeded", "failed", "cancelled")
SEVERITIES = ("info", "low", "medium", "high", "critical")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class OperationalStore:
    """Small transactional SQLite repository with an idempotent schema."""

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '1');

                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('administrator','operational','read_only')),
                    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
                    created_at TEXT NOT NULL,
                    last_login_at TEXT
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    id_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    csrf_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

                CREATE TABLE IF NOT EXISTS monitoring_targets (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    repository TEXT NOT NULL UNIQUE,
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                    last_commit TEXT,
                    last_scan_at TEXT,
                    last_success_at TEXT,
                    latest_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watchdog_jobs (
                    id TEXT PRIMARY KEY,
                    target_id TEXT NOT NULL REFERENCES monitoring_targets(id) ON DELETE CASCADE,
                    commit_sha TEXT NOT NULL,
                    changed_files_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','running','retrying','succeeded','failed','cancelled')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    next_attempt_at TEXT NOT NULL,
                    worker_id TEXT,
                    external_job_id TEXT,
                    report_id TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    UNIQUE(target_id, commit_sha)
                );
                CREATE INDEX IF NOT EXISTS idx_watchdog_ready
                    ON watchdog_jobs(status, next_attempt_at, created_at);

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    severity TEXT NOT NULL CHECK(severity IN ('info','low','medium','high','critical')),
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    acknowledged_at TEXT,
                    acknowledged_by TEXT REFERENCES users(id),
                    resolved_at TEXT,
                    resolved_by TEXT REFERENCES users(id)
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
                    alert_id INTEGER REFERENCES alerts(id) ON DELETE SET NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    read_at TEXT
                );

                CREATE TABLE IF NOT EXISTS auth_attempts (
                    key TEXT NOT NULL,
                    attempted_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_auth_attempts_key ON auth_attempts(key, attempted_at);

                CREATE TABLE IF NOT EXISTS qa_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question TEXT NOT NULL,
                    repository TEXT NOT NULL,
                    asked_by TEXT,
                    status TEXT NOT NULL,
                    answers_json TEXT NOT NULL,
                    sources_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_qa_history_created ON qa_history(created_at);

                CREATE TABLE IF NOT EXISTS notification_deliveries (
                    notification_id INTEGER NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('delivered','retrying','failed','skipped')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (notification_id, channel)
                );

                CREATE TABLE IF NOT EXISTS notification_reads (
                    notification_id INTEGER NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    read_at TEXT NOT NULL,
                    PRIMARY KEY (notification_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                    action TEXT NOT NULL,
                    object_type TEXT NOT NULL,
                    object_id TEXT,
                    outcome TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    remote_addr TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS worker_leases (
                    name TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS backups (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    size_bytes INTEGER,
                    sha256 TEXT,
                    manifest_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    verified_at TEXT,
                    restore_tested_at TEXT
                );

                CREATE TABLE IF NOT EXISTS service_operations (
                    id TEXT PRIMARY KEY,
                    service_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL,
                    requested_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                    detail TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def health(self) -> dict[str, Any]:
        try:
            with self._connect() as connection:
                integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
                version = connection.execute(
                    "SELECT value FROM schema_meta WHERE key='schema_version'"
                ).fetchone()[0]
            return {"available": integrity == "ok", "integrity": integrity, "schema_version": version}
        except sqlite3.Error as exc:
            return {"available": False, "error": str(exc)[:300]}

    # Identities and server-side sessions -------------------------------------------------
    def user_count(self) -> int:
        with self._connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def create_user(self, username: str, password_hash: str, role: str) -> dict[str, Any]:
        username = username.strip()
        if not username or len(username) > 80:
            raise ValueError("username must contain 1 to 80 characters.")
        if role not in ROLES:
            raise ValueError(f"role must be one of: {', '.join(ROLES)}.")
        if not password_hash:
            raise ValueError("password_hash is required.")
        user_id, created_at = uuid.uuid4().hex, _now()
        try:
            with self.transaction(immediate=True) as connection:
                connection.execute(
                    "INSERT INTO users(id,username,password_hash,role,created_at) VALUES (?,?,?,?,?)",
                    (user_id, username, password_hash, role, created_at),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("A user with that username already exists.") from exc
        return self.get_user(user_id)  # type: ignore[return-value]

    def create_initial_administrator(self, username: str, password_hash: str) -> dict[str, Any]:
        """Atomically create the only permitted bootstrap identity."""
        username = username.strip()
        if not username or len(username) > 80:
            raise ValueError("username must contain 1 to 80 characters.")
        user_id, created_at = uuid.uuid4().hex, _now()
        with self.transaction(immediate=True) as connection:
            if connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
                raise ValueError("Authentication is already initialized.")
            connection.execute(
                "INSERT INTO users(id,username,password_hash,role,created_at) VALUES (?,?,?,?,?)",
                (user_id, username, password_hash, "administrator", created_at),
            )
        return self.get_user(user_id)  # type: ignore[return-value]

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())

    def find_user(self, username: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(
                connection.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", (username.strip(),)).fetchone()
            )

    def mark_login(self, user_id: str) -> None:
        with self.transaction() as connection:
            connection.execute("UPDATE users SET last_login_at=? WHERE id=?", (_now(), user_id))

    def create_session(
        self, id_hash: str, user_id: str, csrf_hash: str, expires_at: str
    ) -> None:
        with self.transaction(immediate=True) as connection:
            connection.execute(
                "INSERT INTO sessions(id_hash,user_id,csrf_hash,created_at,expires_at) VALUES (?,?,?,?,?)",
                (id_hash, user_id, csrf_hash, _now(), expires_at),
            )

    def get_session(self, id_hash: str, *, now: str | None = None) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(
                connection.execute(
                    """SELECT s.*, u.username, u.role FROM sessions s
                       JOIN users u ON u.id=s.user_id
                       WHERE s.id_hash=? AND s.revoked_at IS NULL AND s.expires_at>?
                         AND u.active=1""",
                    (id_hash, now or _now()),
                ).fetchone()
            )

    def revoke_session(self, id_hash: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE sessions SET revoked_at=COALESCE(revoked_at,?) WHERE id_hash=?",
                (_now(), id_hash),
            )

    def rotate_session_csrf(self, id_hash: str, csrf_hash: str) -> bool:
        with self.transaction() as connection:
            cursor = connection.execute(
                "UPDATE sessions SET csrf_hash=? WHERE id_hash=? AND revoked_at IS NULL",
                (csrf_hash, id_hash),
            )
            return cursor.rowcount == 1

    def revoke_user_sessions(self, user_id: str) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                "UPDATE sessions SET revoked_at=COALESCE(revoked_at,?) WHERE user_id=? AND revoked_at IS NULL",
                (_now(), user_id),
            )
            return cursor.rowcount

    def list_users(self) -> list[dict[str, Any]]:
        """Return identities without password hashes, plus active-session counts."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT u.id, u.username, u.role, u.active, u.created_at, u.last_login_at,
                          (SELECT COUNT(*) FROM sessions s
                            WHERE s.user_id=u.id AND s.revoked_at IS NULL AND s.expires_at>?) AS active_sessions
                   FROM users u ORDER BY u.created_at ASC""",
                (_now(),),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_password_hash(self, user_id: str, password_hash: str) -> bool:
        """Replace a password and revoke the user's sessions in one transaction."""
        if not password_hash:
            raise ValueError("password_hash is required.")
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash, user_id))
            if cursor.rowcount != 1:
                return False
            connection.execute(
                "UPDATE sessions SET revoked_at=COALESCE(revoked_at,?) WHERE user_id=? AND revoked_at IS NULL",
                (_now(), user_id),
            )
        return True

    def active_administrator_count(self) -> int:
        with self._connect() as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) FROM users WHERE role='administrator' AND active=1"
                ).fetchone()[0]
            )

    def set_user_active(self, user_id: str, active: bool) -> bool:
        """Activate or deactivate a user; deactivation revokes every live session."""
        if not isinstance(active, bool):
            raise ValueError("active must be a boolean.")
        with self.transaction(immediate=True) as connection:
            user = connection.execute("SELECT role, active FROM users WHERE id=?", (user_id,)).fetchone()
            if user is None:
                return False
            if not active and user["role"] == "administrator" and user["active"]:
                remaining = connection.execute(
                    "SELECT COUNT(*) FROM users WHERE role='administrator' AND active=1 AND id<>?",
                    (user_id,),
                ).fetchone()[0]
                if remaining == 0:
                    raise ValueError("The last active administrator cannot be deactivated.")
            connection.execute("UPDATE users SET active=? WHERE id=?", (int(active), user_id))
            if not active:
                connection.execute(
                    "UPDATE sessions SET revoked_at=COALESCE(revoked_at,?) WHERE user_id=? AND revoked_at IS NULL",
                    (_now(), user_id),
                )
        return True

    # Alerts, notifications and audit -----------------------------------------------------
    def create_alert(
        self,
        *,
        severity: str,
        category: str,
        title: str,
        message: str,
        source: str,
        deduplicate: bool = False,
    ) -> dict[str, Any]:
        """Record an alert and its notification.

        With ``deduplicate=True`` an identical unresolved alert (same category, title and
        source) is returned instead of creating another, so a condition that persists
        across worker iterations produces one actionable alert rather than a flood.
        """
        if severity not in SEVERITIES:
            raise ValueError(f"severity must be one of: {', '.join(SEVERITIES)}.")
        if not all(isinstance(value, str) and value.strip() for value in (category, title, message, source)):
            raise ValueError("Alert category, title, message, and source are required.")
        created_at = _now()
        with self.transaction(immediate=True) as connection:
            if deduplicate:
                existing = connection.execute(
                    """SELECT id FROM alerts WHERE category=? AND title=? AND source=?
                         AND resolved_at IS NULL ORDER BY id DESC LIMIT 1""",
                    (category.strip(), title.strip()[:200], source.strip()[:100]),
                ).fetchone()
                if existing is not None:
                    alert_id = existing["id"]
                    connection.execute(
                        "UPDATE alerts SET message=? WHERE id=?", (message.strip()[:2000], alert_id)
                    )
                    return dict(
                        connection.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()
                    )
            cursor = connection.execute(
                "INSERT INTO alerts(severity,category,title,message,source,created_at) VALUES (?,?,?,?,?,?)",
                (severity, category.strip(), title.strip()[:200], message.strip()[:2000], source.strip()[:100], created_at),
            )
            alert_id = cursor.lastrowid
            connection.execute(
                "INSERT INTO notifications(user_id,alert_id,severity,title,message,created_at) VALUES (NULL,?,?,?,?,?)",
                (alert_id, severity, title.strip()[:200], message.strip()[:2000], created_at),
            )
        return self.get_alert(int(alert_id))  # type: ignore[return-value]

    def get_alert(self, alert_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(connection.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone())

    def list_alerts(self, *, limit: int = 50, active_only: bool = False) -> list[dict[str, Any]]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        where = "WHERE resolved_at IS NULL" if active_only else ""
        with self._connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    f"SELECT * FROM alerts {where} ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            ]

    def acknowledge_alert(self, alert_id: int, user_id: str) -> bool:
        with self.transaction() as connection:
            cursor = connection.execute(
                "UPDATE alerts SET acknowledged_at=COALESCE(acknowledged_at,?), acknowledged_by=COALESCE(acknowledged_by,?) WHERE id=?",
                (_now(), user_id, alert_id),
            )
            return cursor.rowcount == 1

    def resolve_alert(self, alert_id: int, user_id: str) -> bool:
        with self.transaction() as connection:
            cursor = connection.execute(
                "UPDATE alerts SET resolved_at=COALESCE(resolved_at,?), resolved_by=COALESCE(resolved_by,?) WHERE id=?",
                (_now(), user_id, alert_id),
            )
            return cursor.rowcount == 1

    def list_notifications(self, user_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        with self._connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT n.id, n.user_id, n.alert_id, n.severity, n.title, n.message, n.created_at,
                              COALESCE(n.read_at, r.read_at) AS read_at
                       FROM notifications n
                       LEFT JOIN notification_reads r ON r.notification_id=n.id AND r.user_id=?
                       WHERE n.user_id IS NULL OR n.user_id=? ORDER BY n.id DESC LIMIT ?""",
                    (user_id, user_id, limit),
                ).fetchall()
            ]

    def count_unread_notifications(self, user_id: str) -> int:
        """Count unread notifications visible to a user.

        Broadcast notifications (``user_id IS NULL``) are shared rows, so their read state
        is tracked per user in ``notification_reads``.
        """
        with self._connect() as connection:
            return int(
                connection.execute(
                    """SELECT COUNT(*) FROM notifications n
                       WHERE (n.user_id IS NULL OR n.user_id=?)
                         AND n.read_at IS NULL
                         AND NOT EXISTS (SELECT 1 FROM notification_reads r
                                         WHERE r.notification_id=n.id AND r.user_id=?)""",
                    (user_id, user_id),
                ).fetchone()[0]
            )

    def mark_notification_read(self, notification_id: int, user_id: str) -> bool:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT user_id FROM notifications WHERE id=? AND (user_id IS NULL OR user_id=?)",
                (notification_id, user_id),
            ).fetchone()
            if row is None:
                return False
            if row["user_id"] is None:
                # Broadcast row: record the read for this user only.
                connection.execute(
                    "INSERT OR IGNORE INTO notification_reads(notification_id,user_id,read_at) VALUES (?,?,?)",
                    (notification_id, user_id, _now()),
                )
            else:
                connection.execute(
                    "UPDATE notifications SET read_at=COALESCE(read_at,?) WHERE id=?",
                    (_now(), notification_id),
                )
            return True

    def pending_deliveries(self, channel: str, *, max_attempts: int, limit: int = 20) -> list[dict[str, Any]]:
        """Broadcast notifications not yet delivered (or still retrying) on ``channel``."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT n.*, COALESCE(d.attempts, 0) AS delivery_attempts FROM notifications n
                   LEFT JOIN notification_deliveries d ON d.notification_id=n.id AND d.channel=?
                   WHERE n.user_id IS NULL
                     AND (d.status IS NULL OR (d.status='retrying' AND d.attempts<?))
                   ORDER BY n.id ASC LIMIT ?""",
                (channel, max_attempts, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_delivery(self, notification_id: int, channel: str, status: str, error: str | None = None) -> None:
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO notification_deliveries(notification_id,channel,status,attempts,last_error,updated_at)
                   VALUES (?,?,?,1,?,?)
                   ON CONFLICT(notification_id,channel) DO UPDATE SET status=excluded.status,
                   attempts=notification_deliveries.attempts+1, last_error=excluded.last_error,
                   updated_at=excluded.updated_at""",
                (notification_id, channel, status, (error or "")[:500] or None, _now()),
            )

    def delivery_summary(self) -> dict[str, dict[str, int]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT channel, status, COUNT(*) AS total FROM notification_deliveries GROUP BY channel, status"
            ).fetchall()
        summary: dict[str, dict[str, int]] = {}
        for row in rows:
            summary.setdefault(row["channel"], {})[row["status"]] = row["total"]
        return summary

    # Shared rate limiting ---------------------------------------------------------------
    def allow_attempt(self, key: str, *, attempts: int, window_seconds: float, now: float | None = None) -> bool:
        """Sliding-window limiter shared by every web container using this database."""
        import time as _time
        current = _time.time() if now is None else now
        with self.transaction(immediate=True) as connection:
            connection.execute("DELETE FROM auth_attempts WHERE attempted_at <= ?", (current - window_seconds,))
            used = connection.execute("SELECT COUNT(*) FROM auth_attempts WHERE key=?", (key,)).fetchone()[0]
            if used >= attempts:
                return False
            connection.execute("INSERT INTO auth_attempts(key, attempted_at) VALUES (?, ?)", (key, current))
            return True

    # Repository Q&A history ------------------------------------------------------------
    QA_ANSWER_LIMIT = 8000

    def record_question(self, *, question: str, repository: str, asked_by: str | None,
                        answers: list[dict[str, Any]], sources: list[str]) -> int:
        """Persist one question asked on the website with each model's outcome."""
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question is required.")
        cleaned = []
        for answer in answers[:10]:
            cleaned.append({
                "model": str(answer.get("model", ""))[:120],
                "provider": str(answer.get("provider") or "")[:40] or None,
                "status": str(answer.get("status", "unknown"))[:40],
                "response": str(answer.get("response") or "")[: self.QA_ANSWER_LIMIT],
                "latency_seconds": answer.get("latency_seconds") if isinstance(answer.get("latency_seconds"), (int, float)) else None,
            })
        statuses = {item["status"] for item in cleaned}
        status = "answered" if "answered" in statuses else (cleaned[0]["status"] if cleaned else "unknown")
        with self.transaction() as connection:
            cursor = connection.execute(
                """INSERT INTO qa_history(question,repository,asked_by,status,answers_json,sources_json,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (question.strip()[:2000], str(repository)[:500], asked_by, status,
                 json.dumps(cleaned), json.dumps([str(src)[:300] for src in sources[:30]]), _now()),
            )
            return int(cursor.lastrowid)

    @staticmethod
    def _question(row: sqlite3.Row | None, *, full: bool) -> dict[str, Any] | None:
        if row is None:
            return None
        item = {key: row[key] for key in ("id", "question", "repository", "asked_by", "status", "created_at")}
        answers = json.loads(row["answers_json"])
        item["models"] = [answer["model"] for answer in answers]
        item["sources"] = json.loads(row["sources_json"])
        if full:
            item["answers"] = answers
        else:
            first = next((a for a in answers if a["status"] == "answered"), answers[0] if answers else None)
            item["preview"] = (first or {}).get("response", "")[:220]
        return item

    def list_questions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM qa_history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._question(row, full=False) for row in rows]

    def get_question(self, question_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM qa_history WHERE id=?", (question_id,)).fetchone()
        return self._question(row, full=True)

    def count_questions_since(self, since: str) -> int:
        with self._connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM qa_history WHERE created_at>=?", (since,)).fetchone()[0])

    def record_audit(
        self,
        user_id: str | None,
        action: str,
        object_type: str,
        object_id: str | None,
        outcome: str,
        *,
        detail: dict[str, Any] | None = None,
        remote_addr: str | None = None,
    ) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                """INSERT INTO audit_log(user_id,action,object_type,object_id,outcome,detail_json,remote_addr,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (user_id, action[:100], object_type[:80], object_id, outcome[:40], json.dumps(detail or {}, sort_keys=True), remote_addr, _now()),
            )
            return int(cursor.lastrowid)

    def list_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail_json"])} for row in rows]

    # Monitoring targets and durable jobs -------------------------------------------------
    def create_monitoring_target(self, name: str, repository: str, *, enabled: bool = True) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean.")
        if not name.strip() or not repository.strip():
            raise ValueError("Target name and repository are required.")
        target_id, timestamp = uuid.uuid4().hex, _now()
        try:
            with self.transaction(immediate=True) as connection:
                connection.execute(
                    """INSERT INTO monitoring_targets(id,name,repository,enabled,created_at,updated_at)
                       VALUES (?,?,?,?,?,?)""",
                    (target_id, name.strip()[:120], repository.strip(), int(enabled), timestamp, timestamp),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("That repository is already monitored.") from exc
        return self.get_monitoring_target(target_id)  # type: ignore[return-value]

    def get_monitoring_target(self, target_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(connection.execute("SELECT * FROM monitoring_targets WHERE id=?", (target_id,)).fetchone())

    def list_monitoring_targets(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        where = "WHERE enabled=1" if enabled_only else ""
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(
                f"SELECT * FROM monitoring_targets {where} ORDER BY name COLLATE NOCASE"
            ).fetchall()]

    def update_monitoring_target(self, target_id: str, **values: Any) -> dict[str, Any] | None:
        allowed = {"enabled", "last_commit", "last_scan_at", "last_success_at", "latest_error"}
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"Unknown target fields: {', '.join(sorted(unknown))}.")
        if "enabled" in values:
            if not isinstance(values["enabled"], bool):
                raise ValueError("enabled must be a boolean.")
            values["enabled"] = int(values["enabled"])
        if not values:
            return self.get_monitoring_target(target_id)
        assignments = ", ".join(f"{key}=?" for key in values)
        with self.transaction() as connection:
            connection.execute(
                f"UPDATE monitoring_targets SET {assignments}, updated_at=? WHERE id=?",
                (*values.values(), _now(), target_id),
            )
        return self.get_monitoring_target(target_id)

    def delete_monitoring_target(self, target_id: str) -> bool:
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute("DELETE FROM monitoring_targets WHERE id=?", (target_id,))
            return cursor.rowcount == 1

    def enqueue_watchdog_job(
        self, target_id: str, commit_sha: str, changed_files: list[str], *, max_attempts: int = 3
    ) -> tuple[dict[str, Any], bool]:
        if not isinstance(commit_sha, str) or not commit_sha.strip() or len(commit_sha) > 128:
            raise ValueError("commit_sha is required and must be at most 128 characters.")
        if not isinstance(changed_files, list) or any(not isinstance(path, str) for path in changed_files):
            raise ValueError("changed_files must be a list of strings.")
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10.")
        job_id, timestamp = uuid.uuid4().hex, _now()
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO watchdog_jobs(
                       id,target_id,commit_sha,changed_files_json,status,max_attempts,next_attempt_at,created_at,updated_at
                   ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (job_id, target_id, commit_sha.strip(), json.dumps(changed_files), "queued", max_attempts, timestamp, timestamp, timestamp),
            )
            created = cursor.rowcount == 1
            row = connection.execute(
                "SELECT * FROM watchdog_jobs WHERE target_id=? AND commit_sha=?",
                (target_id, commit_sha.strip()),
            ).fetchone()
        return self._job(row), created

    @staticmethod
    def _job(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        value = dict(row)
        value["changed_files"] = json.loads(value.pop("changed_files_json"))
        return value

    def claim_watchdog_job(self, worker_id: str, *, now: str | None = None) -> dict[str, Any] | None:
        timestamp = now or _now()
        with self.transaction(immediate=True) as connection:
            row = connection.execute(
                """SELECT * FROM watchdog_jobs
                   WHERE status IN ('queued','retrying') AND next_attempt_at<=?
                   ORDER BY created_at, id LIMIT 1""",
                (timestamp,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """UPDATE watchdog_jobs SET status='running', worker_id=?, attempts=attempts+1,
                   started_at=?, updated_at=? WHERE id=?""",
                (worker_id, timestamp, timestamp, row["id"]),
            )
            claimed = connection.execute("SELECT * FROM watchdog_jobs WHERE id=?", (row["id"],)).fetchone()
        return self._job(claimed)

    def get_watchdog_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._job(connection.execute("SELECT * FROM watchdog_jobs WHERE id=?", (job_id,)).fetchone())

    def list_watchdog_jobs(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM watchdog_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._job(row) for row in rows]  # type: ignore[misc]

    def set_watchdog_external_job(self, job_id: str, external_job_id: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE watchdog_jobs SET external_job_id=?, updated_at=? WHERE id=?",
                (external_job_id, _now(), job_id),
            )

    def complete_watchdog_job(self, job_id: str, *, report_id: str) -> None:
        timestamp = _now()
        with self.transaction(immediate=True) as connection:
            row = connection.execute("SELECT target_id FROM watchdog_jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Watchdog job not found.")
            connection.execute(
                """UPDATE watchdog_jobs SET status='succeeded', report_id=?, error=NULL,
                   finished_at=?, updated_at=? WHERE id=?""",
                (report_id, timestamp, timestamp, job_id),
            )
            connection.execute(
                "UPDATE monitoring_targets SET last_success_at=?, latest_error=NULL, updated_at=? WHERE id=?",
                (timestamp, timestamp, row["target_id"]),
            )

    def fail_watchdog_job(self, job_id: str, error: str, *, next_attempt_at: str) -> str:
        timestamp = _now()
        with self.transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT attempts,max_attempts,target_id FROM watchdog_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Watchdog job not found.")
            status = "retrying" if row["attempts"] < row["max_attempts"] else "failed"
            connection.execute(
                """UPDATE watchdog_jobs SET status=?, error=?, next_attempt_at=?,
                   finished_at=CASE WHEN ?='failed' THEN ? ELSE NULL END, updated_at=? WHERE id=?""",
                (status, error[:2000], next_attempt_at, status, timestamp, timestamp, job_id),
            )
            connection.execute(
                "UPDATE monitoring_targets SET latest_error=?, updated_at=? WHERE id=?",
                (error[:500], timestamp, row["target_id"]),
            )
        return status

    def recover_interrupted_jobs(self, stale_before: str, *, next_attempt_at: str) -> int:
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """UPDATE watchdog_jobs SET status='retrying', worker_id=NULL,
                   error='Worker stopped before completion', next_attempt_at=?, updated_at=?
                   WHERE status='running' AND started_at<=?""",
                (next_attempt_at, _now(), stale_before),
            )
            return cursor.rowcount

    # Single-owner leases -----------------------------------------------------------------
    def acquire_lease(self, name: str, owner_id: str, expires_at: str, *, now: str | None = None) -> bool:
        timestamp = now or _now()
        with self.transaction(immediate=True) as connection:
            row = connection.execute("SELECT * FROM worker_leases WHERE name=?", (name,)).fetchone()
            if row is not None and row["owner_id"] != owner_id and row["expires_at"] > timestamp:
                return False
            connection.execute(
                """INSERT INTO worker_leases(name,owner_id,expires_at,updated_at) VALUES (?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET owner_id=excluded.owner_id,
                   expires_at=excluded.expires_at, updated_at=excluded.updated_at""",
                (name, owner_id, expires_at, timestamp),
            )
            return True

    def release_lease(self, name: str, owner_id: str) -> bool:
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                "DELETE FROM worker_leases WHERE name=? AND owner_id=?", (name, owner_id)
            )
            return cursor.rowcount == 1

    # Backup metadata ---------------------------------------------------------------------
    def create_backup_record(self, filename: str) -> dict[str, Any]:
        if Path(filename).name != filename or not filename.endswith(".zip"):
            raise ValueError("Backup filename must be a simple .zip name.")
        backup_id = uuid.uuid4().hex
        with self.transaction(immediate=True) as connection:
            connection.execute(
                "INSERT INTO backups(id,filename,status,created_at) VALUES (?,?,?,?)",
                (backup_id, filename, "running", _now()),
            )
        return self.get_backup(backup_id)  # type: ignore[return-value]

    def get_backup(self, backup_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM backups WHERE id=?", (backup_id,)).fetchone()
        value = _dict(row)
        if value and value.get("manifest_json"):
            value["manifest"] = json.loads(value["manifest_json"])
        return value

    def list_backups(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM backups ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        values = []
        for row in rows:
            item = dict(row)
            if item.get("manifest_json"):
                item["manifest"] = json.loads(item["manifest_json"])
            values.append(item)
        return values

    def complete_backup(
        self, backup_id: str, *, size_bytes: int, sha256: str, manifest: dict[str, Any]
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """UPDATE backups SET status='completed',size_bytes=?,sha256=?,manifest_json=?,
                   error=NULL,completed_at=? WHERE id=?""",
                (size_bytes, sha256, json.dumps(manifest, sort_keys=True), _now(), backup_id),
            )

    def fail_backup(self, backup_id: str, error: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE backups SET status='failed',error=?,completed_at=? WHERE id=?",
                (error[:2000], _now(), backup_id),
            )

    def mark_backup_verified(self, backup_id: str) -> None:
        with self.transaction() as connection:
            connection.execute("UPDATE backups SET verified_at=? WHERE id=?", (_now(), backup_id))

    def mark_backup_restore_tested(self, backup_id: str) -> None:
        with self.transaction() as connection:
            connection.execute("UPDATE backups SET restore_tested_at=? WHERE id=?", (_now(), backup_id))

    def mark_backup_pruned(self, backup_id: str) -> None:
        with self.transaction() as connection:
            connection.execute("UPDATE backups SET status='pruned' WHERE id=?", (backup_id,))

    # Service operation audit -------------------------------------------------------------
    def create_service_operation(
        self, service_id: str, operation: str, requested_by: str | None
    ) -> dict[str, Any]:
        operation_id = uuid.uuid4().hex
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO service_operations(
                       id,service_id,operation,status,requested_by,created_at
                   ) VALUES (?,?,?,?,?,?)""",
                (operation_id, service_id, operation, "running", requested_by, _now()),
            )
        return self.get_service_operation(operation_id)  # type: ignore[return-value]

    def finish_service_operation(self, operation_id: str, status: str, detail: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                """UPDATE service_operations SET status=?,detail=?,completed_at=? WHERE id=?""",
                (status, detail[:2000], _now(), operation_id),
            )

    def get_service_operation(self, operation_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(
                connection.execute("SELECT * FROM service_operations WHERE id=?", (operation_id,)).fetchone()
            )

    def list_service_operations(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM service_operations ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()]

    def get_lease(self, name: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return _dict(connection.execute("SELECT * FROM worker_leases WHERE name=?", (name,)).fetchone())

    # Generic settings --------------------------------------------------------------------
    def set_setting(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, sort_keys=True)
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO settings(key,value_json,updated_at) VALUES (?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                (key, encoded, _now()),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._connect() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row["value_json"])
