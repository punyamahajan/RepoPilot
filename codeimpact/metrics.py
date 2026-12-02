"""Framework-neutral aggregation for saved reports and evaluation records.

This module reads no Flask globals and maintains no analysis state. Callers may pass
already-loaded report dictionaries to :func:`aggregate_report_metrics`, or use the
small filesystem adapter :func:`load_report_metrics`. Saved Q&A evaluation records
are summarized through the existing ``evaluation.analyze_results`` implementation so
the dashboard and future mobile adapter do not maintain competing metric formulas.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from evaluation.analyze_results import (
    CATEGORY_LABELS,
    aggregate_by_category,
    aggregate_results,
    select_category_winners,
)


RISK_LEVELS = ("High", "Medium", "Low", "Unknown")
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}")
_REPORT_STRING_FIELDS = ("id", "created_at", "summary", "repository")
_REPORT_LIST_FIELDS = ("changed_files", "affected", "recommended_tests")
_EVALUATION_REQUIRED_NUMBERS = (
    "accuracy",
    "relevance",
    "retrieval_quality",
    "latency_seconds",
    "total_tokens",
)
_EVALUATION_OPTIONAL_NUMBERS = (
    "cpu_percent_avg",
    "memory_mb_avg",
    "ollama_cpu_percent_avg",
    "ollama_memory_mb_avg",
    "gpu_utilization_percent_avg",
    "gpu_memory_mb_avg",
)


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) else 0.0


def _mean(values: Iterable[float]) -> float:
    items = list(values)
    return round(sum(items) / len(items), 2) if items else 0.0


def _finite_nonnegative(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) >= 0
    )


def _valid_report(report: Mapping[str, Any]) -> bool:
    if any(not isinstance(report.get(field), str) or not report[field].strip()
           for field in _REPORT_STRING_FIELDS):
        return False
    try:
        datetime.fromisoformat(report["created_at"].replace("Z", "+00:00"))
    except ValueError:
        return False
    if report.get("risk") not in RISK_LEVELS:
        return False
    if any(not isinstance(report.get(field), list) for field in _REPORT_LIST_FIELDS):
        return False
    if not _finite_nonnegative(report.get("duration_seconds")):
        return False
    coverage = report.get("coverage")
    if not isinstance(coverage, Mapping) or not _finite_nonnegative(coverage.get("files")):
        return False
    ai = report.get("ai")
    if (
        not isinstance(ai, Mapping)
        or not isinstance(ai.get("status"), str)
        or not ai["status"].strip()
        or not isinstance(ai.get("findings"), list)
    ):
        return False
    trigger = report.get("trigger", "manual")
    return isinstance(trigger, str) and bool(trigger.strip())


def _valid_evaluation(record: Mapping[str, Any]) -> bool:
    if any(
        not isinstance(record.get(field), str) or not record[field].strip()
        for field in ("model", "category")
    ):
        return False
    response = record.get("response", "")
    error = record.get("error")
    if not isinstance(response, str) or (error is not None and not isinstance(error, str)):
        return False
    successful = not error and bool(response.strip())
    if not successful:
        return True
    if any(not _finite_nonnegative(record.get(field)) for field in _EVALUATION_REQUIRED_NUMBERS):
        return False
    if any(
        field in record and not _finite_nonnegative(record[field])
        for field in _EVALUATION_OPTIONAL_NUMBERS
    ):
        return False
    if any(not 0 <= float(record[field]) <= 1 for field in ("accuracy", "relevance", "retrieval_quality")):
        return False
    if not isinstance(record.get("hallucinated"), bool):
        return False
    return record.get("test_passed") is None or isinstance(record.get("test_passed"), bool)


def _recent_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: report.get(key)
        for key in (
            "id",
            "created_at",
            "summary",
            "risk",
            "repository",
            "trigger",
            "changed_files",
        )
    }


def aggregate_report_metrics(
    reports: Iterable[Mapping[str, Any]],
    *,
    recent_limit: int = 10,
) -> dict[str, Any]:
    """Aggregate operational metrics from current CodeImpact report dictionaries.

    Non-mapping records are skipped and counted in ``data_quality``. Missing optional
    fields are treated as zero/unknown so older reports remain readable. No benchmark
    or ROI assumptions are mixed into these observed report metrics.
    """

    if isinstance(recent_limit, bool) or not isinstance(recent_limit, int):
        raise ValueError("recent_limit must be an integer.")
    if not 0 <= recent_limit <= 100:
        raise ValueError("recent_limit must be between 0 and 100.")

    valid: list[Mapping[str, Any]] = []
    skipped = 0
    invalid = 0
    for report in reports:
        if isinstance(report, Mapping) and _valid_report(report):
            valid.append(report)
        else:
            skipped += 1
            if isinstance(report, Mapping):
                invalid += 1

    risks: Counter[str] = Counter()
    triggers: Counter[str] = Counter()
    per_day: Counter[str] = Counter()
    hot_files: Counter[str] = Counter()
    ai_status: Counter[str] = Counter()
    validated_findings = 0

    for report in valid:
        risk = report.get("risk")
        risks[risk if risk in RISK_LEVELS else "Unknown"] += 1

        trigger = report.get("trigger")
        triggers[trigger.strip() if isinstance(trigger, str) and trigger.strip() else "manual"] += 1

        created_at = report.get("created_at")
        if isinstance(created_at, str) and _DATE_PREFIX.match(created_at):
            per_day[created_at[:10]] += 1

        for affected in _list(report.get("affected")):
            item = _mapping(affected)
            file_name = item.get("file")
            if (
                isinstance(file_name, str)
                and file_name
                and item.get("relationship") != "changed"
            ):
                hot_files[file_name] += 1

        ai = _mapping(report.get("ai"))
        status = ai.get("status")
        ai_status[status if isinstance(status, str) and status else "disabled"] += 1
        validated_findings += len(_list(ai.get("findings")))

    days = sorted(per_day)[-14:]
    newest = sorted(
        valid,
        key=lambda report: report.get("created_at")
        if isinstance(report.get("created_at"), str)
        else "",
        reverse=True,
    )[:recent_limit]

    return {
        "classification": "observed_saved_report_metrics",
        "reports": len(valid),
        "risk": {risk: risks.get(risk, 0) for risk in RISK_LEVELS},
        "trigger": dict(sorted(triggers.items())),
        "avg_affected": _mean(len(_list(report.get("affected"))) for report in valid),
        "avg_tests": _mean(len(_list(report.get("recommended_tests"))) for report in valid),
        "avg_duration_s": _mean(_number(report.get("duration_seconds")) for report in valid),
        "avg_files_indexed": _mean(
            _number(_mapping(report.get("coverage")).get("files")) for report in valid
        ),
        "per_day": [{"day": day, "count": per_day[day]} for day in days],
        "hot_files": [
            {"file": file_name, "count": count}
            for file_name, count in hot_files.most_common(8)
        ],
        "ai": {
            "status": dict(sorted(ai_status.items())),
            "validated_findings": validated_findings,
        },
        "recent_reports": [_recent_summary(report) for report in newest],
        "data_quality": {"skipped_records": skipped, "invalid_records": invalid},
    }


def load_report_metrics(
    reports_directory: str | Path,
    *,
    limit: int = 500,
    recent_limit: int = 10,
) -> dict[str, Any]:
    """Load newest report JSON files and aggregate them without application globals."""

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
        raise ValueError("limit must be an integer between 1 and 10000.")
    directory = Path(reports_directory)
    files: list[Path] = []
    available = False
    storage_status = "missing"
    try:
        if directory.exists() and not directory.is_dir():
            storage_status = "not_directory"
        elif directory.is_dir():
            available = True
            storage_status = "available"
    except OSError:
        storage_status = "unreadable"
    if available:
        try:
            files = sorted(
                directory.glob("*.json"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )[:limit]
        except OSError:
            files = []
            available = False
            storage_status = "unreadable"

    reports: list[Mapping[str, Any]] = []
    read_errors = 0
    for path in files:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            read_errors += 1
            continue
        if isinstance(value, Mapping):
            reports.append(value)
        else:
            read_errors += 1

    result = aggregate_report_metrics(reports, recent_limit=recent_limit)
    result["available"] = available
    result["storage_status"] = storage_status
    result["data_quality"].update(
        {
            "files_considered": len(files),
            "read_errors": read_errors,
        }
    )
    return result


def aggregate_evaluation_metrics(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize saved Q&A evaluation records through existing project helpers."""

    supplied = list(records)
    valid = [record for record in supplied if isinstance(record, Mapping)]
    complete = [record for record in valid if _valid_evaluation(record)]
    skipped = len(supplied) - len(complete)
    invalid = sum(not _valid_evaluation(record) for record in valid)
    if not complete:
        return {
            "classification": "measured_saved_evaluation_metrics",
            "available": False,
            "models": [],
            "categories": [],
            "data_quality": {"skipped_records": skipped, "invalid_records": invalid},
        }

    overall = aggregate_results(complete)
    category_values = aggregate_by_category(complete)
    winners = select_category_winners(category_values)
    return {
        "classification": "measured_saved_evaluation_metrics",
        "available": True,
        "models": [{"model": model, **values} for model, values in overall.items()],
        "categories": [
            {
                "category": category,
                "label": CATEGORY_LABELS.get(category, category),
                "winner": winner["model"],
                "metric": winner["primary_metric"],
                "value": winner["primary_value"],
                "completion_rate": winner["completion_rate"],
            }
            for category, winner in winners.items()
        ],
        "data_quality": {"skipped_records": skipped, "invalid_records": invalid},
    }
