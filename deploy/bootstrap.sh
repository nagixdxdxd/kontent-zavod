#!/usr/bin/env bash
# Fresh-server bootstrap for the kontent-zavod stack on a public VPS (Ubuntu 24.04).
# Run as root on a brand-new server:  ssh root@<IP> 'bash -s' < deploy/bootstrap.sh
#
# Hardens the box, installs Docker, adds swap. After this, deploy with:
#   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
#
# The bot runs long-polling and no domain is used, so NO inbound port is opened
# except SSH. Postgres/Redis/MinIO stay on the internal docker network (see
# docker-compose.prod.yml) and are never reachable from the internet.
set -euo pipefail

DEPLOY_USER="deploy"
SSH_PUBKEY="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOnWBc7OXoU6VFsbfKVvkKO3E6bgbdtALmugVkZ+wy6Q radomir@vpn2o"
SWAP_GB=8

echo ">>> [1/7] apt update & base packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl gnupg ufw fail2ban unattended-upgrades

echo ">>> [2/7] non-root sudo user '$DEPLOY_USER'"
if ! id "$DEPLOY_USER" &>/dev/null; then
  adduser --disabled-password --gecos "" "$DEPLOY_USER"
fi
usermod -aG sudo "$DEPLOY_USER"
install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh"
echo "$SSH_PUBKEY" > "/home/$DEPLOY_USER/.ssh/authorized_keys"
chmod 600 "/home/$DEPLOY_USER/.ssh/authorized_keys"
chown "$DEPLOY_USER:$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh/authorized_keys"
echo "$DEPLOY_USER ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-$DEPLOY_USER

echo ">>> [3/7] SSH hardening (no root login, no passwords)"
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
systemctl restart ssh || systemctl restart sshd

echo ">>> [4/7] firewall — SSH only (bot is long-polling, no inbound web)"
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw --force enable

echo ">>> [5/7] fail2ban + unattended security upgrades"
systemctl enable --now fail2ban
dpkg-reconfigure -f noninteractive unattended-upgrades

echo ">>> [6/7] ${SWAP_GB}G swap (headroom for ffmpeg minterpolate + Remotion peaks)"
if [ ! -f /swapfile ]; then
  fallocate -l "${SWAP_GB}G" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo ">>> [7/7] Docker Engine + compose plugin"
if ! command -v docker &>/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
usermod -aG docker "$DEPLOY_USER"

echo
echo "=== DONE ==="
echo "Reconnect as the deploy user:  ssh ${DEPLOY_USER}@<IP>"
echo "Then clone the repo, create .env (use the WORKING Higgsfield key, not the dead .env one), and:"
echo "  docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build"
