# CodeImpact AI Implementation Progress — Final Acceptance

Last updated: 2026-12-02 (Asia/Calcutta). Branch `feature/unified-mobile-integration`, HEAD `750113a554a1b12ed3391533e565a59156372b35` (unchanged; nothing committed or pushed).

Status key: **IT** = implemented and tested (automated, and where noted run live) · **NMV** = implemented but not manually verified · **EXT** = externally dependent · **NI** = not implemented.

## 1. Application-wide security — IT

Route audit (57 routes): every endpoint is classified in `dashboard/security.py`; unclassified routes are refused (fail closed) and a test fails if a new route lacks a classification.

| Sensitivity | Routes | Requirement (remote) |
|---|---|---|
| Public | `/health`, `/ready`, `/manifest.webmanifest`, `/service-worker.js`, `/offline`, `/static/*`, `/assets/*`, `/codeimpact` (static bundle) | none |
| Shell | `/` | none, but evaluation evidence is only rendered for local or signed-in viewers |
| Evaluation | `GET /api/benchmark/series` | `insights.read` |
| Repository content | `GET /api/repository`, `GET /api/repositories/remote` | `repository.read` |
| Analysis / RAG Q&A | `POST /api/analyses`, `POST /api/ask` | `analysis.run` (operational+) |
| Reports, jobs, explanations | `/api/jobs*`, `/api/reports*` | `reports.read` |
| Legacy watch mode | `GET/POST /api/watch` | `monitoring.read` / `monitoring.write` |
| Model settings / credential vault | `GET /api/llm/providers`, `GET /api/llm/config` · `POST/DELETE /api/llm/config`, `POST /api/llm/models` | `dashboard.read` · **`llm.configure` (administrators only)** |
| Remote repository operations | `POST /api/repositories/branches`, `POST/DELETE /api/repositories/remote` | `repository.manage` (operational+) |
| Command centre | `/api/mobile/v1/*` (35 routes) | own login + RBAC + CSRF, always (even locally) |

Security defects found and fixed in this pass (each has regression tests):
1. All 17 legacy `/api/*` routes were anonymous for any allowed host, including LAN/proxy names (could run analyses, read code/reports, clone repositories, change API keys).
2. First-administrator bootstrap was reachable through a same-host reverse proxy (`remote_addr` was loopback for every visitor).
3. No default-deny for new routes.
4. Remote visitors received saved evaluation evidence in the page HTML without signing in.
5. The development server could be bound to `0.0.0.0`; it now refuses non-loopback binds.
6. The standalone FastAPI dev app accepted non-loopback clients; it now refuses them.
7. No `X-Frame-Options`/`nosniff`/`Referrer-Policy`/HSTS on the main app; private pages and legacy API responses were cacheable.

Preserved workflow: a **trusted local request** (loopback client + loopback Host + no forwarding headers) keeps the original no-login single-user dashboard; cross-site writes are still refused. `CODEIMPACT_AUTH_MODE=required` disables local trust (used in production). Browser side: one same-origin `fetch` wrapper attaches the CSRF token to the original dashboard's own calls, opens sign-in on 401, and recovers once from a token rotated by another tab.

Existing test changed (strengthened, not weakened): `tests/test_llm_providers.py::test_unknown_host_is_refused_to_stop_dns_rebinding` asserted *anonymous* 200 for a configured LAN host. It now asserts the host still passes the rebinding guard but gets 401 anonymously and 200 when signed in.

## 2. Browser-level mobile verification — partly verified (layout); suite NMV

`tests/test_browser_responsive.py` now has 12 tests (strictest `required` mode): no horizontal overflow at 390/430/768/1280 on all 8 tabs **and** every dashboard section; navigation links; login; CSRF actions across two tabs plus the legacy dashboard's own fetch; reports load and open; Watchdog add/pause/resume/remove; alert mark-read/acknowledge/resolve; backup create/verify/test-recovery; table scrolls inside its frame and chart fits on a phone; offline fallback; no `/api/` or page HTML in Cache Storage; stale-release update via banner. **Suite not executed** — see blockers. Manually verified in a real Chromium on the Windows host: no horizontal overflow at 390/430/768/1280 px across every dashboard section (signed-out view); see `IMPLEMENTATION_TEST_RESULTS.md`. Run: `powershell -ExecutionPolicy Bypass -File deploy\verify_browser.ps1`.

## 3. PWA — IT (contracts) / NMV (browser) / EXT (real device)

IT: manifest, PNG 192/512 + separate maskable + apple-touch-icon (dimensions verified), service worker never caches `/api/` or navigations, `no-store` on private responses, user-confirmed update flow. **New:** worker cache version is a content hash of the offline shell + `CODEIMPACT_RELEASE`, so any deploy triggers the update banner automatically (tested). NMV: Chromium installability via CDP `Page.getInstallabilityErrors` (automated check, written, not run). EXT: real Android/iOS installation — no device; an automated installability pass is not proof of a real install.

## 4. Operational controls — IT

Investigated: the app runs either directly on Windows or under Docker Compose. Safe to control: the Watchdog worker when the dashboard supervises it. **New** `codeimpact/supervisor.py`, opt-in `CODEIMPACT_MANAGE_WORKER=1`: fixed command `python -m codeimpact.worker`, no shell, stop/restart only the PID it launched (command line and creation time verified), graceful SIGTERM / CTRL_BREAK then forced, refuses a second owner, administrator-only, explicit confirmation, audited. Tested with real processes (graceful stop releases the lease; a worker started elsewhere is never signalled; reused PID refused). Not controllable by design: Flask/gunicorn itself and Docker containers (would need the root-equivalent Docker socket) — reported as unavailable (409). UI shows Start/Stop/Restart only when supported and permitted.

## 5. Backup and disaster recovery — IT; off-machine EXT

**Fixed:** an interrupted backup left a `running` record forever plus partial `.tmp`/work files → recovered and cleaned on the next backup. **Fixed:** an archive that failed post-write verification was kept on disk. Tested: interrupted, truncated/corrupt, tampered, incompatible format version, missing archive, missing member, insufficient storage (no partial files, lease released), failed verification, corrupt database in a checksum-valid archive (restore fails, production untouched), successful restore runs in a temp directory outside the state directory that is removed afterwards, mirror copy verification and retention. Off-machine: `CODEIMPACT_BACKUP_MIRROR_DIR` (checksum-verified copy; Verify also checks the mirror) — EXT until pointed at a real network share or external disk and verified there.

## 6. Notifications — IT (in-app, webhook/ntfy) · EXT (real ntfy endpoint) · NI (Web Push)

In-app notifications unchanged and tested (per-user read state). **New** `codeimpact/notify.py`: `NotificationChannel` interface, durable per-channel delivery records with 5 bounded retries, `WebhookChannel` (JSON or ntfy phone push), HTTPS-only (http only for localhost), no credentials in URLs, severity filter; dispatched by the single Watchdog worker. Tested against a real local HTTP receiver. Not tested against ntfy.sh (no outbound access/topic). **Web Push (VAPID) is not implemented**; requirements documented in `DEPLOYMENT.md` §10. The API and UI state this explicitly.

## 7. Remote deployment security — IT (gunicorn, live) · EXT (DNS/TLS/proxy)

**New:** `DEPLOYMENT.md` (security model, WSGI, HTTPS proxy, trusted hosts, proxy hops, cookies, secrets, firewall, Tailscale/WireGuard, controls, backups, notifications, releases), `deploy/Caddyfile`, `deploy/docker-compose.production.yml` (Caddy on 443, `AUTH_MODE=required`, `PROXY_HOPS=1`, Secure cookies, dashboard port not published). **New** opt-in `ProxyFix` (`CODEIMPACT_PROXY_HOPS`) and `CODEIMPACT_COOKIE_SECURE`. Live gunicorn check with simulated proxy headers: 14/14. Not run: Caddy/certificates/Docker (unavailable here).

## Earlier work (previous sessions) — IT unless noted

Phase 1 repairs; durable SQLite store; scrypt auth, sessions, CSRF, rate limit; RBAC; user/session management API and admin CLI; audit; persistent Watchdog with idempotency, retry, recovery, lease heartbeat, real-engine end-to-end; backups/retention/isolated restore; service inventory; `/ready`; JSON logs; resource alerts; report history; target pause/resume/remove; PWA shell; Watchdog Compose service; `psutil` in the dashboard image.

## Startup (Windows PowerShell, `C:\code\RepoPilot`)

```powershell
.venv\Scripts\python.exe dashboard\app.py                 # local single-user, http://127.0.0.1:5050
.venv\Scripts\python.exe -m codeimpact.worker             # Watchdog (or CODEIMPACT_MANAGE_WORKER=1 and start it from Services)
.venv\Scripts\python.exe -m codeimpact.admin create-user admin
# Production: see DEPLOYMENT.md (waitress on Windows, or Docker + deploy/docker-compose.production.yml)
```

## Portable setup (added after publishing 285d27b)

- `setup.bat` (creates `.venv` with Python 3.10–3.12, installs `requirements.txt` + `codeimpact/requirements.txt`, creates the first admin) and `start.bat` (Watchdog window + dashboard). Reviewed, not executed by the assistant.
- `HOW_TO_START.md`: new quick start for existing clones and new computers, machine-specific path removed, sign-in troubleshooting.
- Known, deliberately unchanged: the repository still tracks a `.venv/` (3,575 files built on another machine) and 10 `.pyc` files. Untracking them would delete the working `.venv` on computers that already have a clone, so it needs a coordinated clean-up with the repository owner.
- Dashboard refuses to start when port 5050 is already in use.

## Mobile app page and Google Cloud deployment (2026-12-03)

| Item | Status |
|---|---|
| Mobile companion app `/m`: Home (week summary, Watchdog, repositories, recent activity), Analyses (filters, readable detail: what could break, tests to run, fix steps, AI review), Questions (website Q&A history), Alerts, More (Watchdog, health, account). Standalone page and script; server data rendered with textContent only | Implemented, automatically tested (`tests/test_mobile_page.py`, `codeimpact/tests/test_mobile_companion_api.py`) and **checked signed-in in a real browser at 390 px** on the Windows host: all five tabs, analysis detail, Back button, no horizontal overflow, no errors |
| Automatic switch to `/m` on screens <= 768 px and in the installed app, "full website" override remembered; manifest `start_url` = `/m` | Implemented and tested (contract tests) |
| Production image `deploy/Dockerfile`: multi-stage, non-root, tini, `/ready` health check, slim cloud requirements (no chromadb/numpy/test tools) | Implemented; slim dependency set verified by running the app and an analysis with those packages blocked; **image not built here (no Docker)** |
| `deploy/docker-compose.cloud.yml`: Caddy HTTPS + dashboard + Watchdog, login required, read-only containers, dropped capabilities, resource limits, named volumes | Implemented and statically tested (`tests/test_deployment_config.py`); **not run** |
| `deploy/GOOGLE_CLOUD.md` + `deploy/gcp/setup-vm.sh`: project, static IP, firewall, VM, Docker, start, admin, daily disk snapshots, updates | Written; script syntax-checked; **not executed - needs the owner's Google Cloud account** |
| Website Q&A history saved for the mobile app (question, repository, per-model answer up to 8,000 chars, source file names; no prompts, excerpts or keys) | Implemented and tested |
| Existing test changed | `tests/test_pwa.py`: expected `start_url` updated from `/#commandCentre` to `/m` (intended behaviour change) |
