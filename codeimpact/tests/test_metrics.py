"""Tests for framework-neutral report and evaluation aggregation."""

import json
from pathlib import Path

import pytest

from evaluation.analyze_results import aggregate_results
from codeimpact.metrics import (
    aggregate_evaluation_metrics,
    aggregate_report_metrics,
    load_report_metrics,
)


def report(report_id, created_at, risk, **overrides):
    value = {
        "id": report_id,
        "created_at": created_at,
        "summary": f"Report {report_id}",
        "risk": risk,
        "repository": "/repo",
        "trigger": "manual",
        "changed_files": ["core.py"],
        "affected": [],
        "recommended_tests": [],
        "duration_seconds": 0,
        "coverage": {"files": 0},
        "ai": {"status": "disabled", "findings": []},
    }
    value.update(overrides)
    return value


def evaluation_record(model="model-a", category="code explanation", question_id="q1", **overrides):
    value = {
        "model": model,
        "category": category,
        "question_id": question_id,
        "response": "answer",
        "error": None,
        "accuracy": 1.0,
        "relevance": 0.75,
        "retrieval_quality": 1.0,
        "latency_seconds": 2.0,
        "total_tokens": 100,
        "hallucinated": False,
        "test_passed": True,
    }
    value.update(overrides)
    return value


def test_empty_report_metrics_are_schema_stable_and_contain_no_assumed_benchmarks():
    metrics = aggregate_report_metrics([])

    assert metrics["classification"] == "observed_saved_report_metrics"
    assert metrics["reports"] == 0
    assert metrics["risk"] == {"High": 0, "Medium": 0, "Low": 0, "Unknown": 0}
    assert metrics["avg_affected"] == metrics["avg_tests"] == 0
    assert metrics["recent_reports"] == []
    assert "benchmark" not in metrics


def test_multiple_reports_aggregate_risk_history_hot_files_ai_and_recent_summaries():
    metrics = aggregate_report_metrics(
        [
            report(
                "older",
                "2026-12-01T10:00:00+00:00",
                "High",
                affected=[
                    {"file": "core.py", "relationship": "changed"},
                    {"file": "api.py", "relationship": "direct"},
                ],
                recommended_tests=[{"file": "test_api.py"}],
                duration_seconds=2,
                coverage={"files": 10},
                ai={"status": "completed", "findings": [{"file": "api.py"}]},
            ),
            report(
                "newer",
                "2026-12-02T10:00:00+00:00",
                "Medium",
                trigger="watcher",
                changed_files=["other.py"],
                affected=[{"file": "api.py", "relationship": "transitive"}],
                recommended_tests=[{"file": "test_one.py"}, {"file": "test_two.py"}],
                duration_seconds=4,
                coverage={"files": 20},
                ai={"status": "disabled", "findings": []},
            ),
        ],
        recent_limit=1,
    )

    assert metrics["reports"] == 2
    assert metrics["risk"]["High"] == metrics["risk"]["Medium"] == 1
    assert metrics["trigger"] == {"manual": 1, "watcher": 1}
    assert metrics["avg_affected"] == 1.5
    assert metrics["avg_tests"] == 1.5
    assert metrics["avg_duration_s"] == 3
    assert metrics["avg_files_indexed"] == 15
    assert metrics["hot_files"] == [{"file": "api.py", "count": 2}]
    assert metrics["ai"]["validated_findings"] == 1
    assert metrics["recent_reports"][0]["id"] == "newer"
    assert metrics["recent_reports"][0]["changed_files"] == ["other.py"]


def test_partial_and_invalid_report_fields_do_not_break_aggregation():
    metrics = aggregate_report_metrics(
        [report("partial", "not-a-date", "Critical", coverage=None, affected=None), None]  # type: ignore[list-item]
    )

    assert metrics["reports"] == 0
    assert metrics["risk"]["Unknown"] == 0
    assert metrics["per_day"] == []
    assert metrics["avg_files_indexed"] == 0
    assert metrics["data_quality"]["skipped_records"] == 2
    assert metrics["data_quality"]["invalid_records"] == 1


def test_empty_mapping_and_nonfinite_report_metrics_are_not_observed_results():
    metrics = aggregate_report_metrics(
        [
            {},
            report(
                "nan-duration",
                "2026-12-02T10:00:00+00:00",
                "Low",
                duration_seconds=float("nan"),
            ),
        ]
    )

    assert metrics["reports"] == 0
    assert metrics["trigger"] == {}
    assert metrics["recent_reports"] == []
    assert metrics["data_quality"] == {
        "skipped_records": 2,
        "invalid_records": 2,
    }


def test_report_loader_skips_malformed_json_and_missing_directories(tmp_path: Path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "valid.json").write_text(
        json.dumps(report("valid", "2026-12-02T10:00:00+00:00", "Low")),
        encoding="utf-8",
    )
    (reports / "broken.json").write_text("{", encoding="utf-8")

    loaded = load_report_metrics(reports)
    missing = load_report_metrics(tmp_path / "missing")

    assert loaded["reports"] == 1
    assert loaded["available"] is True
    assert loaded["storage_status"] == "available"
    assert loaded["data_quality"] == {
        "skipped_records": 0,
        "invalid_records": 0,
        "files_considered": 2,
        "read_errors": 1,
    }
    assert missing["reports"] == 0
    assert missing["available"] is False
    assert missing["storage_status"] == "missing"
    assert missing["data_quality"]["files_considered"] == 0


def test_existing_empty_report_directory_is_available(tmp_path: Path):
    reports = tmp_path / "reports"
    reports.mkdir()

    metrics = load_report_metrics(reports)

    assert metrics["available"] is True
    assert metrics["storage_status"] == "available"
    assert metrics["reports"] == 0


def test_evaluation_metrics_reuse_existing_aggregation_results():
    records = [
        evaluation_record("model-a", accuracy=1.0),
        evaluation_record("model-b", accuracy=0.5),
    ]
    metrics = aggregate_evaluation_metrics(records)
    expected = aggregate_results(records)

    assert metrics["available"] is True
    assert {row["model"]: row["accuracy"] for row in metrics["models"]} == {
        model: values["accuracy"] for model, values in expected.items()
    }
    assert metrics["categories"][0]["winner"] == "model-a"
    assert metrics["classification"] == "measured_saved_evaluation_metrics"


def test_empty_or_incomplete_evaluation_records_are_unavailable_not_invented():
    empty = aggregate_evaluation_metrics([])
    incomplete = aggregate_evaluation_metrics([{"model": "model-a"}, None])  # type: ignore[list-item]

    assert empty["available"] is False
    assert incomplete["available"] is False
    assert incomplete["data_quality"]["skipped_records"] == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"accuracy": float("nan")},
        {"relevance": float("inf")},
        {"latency_seconds": -1},
        {"total_tokens": "100"},
        {"hallucinated": "false"},
    ],
)
def test_invalid_evaluation_values_are_not_labelled_measured(overrides):
    metrics = aggregate_evaluation_metrics([evaluation_record(**overrides)])

    assert metrics["available"] is False
    assert metrics["models"] == []
    assert metrics["data_quality"] == {
        "skipped_records": 1,
        "invalid_records": 1,
    }


@pytest.mark.parametrize("kwargs", [{"recent_limit": -1}, {"recent_limit": 101}])
def test_report_metric_limits_are_validated(kwargs):
    with pytest.raises(ValueError, match="recent_limit"):
        aggregate_report_metrics([], **kwargs)


def test_loader_limit_is_validated(tmp_path: Path):
    with pytest.raises(ValueError, match="limit"):
        load_report_metrics(tmp_path, limit=0)
