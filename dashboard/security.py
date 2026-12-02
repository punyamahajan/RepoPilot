"""Application-wide route policy for the primary Flask application.

Every endpoint is classified here. Anything not listed is denied (fail closed), and a
regression test asserts that every registered route has a classification.

Two access paths exist:

* **Trusted local request**: a loopback client, a loopback ``Host`` header, and no
  proxy-forwarding headers. This preserves the original single-user workflow on the
  machine running CodeImpact. ``CODEIMPACT_AUTH_MODE=required`` disables it.
* **Everyone else** (reverse proxy, VPN, LAN, Docker port mapping): must hold an
  operations session whose role grants the route's permission, and must send the
  session's CSRF token on every state-changing request.

The authenticated ``/api/mobile/v1`` blueprint enforces its own login, RBAC and CSRF
for every request, including local ones.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, g, jsonify, request

from codeimpact.auth import AuthService

OPS_COOKIE = "codeimpact_ops_session"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
FORWARDING_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

PUBLIC = "public"  # no data beyond liveness/static shell
SHELL = "shell"    # page shell; private content only rendered for authorised viewers
BLUEPRINT = "blueprint"  # protected by the mobile API blueprint itself

# endpoint -> {METHOD: classification or permission}; "*" matches any method.
ROUTE_POLICY: dict[str, dict[str, str]] = {
    # Liveness, PWA shell and static assets.
    "health": {"*": PUBLIC},
    "readiness": {"*": PUBLIC},
    "pwa_manifest": {"*": PUBLIC},
    "pwa_service_worker": {"*": PUBLIC},
    "pwa_offline": {"*": PUBLIC},
    "mobile_app": {"*": PUBLIC},  # app shell only; data comes from authenticated APIs
    "static": {"*": PUBLIC},
    "serve_assets": {"*": PUBLIC},
    "codeimpact_index": {"*": PUBLIC},  # built React bundle; all data comes from protected APIs
    "index": {"*": SHELL},
    # Evaluation evidence.
    "api_benchmark_series": {"GET": "insights.read"},
    # Repository content and analysis.
    "repository_info": {"GET": "repository.read"},
    "create_analysis": {"POST": "analysis.run"},
    "ask": {"POST": "analysis.run"},
    "jobs": {"GET": "reports.read"},
    "get_job": {"GET": "reports.read"},
    "reports": {"GET": "reports.read"},
    "report_json": {"GET": "reports.read"},
    "get_report_markdown": {"GET": "reports.read"},
    # In-process (legacy) watch mode.
    "watch_status": {"GET": "monitoring.read", "POST": "monitoring.write"},
    # Model settings and the encrypted credential vault.
    "llm_providers": {"GET": "dashboard.read"},
    "llm_config": {"GET": "dashboard.read", "POST": "llm.configure", "DELETE": "llm.configure"},
    "llm_models": {"POST": "llm.configure"},
    # Remote repositories (network access, disk writes, access tokens).
    "remote_branches": {"POST": "repository.manage"},
    "remote_repositories": {"GET": "repository.read", "POST": "repository.manage", "DELETE": "repository.manage"},
}


def _truthy(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def auth_mode() -> str:
    mode = os.getenv("CODEIMPACT_AUTH_MODE", "local").strip().lower()
    return mode if mode in {"local", "required"} else "required"


def is_local_request() -> bool:
    """True only for a request that demonstrably originates on this machine."""
    if auth_mode() == "required":
        return False
    if any(request.headers.get(name) for name in FORWARDING_HEADERS):
        return False
    try:
        if not ipaddress.ip_address((request.remote_addr or "").split("%")[0]).is_loopback:
            return False
    except ValueError:
        return False
    host = (urlsplit("//" + (request.host or "")).hostname or "").lower()
    return host in LOOPBACK_HOSTS


def classify(endpoint: str | None, method: str) -> str | None:
    if endpoint is None:
        return None
    if endpoint.startswith("mobile_api."):
        return BLUEPRINT
    policy = ROUTE_POLICY.get(endpoint)
    if policy is None:
        return None
    return policy.get(method) or policy.get("*") or (policy.get("GET") if method == "HEAD" else None)


def _deny(message: str, status: int, code: str):
    response = jsonify({"error": message, "code": code})
    response.headers["Cache-Control"] = "no-store"
    return response, status


def install(app: Flask, auth: AuthService) -> None:
    """Register the policy gate and response hardening on the application."""

    @app.before_request
    def enforce_route_policy():
        if request.endpoint is None:  # 404 / 405 handled by Flask
            return None
        g.local_request = is_local_request()
        g.viewer_session = None
        decision = classify(request.endpoint, request.method)
        if decision is None:
            return _deny("This route has no security classification and is disabled.", 403, "unclassified_route")
        if decision in {PUBLIC, BLUEPRINT}:
            return None
        session = auth.authenticate(request.cookies.get(OPS_COOKIE))
        g.viewer_session = session
        if decision == SHELL:
            return None
        if g.local_request:
            # Trusted single-user workflow. Cross-site writes are still refused.
            if request.method not in SAFE_METHODS and request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
                return _deny("Cross-site writes are disabled.", 403, "cross_site")
            return None
        if session is None:
            return _deny("Sign in to the CodeImpact command centre to use this feature.", 401, "authentication_required")
        if request.method not in SAFE_METHODS and not auth.verify_csrf(session, request.headers.get("X-CSRF-Token")):
            return _deny("A valid CSRF token is required.", 403, "csrf_failed")
        if not auth.role_allows(session["role"], decision):
            return _deny("Your role does not permit this operation.", 403, "forbidden")
        return None

    @app.after_request
    def harden_response(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.path.startswith("/api/") or classify(request.endpoint, request.method) == SHELL:
            # Private data and the personalised page shell must never be cached by
            # browsers, proxies or the service worker.
            response.headers["Cache-Control"] = "no-store"
        return response


def viewer_may_see_private_content() -> bool:
    """Whether the page shell may embed evaluation/report content for this viewer."""
    session = getattr(g, "viewer_session", None)
    return bool(getattr(g, "local_request", False) or (session and AuthService.role_allows(session["role"], "insights.read")))


def describe_policy() -> list[dict[str, Any]]:
    return [
        {"endpoint": endpoint, "method": method, "requirement": requirement}
        for endpoint, methods in sorted(ROUTE_POLICY.items())
        for method, requirement in sorted(methods.items())
    ]
