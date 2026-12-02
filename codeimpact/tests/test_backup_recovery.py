"""Disaster-recovery failure modes for backups and isolated restore tests."""

import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import zipfile

import pytest

from codeimpact import backup as backup_module
from codeimpact.backup import BackupManager
from codeimpact.operations import OperationalStore


@pytest.fixture
def system(tmp_path):
    state = tmp_path / "state"
    (state / "reports").mkdir(parents=True)
    store = OperationalStore(state / "operations.sqlite3")
    store.create_monitoring_target("Repo", ".")
    (state / "reports" / "r1.json").write_text(json.dumps({"id": "r1", "risk": "Low"}), encoding="utf-8")
    return BackupManager(store, state, tmp_path / "backups"), store, state, tmp_path


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rewrite_archive(path: Path, store, backup_id, mutate):
    """Rebuild an archive with mutated members and record its new checksum, so the
    deeper checks (manifest, version, member hashes, SQLite integrity) are reached."""
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    mutate(members)
    path.unlink()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    with store.transaction() as connection:
        connection.execute("UPDATE backups SET sha256=? WHERE id=?", (sha(path), backup_id))


def test_interrupted_backup_is_recovered_and_cleaned(system):
    manager, store, state, tmp_path = system
    record = store.create_backup_record("codeimpact-20260101T000000000000Z-deadbeef.zip")  # crash after this
    partial = manager.backup_directory / f".{record['filename']}.tmp"
    partial.write_bytes(b"half an archive")
    work = manager.backup_directory / "codeimpact-backup-crashed"
    work.mkdir()
    (work / "operations.sqlite3").write_bytes(b"x")

    created = manager.create()  # the next backup recovers first

    stale = store.get_backup(record["id"])
    assert stale["status"] == "failed" and "Interrupted" in stale["error"]
    assert not partial.exists() and not work.exists()
    assert created["status"] == "completed"
    assert sorted(p.name for p in manager.backup_directory.iterdir()) == [created["filename"]]


def test_truncated_archive_is_rejected(system):
    manager, store, *_ = system
    created = manager.create()
    path = manager.backup_directory / created["filename"]
    path.write_bytes(path.read_bytes()[:200])
    with pytest.raises(ValueError, match="checksum"):
        manager.verify(created["id"])
    with store.transaction() as connection:  # even with a matching checksum record
        connection.execute("UPDATE backups SET sha256=? WHERE id=?", (sha(path), created["id"]))
    with pytest.raises(ValueError, match="corrupt or unreadable"):
        manager.verify(created["id"])


def test_incompatible_format_version_is_rejected(system):
    manager, store, *_ = system
    created = manager.create()

    def future(members):
        manifest = json.loads(members["manifest.json"])
        manifest["format_version"] = 99
        members["manifest.json"] = json.dumps(manifest).encode()

    rewrite_archive(manager.backup_directory / created["filename"], store, created["id"], future)
    with pytest.raises(ValueError, match="format version"):
        manager.test_restore(created["id"])


def test_missing_archive_and_missing_member_are_detected(system):
    manager, store, *_ = system
    first = manager.create()
    rewrite_archive(manager.backup_directory / first["filename"], store, first["id"],
                    lambda members: members.pop("reports/r1.json"))
    with pytest.raises(ValueError, match="manifest inventory"):
        manager.verify(first["id"])

    second = manager.create()
    (manager.backup_directory / second["filename"]).unlink()
    with pytest.raises(ValueError, match="missing"):
        manager.verify(second["id"])
    with pytest.raises(ValueError, match="not found"):
        manager.verify("no-such-backup")


def test_insufficient_storage_fails_cleanly_without_partial_files(system, monkeypatch):
    manager, store, *_ = system
    monkeypatch.setattr(backup_module.shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100, 99, 1))
    with pytest.raises(OSError, match="Insufficient free disk space"):
        manager.create()
    record = store.list_backups()[0]
    assert record["status"] == "failed" and "disk space" in record["error"]
    assert list(manager.backup_directory.iterdir()) == []
    assert store.get_lease("backup") is None or store.acquire_lease("backup", "next", "2999-01-01T00:00:00+00:00")


def test_failed_post_write_verification_leaves_no_archive(system, monkeypatch):
    manager, store, *_ = system
    monkeypatch.setattr(manager, "verify", lambda backup_id: (_ for _ in ()).throw(ValueError("verification failed")))
    with pytest.raises(ValueError, match="verification failed"):
        manager.create()
    assert store.list_backups()[0]["status"] == "failed"
    assert [p for p in manager.backup_directory.iterdir() if p.suffix == ".zip"] == []


def test_restore_failure_on_corrupt_database_never_touches_production(system):
    manager, store, state, tmp_path = system
    created = manager.create()
    rewrite_archive(manager.backup_directory / created["filename"], store, created["id"],
                    lambda members: members.update({"operations.sqlite3": b"SQLite format 3\x00" + b"\x00" * 50}))

    def fix_manifest(members):
        manifest = json.loads(members["manifest.json"])
        data = members["operations.sqlite3"]
        manifest["files"]["operations.sqlite3"] = {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        members["manifest.json"] = json.dumps(manifest).encode()

    rewrite_archive(manager.backup_directory / created["filename"], store, created["id"], fix_manifest)
    report_before = sha(state / "reports" / "r1.json")
    targets_before = store.list_monitoring_targets()
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        manager.test_restore(created["id"])
    assert sha(state / "reports" / "r1.json") == report_before
    assert store.list_monitoring_targets() == targets_before
    assert store.health()["available"] is True


def test_successful_restore_test_is_isolated_from_production(system, monkeypatch):
    manager, store, state, tmp_path = system
    created = manager.create()
    seen_roots = []
    real_tempdir = backup_module.tempfile.TemporaryDirectory

    def spy(*args, **kwargs):
        directory = real_tempdir(*args, **kwargs)
        seen_roots.append(Path(directory.name))
        return directory

    monkeypatch.setattr(backup_module.tempfile, "TemporaryDirectory", spy)
    before = {p.name: sha(p) for p in (state / "reports").iterdir()}
    result = manager.test_restore(created["id"])
    assert result == {"valid": True, "backup_id": created["id"], "reports": 1, "database": "ok"}
    assert {p.name: sha(p) for p in (state / "reports").iterdir()} == before
    assert seen_roots and all(state not in root.parents and root != state for root in seen_roots)
    assert all(not root.exists() for root in seen_roots)  # scratch copy removed


def test_mirror_verification_and_retention(tmp_path):
    state = tmp_path / "state"
    (state / "reports").mkdir(parents=True)
    store = OperationalStore(state / "operations.sqlite3")
    mirror = tmp_path / "mirror"
    manager = BackupManager(store, state, tmp_path / "backups", mirror_directory=mirror)
    first, second = manager.create(), manager.create()
    assert manager.verify_mirror(first["id"]) == {"configured": True, "verified": True}
    (mirror / first["filename"]).write_bytes(b"tampered")
    assert manager.verify_mirror(first["id"])["verified"] is False
    manager.apply_retention(keep=1)
    assert not (mirror / first["filename"]).exists() and (mirror / second["filename"]).exists()
