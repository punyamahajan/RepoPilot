"""Mobile companion data: analyses, questions, activity, repositories and Q&A history."""

import json
from unittest.mock import patch

from flask import Flask
import pytest

from codeimpact.auth import AuthService
from codeimpact.operations import OperationalStore
from dashboard.mobile_api import create_mobile_blueprint
from dashboard.mobile_data import ReportIndex, repository_name

PREFIX = "/api/mobile/v1"


def report(report_id, *, risk="High", created="2026-12-02T10:00:00+00:00", repository="C:\\code\\RepoPilot\\data\\demo",
           trigger="manual", description="raise the fee to 0.7"):
    return {
        "id": report_id, "created_at": created, "risk": risk, "summary": "1 change seed, 2 affected, 1 test",
        "description": description, "repository": repository, "trigger": trigger, "commit": "abc1234def",
        "changed_files": ["pricing.py"], "recommended_tests": [{"file": "tests/test_pricing.py", "command": ["python", "-m", "pytest", "tests/test_pricing.py"]}],
        "affected": [{"file": "pricing.py", "risk": "High"}, {"file": "checkout.py", "risk": "Medium"}, {"file": "api.py", "risk": "Low"}],
        "duration_seconds": 0.4, "coverage": {"files": 9, "edges": 12},
        "ai": {"status": "ok", "provider": "openai", "model": "gpt-4o-mini", "findings": [{"file": "checkout.py", "risk": "Medium", "reasoning": "uses fee", "suggestion": "test totals"}]},
        "explanation": {"summary": "Changing pricing.py affects checkout.", "impacts": [{"file": "checkout.py", "risk": "Medium", "why": "imports fee", "what_could_break": "totals"}],
                        "tests": [{"file": "tests/test_pricing.py", "what_it_checks": "fees", "why_run": "covers fee"}],
                        "fixes": [{"file": "pricing.py", "steps": [{"action": "keep the signature"}]}]},
        "evidence": [{"text": "x" * 5000}], "graph": {"nodes": [], "edges": []},
    }


@pytest.fixture
def api(tmp_path):
    state = tmp_path / "state"
    (state / "reports").mkdir(parents=True)
    store = OperationalStore(state / "operations.sqlite3")
    auth = AuthService(store)
    app = Flask(__name__)
    app.register_blueprint(create_mobile_blueprint(store, auth, state_dir=state,
                                                   repository_resolver=lambda v: tmp_path, evaluation_path=tmp_path / "e"))
    auth.bootstrap("admin", "admin has a long password")
    auth.create_user("viewer", "viewer has a long password", "read_only")
    client = app.test_client()
    client.post(f"{PREFIX}/auth/login", json={"username": "viewer", "password": "viewer has a long password"})
    return client, store, state / "reports"


def write(directory, data):
    (directory / f"{data['id']}.json").write_text(json.dumps(data), encoding="utf-8")


def test_repository_names_are_readable_for_windows_linux_and_clones():
    assert repository_name("C:\\code\\RepoPilot\\data\\codeimpact_demo") == "codeimpact_demo"
    assert repository_name("/repopilot/.codeimpact/repos/github__punyamahajan__Margdarshak") == "punyamahajan/Margdarshak"
    assert repository_name(".") == "This project"


def test_analyses_list_filters_and_detail_is_phone_sized(api):
    client, _, reports = api
    write(reports, report("a" * 32, risk="High", created="2026-12-02T10:00:00+00:00"))
    write(reports, report("b" * 32, risk="Low", created="2026-12-03T10:00:00+00:00", trigger="watchdog",
                          repository="/srv/.codeimpact/repos/github__acme__shop", description=""))
    (reports / "broken.json").write_text("{nope", encoding="utf-8")

    data = client.get(f"{PREFIX}/analyses").get_json()["data"]
    assert [item["id"][0] for item in data["items"]] == ["b", "a"] and data["total"] == 2
    first = data["items"][1]
    assert first["repository"] == "demo" and first["trigger"] == "website" and first["affected_count"] == 2
    assert client.get(f"{PREFIX}/analyses?risk=High").get_json()["data"]["matching"] == 1
    watchdog = client.get(f"{PREFIX}/analyses?trigger=watchdog").get_json()["data"]["items"]
    assert watchdog[0]["repository"] == "acme/shop" and watchdog[0]["commit"] == "abc1234def"
    assert client.get(f"{PREFIX}/analyses?repository=acme/shop").get_json()["data"]["matching"] == 1

    detail = client.get(f"{PREFIX}/analyses/{'a' * 32}").get_json()["data"]
    assert detail["explanation"] == "Changing pricing.py affects checkout."
    assert detail["tests"][0]["command"] == "python -m pytest tests/test_pricing.py"
    assert detail["fixes"][0]["steps"] == ["keep the signature"] and detail["ai"]["findings"][0]["file"] == "checkout.py"
    assert "evidence" not in detail and "graph" not in detail  # heavy fields are never sent to phones
    assert len(json.dumps(detail)) < len((reports / f"{'a' * 32}.json").read_text()) / 2


def test_analysis_detail_rejects_bad_ids(api):
    client, _, _ = api
    for bad in ("..%2F..%2Fetc", "ZZZ", "x" * 70):
        assert client.get(f"{PREFIX}/analyses/{bad}").status_code == 404
    assert client.get(f"{PREFIX}/analyses?limit=0").status_code == 400


def test_report_index_cache_refreshes_when_a_file_changes(tmp_path):
    write(tmp_path, report("c" * 32, risk="Low"))
    index = ReportIndex(tmp_path)
    assert index.summaries()[0]["risk"] == "Low"
    path = tmp_path / f"{'c' * 32}.json"
    data = json.loads(path.read_text()); data["risk"] = "High"
    path.write_text(json.dumps(data))
    import os
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
    assert index.summaries()[0]["risk"] == "High"
    path.unlink()
    assert index.summaries() == []


def test_questions_history_round_trip_and_never_keeps_more_than_needed(api):
    client, store, _ = api
    long_answer = "A" * 20000
    store.record_question(question="Where is the fee computed?", repository="C:\\code\\RepoPilot\\data\\demo", asked_by="admin",
                          answers=[{"model": "gpt-4o-mini", "provider": "openai", "status": "answered", "response": long_answer,
                                    "latency_seconds": 1.2, "retrieved_chunks": ["secret code"], "api_key": "sk-should-not-be-kept"}],
                          sources=["pricing.py"])
    listing = client.get(f"{PREFIX}/questions").get_json()["data"]["items"]
    assert listing[0]["question"] == "Where is the fee computed?" and listing[0]["models"] == ["gpt-4o-mini"]
    assert len(listing[0]["preview"]) <= 220
    detail = client.get(f"{PREFIX}/questions/{listing[0]['id']}").get_json()["data"]
    assert len(detail["answers"][0]["response"]) == OperationalStore.QA_ANSWER_LIMIT
    assert set(detail["answers"][0]) == {"model", "provider", "status", "response", "latency_seconds"}
    assert "sk-should-not-be-kept" not in json.dumps(detail) and "secret code" not in json.dumps(detail)
    assert client.get(f"{PREFIX}/questions/999").status_code == 404


def test_activity_and_repositories_correlate_website_work(api):
    client, store, reports = api
    write(reports, report("d" * 32, created="2026-12-02T09:00:00+00:00"))
    store.record_question(question="What calls checkout?", repository="C:\\code\\RepoPilot\\data\\demo", asked_by="admin",
                          answers=[{"model": "m", "status": "answered", "response": "x"}], sources=[])
    store.create_alert(severity="high", category="watchdog", title="Monitoring failed", message="boom", source="watchdog")
    feed = client.get(f"{PREFIX}/activity").get_json()["data"]["items"]
    assert {item["type"] for item in feed} >= {"analysis", "question", "alert"}
    assert feed == sorted(feed, key=lambda item: item["time"], reverse=True)
    repos = client.get(f"{PREFIX}/repositories").get_json()["data"]["items"]
    demo = next(r for r in repos if r["name"] == "demo")
    assert demo["analyses"] == 1 and demo["questions"] == 1 and demo["last_risk"] == "High"
    overview = client.get(f"{PREFIX}/overview").get_json()["data"]
    assert overview["activity_7d"]["questions"] == 1


def test_companion_endpoints_require_sign_in(tmp_path):
    state = tmp_path / "s"
    store = OperationalStore(state / "operations.sqlite3")
    app = Flask(__name__)
    app.register_blueprint(create_mobile_blueprint(store, AuthService(store), state_dir=state,
                                                   repository_resolver=lambda v: tmp_path, evaluation_path=tmp_path / "e"))
    client = app.test_client()
    for path in ("/analyses", f"/analyses/{'a' * 32}", "/questions", "/questions/1", "/activity", "/repositories"):
        assert client.get(f"{PREFIX}{path}").status_code == 401, path


def test_website_questions_are_recorded_with_the_signed_in_user(monkeypatch, tmp_path):
    import dashboard.app as web
    store = OperationalStore(tmp_path / "ops.sqlite3")
    monkeypatch.setattr(web, "OPS_STORE", store)
    generated = {"text": "Fees live in pricing.py:3", "prompt_tokens": 5, "completion_tokens": 7, "latency_seconds": 0.1}
    with patch("dashboard.app.llm.generate", return_value=generated):
        response = web.app.test_client().post("/api/ask", json={"question": "Where are fees computed?", "model": "codellama",
                                                                 "repository": "data/codeimpact_demo"},
                                              environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert response.status_code == 200
    saved = store.list_questions()
    assert saved and saved[0]["question"] == "Where are fees computed?" and saved[0]["asked_by"] == "local"
    assert saved[0]["repository"] == "data/codeimpact_demo"


def test_cloud_server_without_local_models_explains_how_to_add_a_key(monkeypatch):
    import dashboard.app as web
    monkeypatch.setattr(web, "LOCAL_MODELS_ENABLED", False)
    client = web.app.test_client()
    local = {"REMOTE_ADDR": "127.0.0.1"}
    ask = client.post("/api/ask", json={"question": "q", "model": "active", "repository": "data/codeimpact_demo"}, environ_base=local)
    assert ask.status_code == 400 and ask.get_json()["code"] == "model_not_configured"
    assert "Model settings" in ask.get_json()["error"]
    providers = client.get("/api/llm/providers", environ_base=local).get_json()
    assert providers["benchmark_models"] == [] and providers["local_models"] is False
    page = client.get("/", environ_base=local).get_data(as_text=True)
    assert "(local benchmark)" not in page


def test_cloud_analysis_without_a_model_runs_static_analysis(monkeypatch):
    import dashboard.app as web
    captured = {}
    monkeypatch.setattr(web, "LOCAL_MODELS_ENABLED", False)
    monkeypatch.setattr(web.service, "submit", lambda req, llm_config: captured.update(use_llm=req.use_llm) or {"id": "job"})
    response = web.app.test_client().post("/api/analyses", json={"description": "change fee", "use_llm": True, "model": "active",
                                                                  "repository": "data/codeimpact_demo"},
                                          environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert response.status_code == 202 and captured["use_llm"] is False
