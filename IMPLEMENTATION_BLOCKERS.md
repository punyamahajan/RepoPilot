# CodeImpact AI Implementation Blockers

Last updated: 2026-12-02 (Asia/Calcutta), final acceptance pass.

## Blocked: browser execution (no results fabricated)

- The work ran in a Linux sandbox linked to this PC. Playwright installs, but Chromium downloads from `cdn.playwright.dev` / `playwright.download.prss.microsoft.com` are refused by the network allowlist (`HTTP 403 from proxy after CONNECT`); sourcing Chromium another way was refused as a bypass of that policy.
- The desktop app's built-in browser cannot reach servers started in the sandbox.
- Running the suite on Windows via computer use was not possible: terminals are granted at a click-only tier (typing blocked), and launching commands through another app would circumvent that safeguard.
- **To clear (one command on this PC):** `powershell -ExecutionPolicy Bypass -File deploy\verify_browser.ps1` → results in `output\browser-verification.txt`. Uses an isolated temporary state directory.

## Externally dependent

- **Real Android/iOS installation and touch use** — no physical device. The automated CDP installability check is not a real install.
- **DNS, TLS certificate, reverse proxy** — `deploy/Caddyfile` and the production Compose overlay are provided; not run (no Docker, no domain). gunicorn production mode verified live with simulated proxy headers.
- **Off-machine backups** — set `CODEIMPACT_BACKUP_MIRROR_DIR` to a network share/external disk, then run Verify and Test recovery from the Backup tab. Until then backups are on-host only.
- **ntfy / webhook endpoint** — implemented and tested against a local receiver; set `CODEIMPACT_ALERT_WEBHOOK_URL` to a real topic to receive phone push.
- **Docker** — Compose changes (watchdog service, production overlay) not executed. Behaviour change: under Docker the host browser is not "local" (bridge network), so sign-in is required; create the first account with `docker compose exec dashboard python -m codeimpact.admin create-user admin`.

## Not implemented

- **Browser Web Push (VAPID).** Requirements listed in `DEPLOYMENT.md` §10. Never reported as available.
- **Control of Flask/gunicorn or Docker containers from the UI** — intentionally unsupported (self-restart is unsafe; the Docker socket is root-equivalent). Use the service manager's restart policy.

## Environment notes

- Linux venv outside the repository; tests run with `PYTHONDONTWRITEBYTECODE=1`.
- `evaluation/__pycache__/metrics.cpython-312.pyc` was modified before these sessions (tracked bytecode); left as found.
- `.codeimpact/.write-probe-*` (3 empty files, from an earlier probe version) are git-ignored and safe to delete; the sandbox cannot delete in this folder.
- `output/playwright/mobile-command-centre.png`, `.playwright-cli/` come from the earlier agent's browser session; preserved.
