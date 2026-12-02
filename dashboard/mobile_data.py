"""Phone-sized views of the work done on the website (analyses, questions, activity).

Report files are large (graphs, evidence); the index caches one small summary per file,
keyed by modification time, so the mobile app stays fast as history grows.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path, PureWindowsPath, PurePosixPath
import re
import threading
from typing import Any

from codeimpact.metrics import RISK_LEVELS

REPORT_ID = re.compile(r"^[0-9a-f]{8,64}$")


def repository_name(path: object) -> str:
    """Readable repository label from a stored path (works for Windows and Linux paths)."""
    text = str(path or "").strip()
    if text in {"", ".", "./"}:
        return "This project"
    parts = (PureWindowsPath(text) if "\\" in text else PurePosixPath(text)).parts
    for part in reversed(parts):
        pieces = part.split("__")
        if len(pieces) == 3:  # cloned: <host>__<owner>__<name>
            return f"{pieces[1]}/{pieces[2]}"
    return parts[-1] if parts else text


def _limit(items: Any, count: int) -> list:
    return list(items)[:count] if isinstance(items, list) else []


class ReportIndex:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
        self._lock = threading.Lock()

    def _summarise(self, path: Path) -> dict[str, Any] | None:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return None
        if not isinstance(report, dict) or not isinstance(report.get("id"), str):
            return None
        risk = report.get("risk") if report.get("risk") in RISK_LEVELS else "Unknown"
        changed = [str(item) for item in _limit(report.get("changed_files"), 200)]
        ai = report.get("ai") if isinstance(report.get("ai"), dict) else {}
        affected = _limit(report.get("affected"), 10_000)
        return {
            "id": report["id"],
            "created_at": str(report.get("created_at") or ""),
            "risk": risk,
            "summary": str(report.get("summary") or "")[:300],
            "description": str(report.get("description") or "")[:300],
            "trigger": "watchdog" if report.get("trigger") in {"watchdog", "watcher"} else "website",
            "commit": str(report.get("commit") or "")[:40] or None,
            "repository": repository_name(report.get("repository")),
            "changed_files": changed[:5],
            "changed_count": len(changed),
            "affected_count": max(len(affected) - len(changed), 0),
            "high_risk_files": sum(1 for item in affected if isinstance(item, dict) and item.get("risk") == "High"),
            "tests_count": len(_limit(report.get("recommended_tests"), 10_000)),
            "ai_status": str(ai.get("status") or "not requested"),
            "ai_findings": len(_limit(ai.get("findings"), 10_000)),
        }

    def summaries(self) -> list[dict[str, Any]]:
        if not self.directory.is_dir():
            return []
        with self._lock:
            seen = set()
            for path in self.directory.glob("*.json"):
                key = path.name
                seen.add(key)
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                cached = self._cache.get(key)
                if cached is None or cached[0] != mtime:
                    self._cache[key] = (mtime, self._summarise(path))
            for stale in set(self._cache) - seen:
                del self._cache[stale]
            items = [summary for _, summary in self._cache.values() if summary]
        return sorted(items, key=lambda item: item["created_at"], reverse=True)

    def detail(self, report_id: str) -> dict[str, Any] | None:
        if not REPORT_ID.fullmatch(report_id or ""):
            return None
        path = self.directory / f"{report_id}.json"
        if not path.is_file():
            return None
        report = json.loads(path.read_text(encoding="utf-8"))
        summary = self._summarise(path) or {}
        explanation = report.get("explanation") if isinstance(report.get("explanation"), dict) else {}
        commands = {
            item.get("file"): " ".join(item.get("command") or [])
            for item in _limit(report.get("recommended_tests"), 200) if isinstance(item, dict)
        }
        ai = report.get("ai") if isinstance(report.get("ai"), dict) else {}
        return {
            **summary,
            "changed_files": [str(item) for item in _limit(report.get("changed_files"), 50)],
            "explanation": str(explanation.get("summary") or "")[:1000],
            "impacts": [
                {"file": i.get("file"), "risk": i.get("risk"), "why": i.get("why"), "what_could_break": i.get("what_could_break")}
                for i in _limit(explanation.get("impacts"), 25) if isinstance(i, dict)
            ],
            "tests": [
                {"file": t.get("file"), "what_it_checks": t.get("what_it_checks"), "why_run": t.get("why_run"),
                 "command": commands.get(t.get("file"))}
                for t in _limit(explanation.get("tests"), 15) if isinstance(t, dict)
            ],
            "fixes": [
                {"file": f.get("file"), "steps": [s.get("action") for s in _limit(f.get("steps"), 6) if isinstance(s, dict)]}
                for f in _limit(explanation.get("fixes"), 10) if isinstance(f, dict)
            ],
            "ai": {
                "status": summary.get("ai_status"),
                "provider": ai.get("provider"),
                "model": ai.get("model"),
                "error": str(ai.get("error") or "")[:300] or None,
                "findings": [
                    {"file": f.get("file"), "risk": f.get("risk"), "reasoning": f.get("reasoning"), "suggestion": f.get("suggestion")}
                    for f in _limit(ai.get("findings"), 10) if isinstance(f, dict)
                ],
            },
            "warnings": [str(w)[:300] for w in _limit(report.get("warnings"), 5)],
            "coverage": {k: (report.get("coverage") or {}).get(k) for k in ("files", "edges")},
            "duration_seconds": report.get("duration_seconds"),
        }


def since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _changed_label(analysis: dict) -> str:
    names = [PurePosixPath(str(f).replace("\\", "/")).name for f in analysis["changed_files"][:3]]
    extra = analysis["changed_count"] - len(names)
    changed = ", ".join(names) + (f" +{extra} more" if extra > 0 else "")
    return f"Changed {changed}: {analysis['affected_count']} affected, {analysis['tests_count']} tests" if names else analysis["summary"]


def activity_feed(analyses: list[dict], questions: list[dict], jobs: list[dict], alerts: list[dict],
                  backups: list[dict], *, limit: int) -> list[dict[str, Any]]:
    feed = []
    for a in analyses[:limit]:
        feed.append({"type": "analysis", "id": a["id"], "time": a["created_at"], "status": a["risk"],
                     "title": f"{'Watchdog' if a['trigger'] == 'watchdog' else 'Impact analysis'} · {a['repository']}",
                     "detail": a["description"] or _changed_label(a)})
    for q in questions[:limit]:
        feed.append({"type": "question", "id": q["id"], "time": q["created_at"], "status": q["status"],
                     "title": f"Question · {repository_name(q['repository'])}", "detail": q["question"]})
    for j in jobs[:limit]:
        if j["status"] in {"failed", "retrying", "queued", "running"}:
            feed.append({"type": "watchdog", "id": j["id"], "time": j.get("updated_at") or j["created_at"],
                         "status": j["status"], "title": f"Watchdog job · {j['commit_sha'][:10]}",
                         "detail": j.get("error") or f"{len(j['changed_files'])} changed file(s)"})
    for al in alerts[:limit]:
        feed.append({"type": "alert", "id": al["id"], "time": al["created_at"],
                     "status": "resolved" if al.get("resolved_at") else al["severity"], "title": al["title"],
                     "detail": al["message"]})
    for b in backups[:limit]:
        feed.append({"type": "backup", "id": b["id"], "time": b.get("completed_at") or b["created_at"],
                     "status": b["status"], "title": "Backup", "detail": b["filename"]})
    return sorted(feed, key=lambda item: item["time"] or "", reverse=True)[:limit]


def repository_summary(analyses: list[dict], questions: list[dict], targets: list[dict]) -> list[dict[str, Any]]:
    repos: dict[str, dict[str, Any]] = {}
    for a in analyses:  # newest first
        entry = repos.setdefault(a["repository"], {"name": a["repository"], "analyses": 0, "high_risk": 0,
                                                   "questions": 0, "last_risk": a["risk"], "last_activity": a["created_at"],
                                                   "monitored": False})
        entry["analyses"] += 1
        entry["high_risk"] += a["risk"] == "High"
    for q in questions:
        name = repository_name(q["repository"])
        entry = repos.setdefault(name, {"name": name, "analyses": 0, "high_risk": 0, "questions": 0,
                                        "last_risk": None, "last_activity": q["created_at"], "monitored": False})
        entry["questions"] += 1
        entry["last_activity"] = max(entry["last_activity"] or "", q["created_at"])
    for t in targets:
        name = repository_name(t["repository"])
        if name in repos:
            repos[name]["monitored"] = bool(t["enabled"])
    return sorted(repos.values(), key=lambda r: r["last_activity"] or "", reverse=True)
