# CodeImpact AI: Production Deployment and Security

This covers running the primary Flask application for people other than the person
sitting at the machine. For local single-user use, `HOW_TO_START.md` still applies.

> **Google Cloud:** follow `deploy/GOOGLE_CLOUD.md` (one Compute Engine VM running
> `deploy/docker-compose.cloud.yml`: Caddy HTTPS + dashboard + Watchdog, no Ollama needed).
> **Phones:** the dedicated mobile app is at `/m`; narrow screens and the installed app open it
> automatically, and "Open the full website" switches back.

## 1. Security model

| Request type | What it gets |
|---|---|
| Trusted local: loopback client **and** loopback `Host` **and** no `Forwarded`/`X-Forwarded-*`/`X-Real-IP` header | The original single-user dashboard without a login. Cross-site writes are refused. |
| Anything else (proxy, VPN, LAN, Docker port mapping) | Must sign in. Every legacy and command-centre route checks the role's permission; every state-changing request needs the session's CSRF token. |
| `CODEIMPACT_AUTH_MODE=required` | Nobody is trusted as local; login is always required. **Use this in production.** |

Every route is classified in `dashboard/security.py` (`ROUTE_POLICY`). An unclassified
route is refused (fail closed), and `tests/test_route_security.py` fails if a new route
is added without a classification.

Roles: `read_only` (view reports, repository structure, status), `operational` (+ run
analyses and Q&A, manage monitoring targets and cloned repositories, alerts, backups),
`administrator` (+ model/API-key settings, users, audit history, service controls).

## 2. Never expose the development server

`python dashboard\app.py` uses Werkzeug's development server and refuses to bind to
anything but loopback. Remote users must go through a WSGI server behind HTTPS.

## 3. Option A: Docker with Caddy (HTTPS, automatic certificates)

Requirements: a DNS name pointing at the host, ports 80/443 reachable for certificate
issuance, Docker Compose v2.24+.

```powershell
$env:CODEIMPACT_PUBLIC_HOST = "codeimpact.example.com"
docker compose -f docker-compose.yml -f deploy/docker-compose.production.yml up -d dashboard watchdog proxy
docker compose exec dashboard python -m codeimpact.admin create-user admin
```

The overlay sets `CODEIMPACT_AUTH_MODE=required`, `CODEIMPACT_PROXY_HOPS=1`,
`CODEIMPACT_COOKIE_SECURE=1`, restricts `CODEIMPACT_ALLOWED_HOSTS` to the public name,
and removes the dashboard's host port so only Caddy can reach gunicorn.

> Note: even the base `docker-compose.yml` now requires login from the host browser,
> because Docker's port mapping makes requests arrive from the bridge network (not
> loopback). Create the first account with
> `docker compose exec dashboard python -m codeimpact.admin create-user admin`.

## 4. Option B: Windows host without Docker

gunicorn does not run on Windows; use **waitress** (`pip install waitress`, a deployment-time
dependency) and any HTTPS reverse proxy (Caddy for Windows, IIS ARR, nginx).

```powershell
$env:CODEIMPACT_AUTH_MODE = "required"
$env:CODEIMPACT_PROXY_HOPS = "1"
$env:CODEIMPACT_COOKIE_SECURE = "1"
$env:CODEIMPACT_ALLOWED_HOSTS = "codeimpact.example.com"
.venv\Scripts\waitress-serve.exe --listen=127.0.0.1:5050 --threads=8 dashboard.app:app
# second terminal or a Windows service:
.venv\Scripts\python.exe -m codeimpact.worker
```

Keep `--listen` on `127.0.0.1` so only the local proxy can reach the app.

## 5. Trusted hosts, proxies and cookies

- `CODEIMPACT_ALLOWED_HOSTS`: comma-separated public host names. Anything else gets 403
  (DNS-rebinding protection). Do not add wildcard or IP-literal public names.
- `CODEIMPACT_PROXY_HOPS`: number of proxies in front (normally `1`). Only then are
  `X-Forwarded-For/Proto` honoured, so the real client IP is rate-limited and cookies
  get `Secure`. Leave at `0` when no proxy is present: the headers would be forgeable.
- Session cookie `codeimpact_ops_session`: random 256-bit token, stored hashed,
  `HttpOnly`, `SameSite=Strict`, `Secure` over HTTPS (or `CODEIMPACT_COOKIE_SECURE=1`),
  8-hour lifetime, revocable (logout, deactivation, admin "sign out sessions", password reset).
- Login is rate-limited per client address (5 attempts/minute). First-administrator
  setup over HTTP is only possible as a trusted-local request; otherwise use the CLI.

## 6. Secrets

- Never put secrets in the repository or in `docker-compose.yml`; use environment
  variables or an `.env` file that is not committed.
- Remembered model API keys are encrypted at rest; the key-encryption key lives in
  `CODEIMPACT_KEY_DIR` (a separate Docker volume). Backups deliberately exclude both.
- `CODEIMPACT_ADMIN_PASSWORD` (one-time bootstrap) should be unset after first start.
- Password recovery: `python -m codeimpact.admin set-password <user>` on the host
  (prompts; never pass passwords as arguments).

## 7. Firewall and remote access

- Windows Firewall: allow inbound 443 (and 80 only for certificate issuance) to the
  proxy; **block inbound 5050** (`New-NetFirewallRule -DisplayName "Block CodeImpact dev port" -Direction Inbound -LocalPort 5050 -Protocol TCP -Action Block`).
- Preferred for personal/phone access: a private overlay network (Tailscale or
  WireGuard). Put the overlay host name in `CODEIMPACT_ALLOWED_HOSTS`, still use HTTPS
  (e.g. `tailscale serve`/`tailscale cert`), and keep `CODEIMPACT_AUTH_MODE=required`.
- Public internet exposure additionally benefits from an identity-aware proxy
  (Cloudflare Access, oauth2-proxy) in front of Caddy.

## 8. Service controls

The only controllable component is the Watchdog worker, and only when the dashboard
supervises it: set `CODEIMPACT_MANAGE_WORKER=1` (non-Docker deployments). The dashboard
then starts `python -m codeimpact.worker` with fixed arguments and stops/restarts only
the process it launched (PID and command line verified). Requires administrator role,
explicit confirmation, and is audited. Do not combine with the Compose `watchdog`
service (the supervisor will refuse to start a second owner anyway).

Not controllable, by design: the Flask/gunicorn process itself and Docker containers
(that would need the Docker socket, which is root-equivalent). Use the service
manager's restart policy (`restart: unless-stopped`, NSSM/Windows service recovery).

## 9. Backups off the machine

`CODEIMPACT_BACKUP_MIRROR_DIR` copies each verified backup to a second location and
checks the copy's SHA-256. For off-machine protection point it at a network share
(`\\nas\codeimpact-backups`) or a synced/external drive, then from the Backup tab run
**Verify** (checks primary and mirror copy) and **Test recovery**. Until that has been
done against a real destination, treat backups as on-host only.

## 10. Notifications

- In-app notifications: always on.
- Phone push via ntfy (implemented, tested against a local receiver):
  `CODEIMPACT_ALERT_WEBHOOK_URL=https://ntfy.sh/<long-random-topic>` (or your own ntfy
  server), `CODEIMPACT_ALERT_WEBHOOK_STYLE=ntfy`, optional `CODEIMPACT_ALERT_WEBHOOK_TOKEN`,
  `CODEIMPACT_ALERT_MIN_SEVERITY=medium`. Install the ntfy app and subscribe to the topic.
  The Watchdog worker delivers alerts each iteration with up to 5 attempts; outcomes are
  recorded and shown in the Alerts tab.
- Generic JSON webhook: same variables with `STYLE=json` (Slack/Teams via a relay, automation).
- **Browser Web Push is not implemented.** It would need: VAPID key pair (store the
  private key like other secrets), a `push_subscriptions` table and subscribe/unsubscribe
  API, a `push` handler in the service worker, HTTPS on a real domain, and an
  RFC 8291/8292 sender (e.g. `pywebpush`) implementing `NotificationChannel` in
  `codeimpact/notify.py`. iOS supports it only for installed PWAs (16.4+).

## 11. Release updates

Set `CODEIMPACT_RELEASE` to the release identifier. The service-worker cache version
is derived from it plus the content of the offline shell, so each release triggers the
in-app "new version ready" banner; users choose when to reload.
