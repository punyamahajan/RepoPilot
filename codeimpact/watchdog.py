"""Durable, single-owner Git monitoring built on the existing analysis engine seam."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path, PurePosixPath
from contextlib import contextmanager
import re
import subprocess
import threading
from typing import Callable, Iterator, Protocol
import uuid

from .operations import OperationalStore


_COMMIT = re.compile(r"^[0-9a-f]{7,64}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RepositoryInspector(Protocol):
    def head(self, repository: Path) -> str: ...
    def changed_files(self, repository: Path, old_commit: str, new_commit: str) -> list[str]: ...


class GitRepositoryInspector:
    """Read Git state with fixed commands, bounded output, and no shell."""

    def __init__(self, *, timeout_seconds: float = 15, max_changed_files: int = 500):
        self.timeout_seconds = timeout_seconds
        self.max_changed_files = max_changed_files

    def _run(self, repository: Path, arguments: list[str]) -> str:
        environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"}
        try:
            result = subprocess.run(
                ["git", "-C", str(repository), *arguments],
                check=True,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                env=environment,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("Git inspection timed out.") from exc
        except (OSError, subprocess.CalledProcessError) as exc:
            detail = getattr(exc, "stderr", "") or str(exc)
            raise ValueError(f"Git repository inspection failed: {detail.strip()[:300]}") from exc
        if len(result.stdout) > 1_000_000:
            raise ValueError("Git inspection returned more data than allowed.")
        return result.stdout.strip()

    def head(self, repository: Path) -> str:
        commit = self._run(repository, ["rev-parse", "--verify", "HEAD"])
        if not _COMMIT.fullmatch(commit):
            raise ValueError("Repository HEAD is not a valid commit identifier.")
        return commit

    def changed_files(self, repository: Path, old_commit: str, new_commit: str) -> list[str]:
        if not _COMMIT.fullmatch(old_commit) or not _COMMIT.fullmatch(new_commit):
            raise ValueError("Commit identifiers are invalid.")
        output = self._run(
            repository,
            ["diff", "--name-only", "--diff-filter=ACMRT", old_commit, new_commit, "--"],
        )
        files: list[str] = []
        for value in output.splitlines():
            path = PurePosixPath(value.strip())
            if not value.strip() or path.is_absolute() or ".." in path.parts:
                continue
            files.append(path.as_posix())
            if len(files) >= self.max_changed_files:
                break
        return sorted(set(files))


class WatchdogWorker:
    """Scan configured targets and process one durable analysis job per iteration."""

    def __init__(
        self,
        store: OperationalStore,
        repository_resolver: Callable[[str], Path],
        analyze: Callable[[Path, list[str], str], str],
        *,
        inspector: RepositoryInspector | None = None,
        owner_id: str | None = None,
        lease_seconds: int = 30,
        retry_base_seconds: int = 30,
    ):
        self.store = store
        self.repository_resolver = repository_resolver
        self.analyze = analyze
        self.inspector = inspector or GitRepositoryInspector()
        self.owner_id = owner_id or f"watchdog-{uuid.uuid4().hex}"
        self.lease_seconds = lease_seconds
        self.retry_base_seconds = retry_base_seconds

    def _renew_lease(self) -> bool:
        now = _utcnow()
        return self.store.acquire_lease(
            "watchdog",
            self.owner_id,
            (now + timedelta(seconds=self.lease_seconds)).isoformat(),
            now=now.isoformat(),
        )

    @contextmanager
    def _lease_heartbeat(self) -> Iterator[threading.Event]:
        """Keep the single-owner lease alive while a long analysis runs.

        The yielded event is set if a renewal ever fails, meaning ownership may have
        passed to another worker during the analysis.
        """
        stop = threading.Event()
        lost = threading.Event()
        interval = max(self.lease_seconds / 3, 0.05)

        def beat():
            while not stop.wait(interval):
                try:
                    if not self._renew_lease():
                        lost.set()
                except Exception:
                    lost.set()

        thread = threading.Thread(target=beat, name="watchdog-lease-heartbeat", daemon=True)
        thread.start()
        try:
            yield lost
        finally:
            stop.set()
            thread.join(timeout=max(interval * 2, 1))

    def run_once(self) -> dict[str, int | bool | str | None]:
        now = _utcnow()
        acquired = self.store.acquire_lease(
            "watchdog",
            self.owner_id,
            (now + timedelta(seconds=self.lease_seconds)).isoformat(),
            now=now.isoformat(),
        )
        if not acquired:
            return {"owner": False, "scanned": 0, "scan_errors": 0, "job_id": None}

        self.store.recover_interrupted_jobs(
            (now - timedelta(minutes=5)).isoformat(), next_attempt_at=now.isoformat()
        )
        scanned = 0
        scan_errors = 0
        for target in self.store.list_monitoring_targets(enabled_only=True):
            try:
                repository = self.repository_resolver(target["repository"])
                commit = self.inspector.head(repository)
                scanned += 1
                updates = {"last_scan_at": _utcnow().isoformat(), "latest_error": None}
                if target["last_commit"] is None:
                    updates["last_commit"] = commit
                elif commit != target["last_commit"]:
                    changed = self.inspector.changed_files(repository, target["last_commit"], commit)
                    self.store.enqueue_watchdog_job(target["id"], commit, changed)
                    updates["last_commit"] = commit
                self.store.update_monitoring_target(target["id"], **updates)
            except Exception as exc:
                scan_errors += 1
                message = str(exc)[:500]
                self.store.update_monitoring_target(
                    target["id"], last_scan_at=_utcnow().isoformat(), latest_error=message
                )
                self.store.create_alert(
                    severity="high",
                    category="watchdog",
                    title=f"Monitoring failed: {target['name']}",
                    message=message,
                    source="watchdog",
                    deduplicate=True,
                )

        job = self.store.claim_watchdog_job(self.owner_id, now=_utcnow().isoformat())
        if job is not None:
            target = self.store.get_monitoring_target(job["target_id"])
            if target is None or not target["enabled"]:
                self.store.fail_watchdog_job(
                    job["id"], "Monitoring target is unavailable or disabled.", next_attempt_at=_utcnow().isoformat()
                )
            else:
                try:
                    repository = self.repository_resolver(target["repository"])
                    with self._lease_heartbeat() as lease_lost:
                        report_id = self.analyze(repository, job["changed_files"], job["commit_sha"])
                    if lease_lost.is_set():
                        self.store.create_alert(
                            severity="medium",
                            category="watchdog",
                            title="Watchdog lease renewal failed during analysis",
                            message="Ownership could not be renewed while an analysis ran; check for a second worker.",
                            source="watchdog",
                            deduplicate=True,
                        )
                    if not isinstance(report_id, str) or not report_id:
                        raise ValueError("Analysis did not return a report identifier.")
                    self.store.complete_watchdog_job(job["id"], report_id=report_id)
                except Exception as exc:
                    delay = self.retry_base_seconds * (2 ** max(job["attempts"] - 1, 0))
                    status = self.store.fail_watchdog_job(
                        job["id"],
                        str(exc)[:2000],
                        next_attempt_at=(_utcnow() + timedelta(seconds=delay)).isoformat(),
                    )
                    self.store.create_alert(
                        severity="high" if status == "failed" else "medium",
                        category="watchdog",
                        title="Analysis failed" if status == "failed" else "Analysis will retry",
                        message=str(exc)[:500],
                        source="watchdog",
                    )

        return {
            "owner": True,
            "scanned": scanned,
            "scan_errors": scan_errors,
            "job_id": job["id"] if job else None,
        }
