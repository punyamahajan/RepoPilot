"""Static guards for the Google Cloud deployment files."""

from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"


def pins(path):
    return {m.group(1).lower(): m.group(2) for m in re.finditer(r"^([A-Za-z0-9_.-]+)==([^\s#]+)", path.read_text(encoding="utf-8"), re.M)}


def test_cloud_requirements_are_a_consistent_subset_of_project_pins():
    cloud = pins(DEPLOY / "requirements-cloud.txt")
    project = {}
    for name in ("requirements.txt", "requirements-dashboard.txt", "codeimpact/requirements.txt"):
        project.update(pins(ROOT / name))
    assert cloud, "no pinned cloud requirements"
    for package, version in cloud.items():
        assert project.get(package) == version, (package, version, project.get(package))
    assert "chromadb" not in cloud and "pytest" not in cloud


def test_production_image_is_non_root_slim_and_health_checked():
    dockerfile = (DEPLOY / "Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.count("FROM python:3.12-slim") == 2  # multi-stage
    assert "USER codeimpact" in dockerfile and "HEALTHCHECK" in dockerfile and "/ready" in dockerfile
    assert "tini" in dockerfile and "--workers\", \"1\"" in dockerfile
    assert "COPY . " not in dockerfile  # only application folders are copied
    assert ".codeimpact" not in re.findall(r"^COPY[^\n]*", dockerfile, re.M)


def test_build_context_and_git_exclude_local_state_and_secrets():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert {".codeimpact", ".venv", ".git", "deploy/.env"} <= set(ignored)
    assert "deploy/.env" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()


def test_cloud_compose_exposes_only_the_proxy_and_requires_login():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((DEPLOY / "docker-compose.cloud.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"dashboard", "watchdog", "proxy"}
    assert "ports" not in services["dashboard"] and "ports" not in services["watchdog"]
    assert {"80:80", "443:443"} <= set(services["proxy"]["ports"])
    for name in ("dashboard", "watchdog"):
        service = services[name]
        env = service["environment"]
        assert env["CODEIMPACT_AUTH_MODE"] == "required" and env["CODEIMPACT_PROXY_HOPS"] == "1"
        assert env["CODEIMPACT_COOKIE_SECURE"] == "1"
        assert service["read_only"] is True and service["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
        assert "state:/app/.codeimpact" in service["volumes"]
    assert services["watchdog"]["command"] == ["python", "-m", "codeimpact.worker"]
    caddy = (DEPLOY / "Caddyfile").read_text(encoding="utf-8")
    assert "name dashboard" in caddy and "port 5050" in caddy  # load-balanced dashboard containers


def test_vm_setup_script_targets_the_deployment_branch_and_keeps_lf():
    script = (DEPLOY / "gcp" / "setup-vm.sh").read_bytes()
    assert b"\r\n" not in script
    text = script.decode("utf-8")
    assert text.startswith("#!/usr/bin/env bash") and "set -euo pipefail" in text
    assert "feature/unified-mobile-integration" in text and "download.docker.com" in text
    assert "*.sh text eol=lf" in (ROOT / ".gitattributes").read_text(encoding="utf-8")


def test_web_tier_is_load_balanced_with_sticky_sessions_and_one_worker():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((DEPLOY / "docker-compose.cloud.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["dashboard"]["deploy"]["replicas"] == "${CODEIMPACT_WEB_REPLICAS:-2}"
    assert "replicas" not in services["watchdog"].get("deploy", {})  # single Watchdog owner
    assert services["dashboard"]["environment"]["CODEIMPACT_LOCAL_MODELS"] == "0"
    caddy = (DEPLOY / "Caddyfile").read_text(encoding="utf-8")
    for directive in ("dynamic a", "name dashboard", "port 5050", "lb_policy cookie", "lb_try_duration",
                      "fail_duration", "max_fails", "unhealthy_status"):
        assert directive in caddy, directive
