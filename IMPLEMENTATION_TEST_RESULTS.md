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
