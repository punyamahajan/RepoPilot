#!/usr/bin/env bash
# One-time setup of a Debian 12 Compute Engine VM for CodeImpact.
# Run on the VM:  bash setup-vm.sh
# Installs Docker Engine + Compose from Docker's official apt repository, adds swap,
# and clones the deployment branch into ~/RepoPilot. Safe to re-run.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/punyamahajan/RepoPilot.git}"
BRANCH="${BRANCH:-feature/unified-mobile-integration}"
TARGET="${TARGET:-$HOME/RepoPilot}"

echo "== Installing Docker Engine and Compose plugin"
if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl git
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
sudo usermod -aG docker "$USER"

echo "== Adding 2 GB swap (helps small VMs during image builds)"
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "== Getting the code ($BRANCH)"
if [ -d "$TARGET/.git" ]; then
  git -C "$TARGET" fetch origin "$BRANCH"
  git -C "$TARGET" checkout "$BRANCH"
  git -C "$TARGET" pull --ff-only origin "$BRANCH"
else
  git clone --branch "$BRANCH" --single-branch "$REPO_URL" "$TARGET"
fi

if [ ! -f "$TARGET/deploy/.env" ]; then
  cp "$TARGET/deploy/cloud.env.example" "$TARGET/deploy/.env"
  echo "== Created $TARGET/deploy/.env - edit CODEIMPACT_PUBLIC_HOST before starting."
fi

echo
echo "Done. Log out and back in (so the docker group applies), then:"
echo "  cd $TARGET && nano deploy/.env"
echo "  docker compose -f deploy/docker-compose.cloud.yml --env-file deploy/.env up -d --build"
