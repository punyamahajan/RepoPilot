"""Atomic, checksummed backups and isolated restore validation for CodeImpact state."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tempfile
import uuid
import zipfile

from .operations import OperationalStore


FORMAT_VERSION = 1


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_member(name: str) -> bool:
    if "\\" in name:
        return False
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return False
    return name in {"manifest.json", "operations.sqlite3"} or (
        len(path.parts) == 2 and path.parts[0] == "reports" and path.suffix == ".json"
    )


class BackupManager:
    """Back up only the server-owned operational database and saved reports."""

    def __init__(
        self,
        store: OperationalStore,
        state_directory: str | Path,
        backup_directory: str | Path,
        *,
        mirror_directory: str | Path | None = None,
    ):
        self.store = store
        self.state_directory = Path(state_directory).resolve()
        self.backup_directory = Path(backup_directory).resolve()
        self.backup_directory.mkdir(parents=True, exist_ok=True)
        self.owner_id = f"backup-{uuid.uuid4().hex}"
        # Optional second copy on another volume (NAS share, USB disk, synced folder).
        # It is configured by the deployment only; API callers can never choose a path.
        self.mirror_directory = Path(mirror_directory).resolve() if mirror_directory else None
        if self.mirror_directory is not None and (
            self.mirror_directory == self.backup_directory
            or self.backup_directory in self.mirror_directory.parents
            or self.state_directory == self.mirror_directory
        ):
            raise ValueError("The backup mirror must be outside the primary backup directory.")

    def mirror_status(self) -> dict:
        """Describe the off-directory copy honestly, without claiming it is off-host."""
        if self.mirror_directory is None:
            return {
                "configured": False,
                "detail": "No CODEIMPACT_BACKUP_MIRROR_DIR is configured; backups exist on this host only.",
            }
        reachable = self.mirror_directory.is_dir() and os.access(self.mirror_directory, os.W_OK)
        return {
            "configured": True,
            "reachable": reachable,
            "directory": str(self.mirror_directory),
            "detail": "Copies are checksum-verified after writing. Whether this location survives host loss depends on where it is mounted.",
        }

    def mirror(self, backup_id: str) -> dict:
        """Copy a verified archive to the configured mirror and verify the copy."""
        if self.mirror_directory is None:
            return {"configured": False}
        record, source = self._record_path(backup_id)
        self.mirror_directory.mkdir(parents=True, exist_ok=True)
        destination = self.mirror_directory / record["filename"]
        temporary = self.mirror_directory / f".{record['filename']}.tmp"
        try:
            shutil.copyfile(source, temporary)
            if _sha256(temporary) != record["sha256"]:
                raise ValueError("Mirrored backup checksum does not match the original.")
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()
        return {"configured": True, "verified": True, "path": str(destination)}

    def _database_snapshot(self, destination: Path) -> None:
        source = sqlite3.connect(self.store.path, timeout=10)
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()

    def create(self) -> dict:
        now = datetime.now(timezone.utc)
        if not self.store.acquire_lease(
            "backup", self.owner_id, (now + timedelta(minutes=15)).isoformat(), now=now.isoformat()
        ):
            raise ValueError("Another backup operation is already running.")

        try:
            self.recover_interrupted()
        except Exception:
            self.store.release_lease("backup", self.owner_id)
            raise
        filename = f"codeimpact-{now.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid.uuid4().hex[:8]}.zip"
        record = self.store.create_backup_record(filename)
        final_path = self.backup_directory / filename
        temporary_archive = self.backup_directory / f".{filename}.tmp"
        try:
            report_paths = sorted((self.state_directory / "reports").glob("*.json"))
            estimated = self.store.path.stat().st_size + sum(path.stat().st_size for path in report_paths)
            free = shutil.disk_usage(self.backup_directory).free
            if free < max(estimated * 2, 10 * 1024 * 1024):
                raise OSError("Insufficient free disk space for a safe backup.")

            with tempfile.TemporaryDirectory(prefix="codeimpact-backup-", dir=self.backup_directory) as work:
                work_path = Path(work)
                database_snapshot = work_path / "operations.sqlite3"
                self._database_snapshot(database_snapshot)
                files: dict[str, dict[str, int | str]] = {
                    "operations.sqlite3": {
                        "sha256": _sha256(database_snapshot),
                        "size_bytes": database_snapshot.stat().st_size,
                    }
                }
                for report in report_paths:
                    archive_name = f"reports/{report.name}"
                    files[archive_name] = {
                        "sha256": _sha256(report),
                        "size_bytes": report.stat().st_size,
                    }
                manifest = {
                    "format_version": FORMAT_VERSION,
                    "created_at": now.isoformat(),
                    "contents": "operational database and saved analysis reports",
                    "excluded_sensitive_data": ["credentials.json", "API keys", "session cookies"],
                    "files": files,
                }
                with zipfile.ZipFile(
                    temporary_archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
                ) as archive:
                    archive.write(database_snapshot, "operations.sqlite3")
                    for report in report_paths:
                        archive.write(report, f"reports/{report.name}")
                    archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
                os.replace(temporary_archive, final_path)

            archive_hash = _sha256(final_path)
            self.store.complete_backup(
                record["id"],
                size_bytes=final_path.stat().st_size,
                sha256=archive_hash,
                manifest=manifest,
            )
            self.verify(record["id"])
            result = dict(self.store.get_backup(record["id"]))
        except Exception as exc:
            if temporary_archive.exists():
                temporary_archive.unlink()
            # Whatever stage failed (including post-write verification), the archive is
            # not trustworthy, so it is never left beside a failed record.
            if final_path.exists():
                final_path.unlink()
            self.store.fail_backup(record["id"], str(exc))
            self.store.release_lease("backup", self.owner_id)
            raise
        try:
            # The local backup is already complete and verified; a mirror failure is
            # reported and alerted but does not invalidate it.
            try:
                result["mirror"] = self.mirror(record["id"])
            except (OSError, ValueError) as exc:
                result["mirror"] = {"configured": True, "verified": False, "error": str(exc)[:300]}
                self.store.create_alert(
                    severity="high", category="backup", title="Backup mirror copy failed",
                    message=str(exc)[:500], source="backup", deduplicate=True,
                )
            return result
        finally:
            self.store.release_lease("backup", self.owner_id)

    def recover_interrupted(self) -> list[str]:
        """Clean up after a backup that died mid-way (crash, power loss, kill).

        Must be called while holding the ``backup`` lease, so no backup is in progress:
        every record still marked ``running`` is stale. Its partial files are removed
        and it is marked failed. Stray temporary archives and work folders are removed.
        """
        recovered = []
        for record in self.store.list_backups(limit=500):
            if record["status"] != "running":
                continue
            name = record["filename"]
            if Path(name).name == name:
                for candidate in (self.backup_directory / name, self.backup_directory / f".{name}.tmp"):
                    if candidate.exists():
                        candidate.unlink()
            self.store.fail_backup(record["id"], "Interrupted before completion; partial files were removed.")
            recovered.append(record["id"])
        for stray in self.backup_directory.glob(".codeimpact-*.zip.tmp"):
            stray.unlink()
        for work in self.backup_directory.glob("codeimpact-backup-*"):
            if work.is_dir():
                shutil.rmtree(work, ignore_errors=True)
        return recovered

    def verify_mirror(self, backup_id: str) -> dict:
        """Re-read the mirror copy and compare it with the recorded checksum."""
        if self.mirror_directory is None:
            return {"configured": False}
        record, _ = self._record_path(backup_id)
        copy = self.mirror_directory / record["filename"]
        if not copy.is_file():
            return {"configured": True, "verified": False, "error": "Mirror copy is missing."}
        if _sha256(copy) != record["sha256"]:
            return {"configured": True, "verified": False, "error": "Mirror copy checksum does not match."}
        return {"configured": True, "verified": True}

    def _record_path(self, backup_id: str) -> tuple[dict, Path]:
        record = self.store.get_backup(backup_id)
        if record is None or record["status"] not in {"completed", "pruned"}:
            raise ValueError("Completed backup not found.")
        filename = record["filename"]
        if Path(filename).name != filename:
            raise ValueError("Backup metadata contains an unsafe filename.")
        return record, self.backup_directory / filename

    def verify(self, backup_id: str) -> dict[str, int | bool | str]:
        record, path = self._record_path(backup_id)
        if not path.is_file():
            raise ValueError("Backup archive is missing.")
        if _sha256(path) != record["sha256"]:
            raise ValueError("Backup archive checksum does not match its recorded checksum.")
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if any(not _safe_member(name) for name in names):
                    raise ValueError("Backup archive contains an unsafe path.")
                if "manifest.json" not in names:
                    raise ValueError("Backup archive has no manifest.")
                manifest = json.loads(archive.read("manifest.json"))
                if manifest.get("format_version") != FORMAT_VERSION:
                    raise ValueError("Backup format version is unsupported.")
                declared = manifest.get("files")
                if not isinstance(declared, dict):
                    raise ValueError("Backup manifest file inventory is invalid.")
                actual_files = set(names) - {"manifest.json"}
                if actual_files != set(declared):
                    raise ValueError("Backup archive does not match its manifest inventory.")
                for name, metadata in declared.items():
                    contents = archive.read(name)
                    if hashlib.sha256(contents).hexdigest() != metadata.get("sha256"):
                        raise ValueError(f"Backup member checksum failed: {name}")
                    if len(contents) != metadata.get("size_bytes"):
                        raise ValueError(f"Backup member size failed: {name}")
                bad_member = archive.testzip()
                if bad_member:
                    raise ValueError(f"Backup member CRC failed: {bad_member}")
        except (zipfile.BadZipFile, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("Backup archive is corrupt or unreadable.") from exc
        self.store.mark_backup_verified(backup_id)
        return {"valid": True, "backup_id": backup_id, "files": len(declared)}

    def test_restore(self, backup_id: str) -> dict[str, int | bool | str]:
        self.verify(backup_id)
        _, path = self._record_path(backup_id)
        reports = 0
        with tempfile.TemporaryDirectory(prefix="codeimpact-restore-test-") as work:
            root = Path(work)
            with zipfile.ZipFile(path) as archive:
                for name in archive.namelist():
                    if not _safe_member(name):
                        raise ValueError("Backup archive contains an unsafe path.")
                    destination = root.joinpath(*PurePosixPath(name).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(archive.read(name))
            database = sqlite3.connect(root / "operations.sqlite3")
            try:
                integrity = database.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                database.close()
            if integrity != "ok":
                raise ValueError(f"Restored database integrity check failed: {integrity}")
            for report in (root / "reports").glob("*.json"):
                value = json.loads(report.read_text(encoding="utf-8"))
                if not isinstance(value, dict):
                    raise ValueError(f"Restored report is invalid: {report.name}")
                reports += 1
        self.store.mark_backup_restore_tested(backup_id)
        return {"valid": True, "backup_id": backup_id, "reports": reports, "database": "ok"}

    def apply_retention(self, *, keep: int) -> list[str]:
        if not 1 <= keep <= 365:
            raise ValueError("keep must be between 1 and 365.")
        completed = [item for item in self.store.list_backups(limit=500) if item["status"] == "completed"]
        pruned: list[str] = []
        for record in completed[keep:]:
            filename = record["filename"]
            if Path(filename).name != filename:
                continue
            path = self.backup_directory / filename
            if path.is_file():
                path.unlink()
            if self.mirror_directory is not None and (self.mirror_directory / filename).is_file():
                (self.mirror_directory / filename).unlink()
            self.store.mark_backup_pruned(record["id"])
            pruned.append(record["id"])
        return pruned
