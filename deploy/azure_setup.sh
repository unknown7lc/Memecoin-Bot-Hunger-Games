#!/usr/bin/env bash
# 24/7 Azure for Students (B1s/B1ms Ubuntu) + Free Cloudflare Tunnel Setup Script
set -euo pipefail

sudo apt-get update && sudo apt-get install -y python3.11 python3.11-venv git curl

REPO_DIR="${HOME}/hyperliquid-hunger-games"
if [ ! -d "$REPO_DIR" ]; then
  echo "Clone your private repo into $REPO_DIR first, then re-run."
  exit 1
fi

cd "$REPO_DIR"
python3.11 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

# Install cloudflared (free HTTPS/WSS tunnel, no credit card, no open ports)
if ! command -v cloudflared >/dev/null 2>&1; then
  curl -L --output cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
  sudo dpkg -i cloudflared.deb
  rm -f cloudflared.deb
fi

sudo tee /etc/systemd/system/hunger-arena.service >/dev/null <<EOF
[Unit]
Description=Hyperliquid 100-Bot Hunger Games Arena Engine
After=network-online.target

[Service]
User=${USER}
WorkingDirectory=${REPO_DIR}
ExecStart=${REPO_DIR}/.venv/bin/python -m engine.arena_engine
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo tee /etc/systemd/system/hunger-tunnel.service >/dev/null <<EOF
[Unit]
Description=Cloudflare Quick Tunnel for Hunger Games Web GUI
After=hunger-arena.service

[Service]
User=${USER}
ExecStart=/usr/bin/cloudflared tunnel --url http://localhost:8080
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now hunger-arena.service
sudo systemctl enable --now hunger-tunnel.service

echo "Arena & Cloudflare Tunnel running! Get your HTTPS API URL via:"
echo "  journalctl -u hunger-tunnel.service | grep trycloudflare.com"
