"""Persistent Watchdog tests using real temporary Git repositories."""

from pathlib import Path
import subprocess

from codeimpact.operations import OperationalStore
from codeimpact.watchdog import GitRepositoryInspector, WatchdogWorker


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(root: Path, name: str, contents: str) -> str:
    (root / name).write_text(contents, encoding="utf-8")
    git(root, "add", "--", name)
    git(root, "commit", "-m", f"update {name}")
    return git(root, "rev-parse", "HEAD")


def repository(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.email", "watchdog@example.invalid")
    git(root, "config", "user.name", "Watchdog Test")
    commit(root, "first.py", "one\n")
    return root


def test_git_inspector_detects_head_and_changed_files(tmp_path):
    root = repository(tmp_path)
    inspector = GitRepositoryInspector()
    old = inspector.head(root)
    new = commit(root, "second.py", "two\n")

    assert inspector.head(root) == new
    assert inspector.changed_files(root, old, new) == ["second.py"]


def test_worker_initializes_then_analyzes_new_commit_once(tmp_path):
    root = repository(tmp_path)
    store = OperationalStore(tmp_path / "operations.sqlite3")
    target = store.create_monitoring_target("test", ".")
    calls = []

    def analyze(repo, changed_files, commit_sha):
        calls.append((repo, changed_files, commit_sha))
        return "report-1"

    worker = WatchdogWorker(store, lambda value: root, analyze, retry_base_seconds=0)
    worker.run_once()
    new = commit(root, "second.py", "two\n")
    worker.run_once()
    worker.run_once()

    jobs = store.list_watchdog_jobs()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "succeeded"
    assert jobs[0]["commit_sha"] == new
    assert calls == [(root, ["second.py"], new)]
    assert store.get_monitoring_target(target["id"])["last_success_at"]


def test_recoverable_analysis_failure_retries_without_losing_commit(tmp_path):
    root = repository(tmp_path)
    store = OperationalStore(tmp_path / "operations.sqlite3")
    store.create_monitoring_target("test", ".")
    attempts = []

    def flaky(repo, changed_files, commit_sha):
        attempts.append(commit_sha)
        if len(attempts) == 1:
            raise TimeoutError("temporary model timeout")
        return "report-retry"

    worker = WatchdogWorker(store, lambda value: root, flaky, retry_base_seconds=0)
    worker.run_once()
    changed = commit(root, "first.py", "changed\n")
    worker.run_once()
    worker.run_once()

    job = store.list_watchdog_jobs()[0]
    assert attempts == [changed, changed]
    assert job["attempts"] == 2
    assert job["status"] == "succeeded"


def test_repository_failure_creates_real_alert_and_keeps_worker_alive(tmp_path):
    store = OperationalStore(tmp_path / "operations.sqlite3")
    store.create_monitoring_target("missing", "missing")

    def resolver(value):
        raise ValueError("Repository is unavailable")

    worker = WatchdogWorker(store, resolver, lambda *args: "unused")
    result = worker.run_once()

    alert = store.list_alerts(limit=1)[0]
    assert result["scan_errors"] == 1
    assert alert["category"] == "watchdog"
    assert "unavailable" in alert["message"]
