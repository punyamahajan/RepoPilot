# Deploying CodeImpact on Google Cloud (Compute Engine)

One small VM runs three containers: **Caddy** (HTTPS), the **dashboard** (gunicorn) and the
**Watchdog worker**. Data lives on Docker volumes on the VM's persistent disk, protected by
daily disk snapshots. Login is always required. Users add their own AI API key in
*Model settings* when they need AI answers; no model runs on the server.

Phone app: open `https://<your-host>/m` and install it ("Add to Home screen").

> Everything below can be done from **Cloud Shell** (the `>_` icon at the top right of
> https://console.cloud.google.com) - it already has `gcloud`. Replace values in `<...>`.

## 1. Create the project

1. In the Cloud Console, click the project picker (top bar) -> **New project**.
   Name it e.g. `codeimpact`; note the generated **Project ID** (e.g. `codeimpact-472301`).
2. **Billing**: Console -> *Billing* -> link a billing account to the new project
   (Compute Engine needs billing even when usage is small).
3. In Cloud Shell:

```bash
gcloud config set project <PROJECT_ID>
gcloud config set compute/region asia-south1      # Mumbai
gcloud config set compute/zone asia-south1-a
gcloud services enable compute.googleapis.com
```

## 2. Network: static IP and firewall

```bash
gcloud compute addresses create codeimpact-ip --region=asia-south1
gcloud compute addresses describe codeimpact-ip --region=asia-south1 --format='value(address)'
# -> note this IP

gcloud compute firewall-rules create codeimpact-web \
  --network=default --direction=INGRESS --action=ALLOW \
  --rules=tcp:80,tcp:443,udp:443 --target-tags=codeimpact-web
```

Only ports 80/443 are opened for the app. The dashboard port (5050) is never exposed: only
Caddy can reach it inside Docker. SSH uses Google-managed keys via `gcloud compute ssh`.

## 3. Create the VM

```bash
gcloud compute instances create codeimpact-vm \
  --machine-type=e2-medium \
  --image-family=debian-12 --image-project=debian-cloud \
  --boot-disk-size=30GB --boot-disk-type=pd-balanced \
  --address=codeimpact-ip --tags=codeimpact-web \
  --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring
```

`e2-medium` (2 vCPU, 4 GB) is comfortable for a small team. `e2-small` (2 GB) also works
(the setup script adds swap). Check current prices in the Google Cloud pricing calculator.

## 4. Point a host name at the IP (needed for HTTPS)

HTTPS - required to install the phone app - needs a DNS name that resolves to the static IP:

- **Own domain (best):** add an `A` record, e.g. `codeimpact.example.com -> <IP>`.
- **Free:** create a subdomain at https://www.duckdns.org and set its IP to `<IP>`.
- **Quick test only:** `<ip-with-dashes>.sslip.io` (e.g. `34-12-56-78.sslip.io`) needs no setup,
  but Let's Encrypt may refuse it because of shared rate limits.

Check it resolves before continuing: `nslookup <your-host>` should print the IP.

## 5. Install Docker and the code on the VM

```bash
gcloud compute ssh codeimpact-vm
# now on the VM:
curl -fsSL https://raw.githubusercontent.com/punyamahajan/RepoPilot/feature/unified-mobile-integration/deploy/gcp/setup-vm.sh -o setup-vm.sh
less setup-vm.sh          # review it first
bash setup-vm.sh
exit                      # log out once so the docker group applies
```

## 6. Configure and start

```bash
gcloud compute ssh codeimpact-vm
cd ~/RepoPilot
nano deploy/.env          # set CODEIMPACT_PUBLIC_HOST=<your-host>; save with Ctrl+O, exit Ctrl+X
docker compose -f deploy/docker-compose.cloud.yml --env-file deploy/.env up -d --build
docker compose -f deploy/docker-compose.cloud.yml --env-file deploy/.env ps
```

All three services should show `running`, with the dashboard `healthy` (first build takes a
few minutes). Then create the first account (prompts for a 12+ character password):

```bash
docker compose -f deploy/docker-compose.cloud.yml --env-file deploy/.env exec dashboard python -m codeimpact.admin create-user admin
```

Open `https://<your-host>/m` on your phone (or `https://<your-host>/` on a computer), sign in,
and install it from the browser menu.

## 7. Daily disk snapshots (off-machine backups)

```bash
gcloud compute resource-policies create snapshot-schedule codeimpact-daily \
  --region=asia-south1 --daily-schedule --start-time=20:30 --max-retention-days=14
gcloud compute disks add-resource-policies codeimpact-vm \
  --zone=asia-south1-a --resource-policies=codeimpact-daily
```

Snapshots are stored outside the VM and can recreate the whole disk. Also use **Backup ->
Create verified backup / Test recovery** in the app for application-level backups.

## 8. Updating to a new version

```bash
gcloud compute ssh codeimpact-vm
cd ~/RepoPilot && git pull --ff-only
nano deploy/.env          # bump CODEIMPACT_RELEASE, e.g. 2026-12-10.1 (triggers the app's update banner)
docker compose -f deploy/docker-compose.cloud.yml --env-file deploy/.env up -d --build
```

## 9. Useful commands

```bash
C="docker compose -f deploy/docker-compose.cloud.yml --env-file deploy/.env"
$C logs -f dashboard            # live logs (JSON lines)
$C logs proxy | grep -i error   # HTTPS / certificate problems
$C exec dashboard python -m codeimpact.admin list-users
$C exec dashboard python -m codeimpact.admin set-password admin
$C restart watchdog
docker stats                    # CPU / memory per container
```

## 10. Troubleshooting

| Symptom | Check |
|---|---|
| Browser shows a certificate error / site unreachable | `nslookup <host>` returns the VM IP; firewall rule exists; `$C logs proxy`. |
| `502 Bad Gateway` | Dashboard not healthy yet: `$C ps`, `$C logs dashboard`. |
| `Unknown host` (403) | `CODEIMPACT_PUBLIC_HOST` in `deploy/.env` must equal the address you open. |
| Cannot sign in | Create/reset the account with the `admin` commands above. |

## 11. Stopping costs

- Pause: `gcloud compute instances stop codeimpact-vm` (the disk and the reserved IP still cost a little).
- Remove everything:
  `gcloud compute instances delete codeimpact-vm`, `gcloud compute addresses delete codeimpact-ip --region=asia-south1`,
  `gcloud compute firewall-rules delete codeimpact-web`, and delete the snapshot schedule and snapshots.
