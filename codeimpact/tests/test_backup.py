"""Backup integrity, retention, and isolated recovery tests."""

import json
from pathlib import Path
import zipfile

import pytest

from codeimpact.backup import BackupManager
from codeimpact.operations import OperationalStore


@pytest.fixture
def backup_system(tmp_path):
    state = tmp_path / "state"
    reports = state / "reports"
    reports.mkdir(parents=True)
    store = OperationalStore(state / "operations.sqlite3")
    store.create_monitoring_target("Repo", ".")
    (reports / "one.json").write_text(json.dumps({"id": "one", "risk": "Low"}), encoding="utf-8")
    manager = BackupManager(store, state, tmp_path / "backups")
    return manager, store


def test_backup_contains_real_database_reports_and_verified_manifest(backup_system):
    manager, store = backup_system

    backup = manager.create()
    verification = manager.verify(backup["id"])
    recovery = manager.test_restore(backup["id"])

    assert verification["valid"] is True
    assert verification["files"] == 2
    assert recovery["valid"] is True
    assert recovery["reports"] == 1
    saved = store.get_backup(backup["id"])
    assert saved["verified_at"]
    assert saved["restore_tested_at"]


def test_archive_tampering_is_detected(backup_system):
    manager, _ = backup_system
    backup = manager.create()
    path = manager.backup_directory / backup["filename"]
    with path.open("ab") as handle:
        handle.write(b"tampered")

    with pytest.raises(ValueError, match="checksum"):
        manager.verify(backup["id"])


def test_restore_validation_rejects_path_traversal_members(backup_system):
    manager, store = backup_system
    record = store.create_backup_record("unsafe.zip")
    path = manager.backup_directory / "unsafe.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("../escape.txt", "unsafe")
        archive.writestr("manifest.json", json.dumps({"format_version": 1, "files": {}}))
    import hashlib
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    store.complete_backup(record["id"], size_bytes=path.stat().st_size, sha256=digest, manifest={})

    with pytest.raises(ValueError, match="unsafe path"):
        manager.verify(record["id"])


def test_retention_prunes_only_managed_old_backups(backup_system):
    manager, store = backup_system
    first = manager.create()
    second = manager.create()

    pruned = manager.apply_retention(keep=1)

    assert pruned == [first["id"]]
    assert not (manager.backup_directory / first["filename"]).exists()
    assert (manager.backup_directory / second["filename"]).exists()
    assert store.get_backup(first["id"])["status"] == "pruned"
