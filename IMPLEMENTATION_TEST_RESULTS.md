# CodeImpact AI Implementation Test Results

Last updated: 2026-12-02 (Asia/Calcutta), final acceptance pass. Linux sandbox, Python 3.10, separate venv. All pytest commands: `PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider <target>`.

## History

| Checkpoint | Result |
|---|---|
| Original baseline (Windows `.venv`, previous agent) | 141 passed |
| Continuation baseline (this sandbox) | 185 passed, 41 subtests |
| End of previous session | 237 passed, 6 skipped |
| **Final full regression** (`.`) | **375 passed, 12 skipped, 41 subtests, 0 failed** (89.5 s) |

Skips: all 12 are `tests/test_browser_responsive.py` — "Chromium unavailable: Executable doesn't exist" (download blocked).

## New in this pass

| File | Tests | Result |
|---|---|---|
| `tests/test_route_security.py` (route classification, fail-closed, anonymous/read-only/operational/admin matrix on every legacy route, CSRF on every write incl. foreign token, local trust and proxy masquerade, required mode, bootstrap via proxy, escalation, revoked/deactivated sessions, forged cookie, restricted shell, headers, dev-server bind guard) | 116 | passed |
| `codeimpact/tests/test_supervisor.py` (real worker processes) | 4 | passed |
| `codeimpact/tests/test_backup_recovery.py` | 9 | passed |
| `codeimpact/tests/test_notify.py` (real local HTTP receiver) | 8 | passed |
| `tests/test_pwa.py` (+1: release-derived cache version) | 11 | passed |
| `tests/test_browser_responsive.py` (expanded 6 → 12) | 12 | skipped (blocked) |

Modified existing tests: `tests/test_llm_providers.py` (one assertion strengthened, see progress §1); `codeimpact/tests/test_command_centre_api.py::test_report_history_*` (my earlier test used invalid report shapes and a `<= 2` bound; now uses valid reports and asserts exact ids/total).

## Live verification against running processes

- **Local default mode** (Werkzeug, temp state) — `python live_smoke.py`: **23/23** (unchanged single-user workflow, RBAC on command centre, backups, restore test, path rejection, logout, JSON logs).
- **Production mode under gunicorn 23** (`AUTH_MODE=required`, `PROXY_HOPS=1`, simulated Caddy headers) — `python prod_smoke.py`: **14/14** — restricted signed-out shell; HSTS; anonymous legacy API 401; loopback not trusted; unknown host 403; web bootstrap 403; rate limit keyed on forwarded client IP while other clients still log in; cookie `Secure; HttpOnly; SameSite=Strict`; signed-in read 200; write without CSRF 403; write with CSRF passes the gate; signed-in page renders private content; `no-store` on API.
  - First run 10/14: the four signed-in checks failed only because the test HTTP client correctly withheld the `Secure` cookie on the plain-HTTP hop; forwarding the cookie as the proxy does gave 14/14.
- **Dev server bind guard:** `BIND_HOST=0.0.0.0 python dashboard/app.py` → refused with guidance.
- **Supervisor:** real start → lease acquired → restart (graceful) → stop (graceful, lease released).

## Not run

Playwright browser suite, real phone install, Docker/Caddy/TLS, real ntfy or network-share destinations, Web Push (not implemented).

## Live checks on the Windows host (2026-12-02 evening)

Real Chromium (Claude desktop app browser pane, Chrome 156) against the dashboard started with
`.venv\Scripts\python.exe dashboard\app.py` on this PC. Not signed in (no credentials were used).

- Server on current code: `/ready` new format, state dir `C:\code\RepoPilot\.codeimpact`, all startup checks ok, service-worker release hash `3b1d794da0e10cc8`, `X-Frame-Options: DENY`.
- **No horizontal overflow** (document width = viewport, zero overflowing elements) at **390, 430, 768, 1280 px**, measured after scrolling to every section (`#qa`, `#impact`, `#eval`, `#guardrails`, `#commandCentre`). Original defect was 622 px at 390 px. At 430 px the benchmark table fits its 346 px frame and the chart is 302 px wide.
- All page, static and API requests returned 200; saved reports loaded.
- Service worker: script parses, correct MIME/scope, all pre-cached assets 200, but registration fails **in the embedded pane** ("unknown error when fetching the script", alongside `ERR_CERT_AUTHORITY_INVALID`; Google Fonts also fails there). Attributed to the pane's network environment; must be confirmed in regular Chrome/Edge.
- Not covered: command-centre tabs while signed in, offline mode, installation, real phone.

Incident: sign-in failed because a dashboard process started earlier in the day was still answering on port 5050 with old code and a different account store. Fixed by stopping it; `dashboard/app.py` now refuses to start when the port is already in use (test: `test_dashboard_refuses_to_start_beside_another_server_on_its_port`).

`setup.bat` / `start.bat`: reviewed, **not executed** (no Windows shell available to the assistant).
