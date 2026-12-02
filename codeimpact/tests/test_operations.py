"""Persistent operational state tests at the public storage seam."""

from datetime import datetime, timedelta, timezone

import pytest

from codeimpact.operations import OperationalStore


def utc(offset_seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


@pytest.fixture
def store(tmp_path):
    return OperationalStore(tmp_path / "operations.sqlite3")


def test_user_and_server_side_session_lifecycle_is_persistent(store, tmp_path):
    user = store.create_user("admin", "password-hash", "administrator")
    store.create_session("session-hash", user["id"], "csrf-hash", utc(300))

    reopened = OperationalStore(tmp_path / "operations.sqlite3")
    session = reopened.get_session("session-hash")

    assert session["username"] == "admin"
    assert session["role"] == "administrator"
    assert session["csrf_hash"] == "csrf-hash"
    reopened.revoke_session("session-hash")
    assert reopened.get_session("session-hash") is None


def test_expired_sessions_and_duplicate_users_are_rejected(store):
    user = store.create_user("operator", "hash", "operational")
    store.create_session("expired", user["id"], "csrf", utc(-1))

    assert store.get_session("expired") is None
    with pytest.raises(ValueError, match="already exists"):
        store.create_user("OPERATOR", "different", "read_only")
    with pytest.raises(ValueError, match="role"):
        store.create_user("other", "hash", "root")


def test_alert_acknowledgement_resolution_notification_and_audit(store):
    user = store.create_user("ops", "hash", "operational")
    alert = store.create_alert(
        severity="high",
        category="watchdog",
        title="Analysis failed",
        message="Commit abc could not be analysed.",
        source="watchdog",
    )
    store.acknowledge_alert(alert["id"], user["id"])
    store.resolve_alert(alert["id"], user["id"])
    store.record_audit(user["id"], "alert.resolve", "alert", str(alert["id"]), "success")

    saved = store.list_alerts(limit=10)[0]
    notifications = store.list_notifications(user["id"], limit=10)
    audit = store.list_audit(limit=10)[0]

    assert saved["acknowledged_at"]
    assert saved["resolved_at"]
    assert notifications[0]["title"] == "Analysis failed"
    assert audit["action"] == "alert.resolve"


def test_monitoring_target_jobs_are_idempotent_and_claimed_once(store, tmp_path):
    target = store.create_monitoring_target("RepoPilot", str(tmp_path), enabled=True)
    first, created = store.enqueue_watchdog_job(target["id"], "a" * 40, ["one.py"])
    duplicate, duplicate_created = store.enqueue_watchdog_job(
        target["id"], "a" * 40, ["one.py"]
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate["id"] == first["id"]

    worker_one = store.claim_watchdog_job("worker-1", now=utc())
    worker_two = OperationalStore(tmp_path / "operations.sqlite3").claim_watchdog_job(
        "worker-2", now=utc()
    )

    assert worker_one["id"] == first["id"]
    assert worker_one["attempts"] == 1
    assert worker_two is None


def test_interrupted_watchdog_work_is_requeued_and_can_finish(store, tmp_path):
    target = store.create_monitoring_target("RepoPilot", str(tmp_path), enabled=True)
    job, _ = store.enqueue_watchdog_job(target["id"], "b" * 40, [])
    claimed = store.claim_watchdog_job("dead-worker", now=utc())

    recovered = store.recover_interrupted_jobs(utc(60), next_attempt_at=utc())
    retried = store.claim_watchdog_job("live-worker", now=utc())
    store.complete_watchdog_job(retried["id"], report_id="report-1")

    assert claimed["id"] == job["id"]
    assert recovered == 1
    assert retried["attempts"] == 2
    assert store.get_watchdog_job(job["id"])["status"] == "succeeded"


def test_worker_lease_allows_only_one_active_owner(store, tmp_path):
    second = OperationalStore(tmp_path / "operations.sqlite3")

    assert store.acquire_lease("watchdog", "owner-1", utc(30), now=utc()) is True
    assert second.acquire_lease("watchdog", "owner-2", utc(30), now=utc()) is False
    assert store.acquire_lease("watchdog", "owner-1", utc(60), now=utc()) is True
