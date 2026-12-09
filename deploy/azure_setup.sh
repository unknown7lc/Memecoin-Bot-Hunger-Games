#!/usr/bin/env bash
# 24/7 Microsoft Azure VM (Ubuntu 22.04/24.04 B1s/B1ms/B2s) + Persistent Data + Cloudflare Tunnel Setup
set -euo pipefail

sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip git curl

PYTHON_BIN="python3"
if command -v python3.11 >/dev/null 2>&1; then
  PYTHON_BIN="python3.11"
fi

REPO_DIR="${REPO_DIR:-${HOME}/Memecoin-Bot-Hunger-Games}"
if [ ! -d "$REPO_DIR" ]; then
  if [ -d "${HOME}/hyperliquid-hunger-games" ]; then
    REPO_DIR="${HOME}/hyperliquid-hunger-games"
  else
    echo "Clone your repository into ${REPO_DIR} first, then re-run."
    exit 1
  fi
fi

DATA_DIR="${DATA_DIR:-${REPO_DIR}/data}"
mkdir -p "$DATA_DIR"

cd "$REPO_DIR"
"$PYTHON_BIN" -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements-live.txt

if [ ! -f "${REPO_DIR}/.env" ] && [ -f "${REPO_DIR}/.env.example" ]; then
  cp "${REPO_DIR}/.env.example" "${REPO_DIR}/.env"
  echo "Created .env from .env.example — fill in your secrets before enabling live trading."
fi

if ! grep -q "^DATA_DIR=" "${REPO_DIR}/.env" 2>/dev/null; then
  echo "DATA_DIR=${DATA_DIR}" >> "${REPO_DIR}/.env"
fi

# Install cloudflared (free HTTPS/WSS tunnel, no open inbound ports required on Azure NSG)
if ! command -v cloudflared >/dev/null 2>&1; then
  ARCH="$(dpkg --print-architecture)"
  curl -fsSL --output cloudflared.deb "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}.deb"
  sudo dpkg -i cloudflared.deb
  rm -f cloudflared.deb
fi

sudo tee /etc/systemd/system/hunger-arena.service >/dev/null <<EOF
[Unit]
Description=SavageBlade Quant Lab & Tournament Archive Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${USER}
WorkingDirectory=${REPO_DIR}
EnvironmentFile=${REPO_DIR}/.env
Environment=PYTHONUNBUFFERED=1
ExecStart=${REPO_DIR}/.venv/bin/python -m engine.arena_engine
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo tee /etc/systemd/system/hunger-champion-live.service >/dev/null <<EOF
[Unit]
Description=SavageBlade Autonomous Live Hyperliquid Runner
After=network-online.target hunger-arena.service
Wants=network-online.target

[Service]
Type=simple
User=${USER}
WorkingDirectory=${REPO_DIR}
EnvironmentFile=${REPO_DIR}/.env
Environment=PYTHONUNBUFFERED=1
ExecStart=${REPO_DIR}/.venv/bin/python -m engine.champion_live
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

CLOUDFLARED_BIN="$(command -v cloudflared || echo /usr/bin/cloudflared)"
TUNNEL_CMD="${CLOUDFLARED_BIN} tunnel --url http://localhost:${API_PORT:-8080}"
if [ -n "${CF_TUNNEL_TOKEN:-}" ]; then
  TUNNEL_CMD="${CLOUDFLARED_BIN} tunnel --no-autoupdate run --token \${CF_TUNNEL_TOKEN}"
fi

sudo tee /etc/systemd/system/hunger-tunnel.service >/dev/null <<EOF
[Unit]
Description=Cloudflare HTTPS/WSS Tunnel for SavageBlade Web GUI
After=hunger-arena.service

[Service]
Type=simple
User=${USER}
WorkingDirectory=${REPO_DIR}
EnvironmentFile=-${REPO_DIR}/.env
ExecStart=${TUNNEL_CMD}
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now hunger-arena.service
sudo systemctl enable --now hunger-tunnel.service

if [ "${ENABLE_LIVE_SERVICE:-false}" = "true" ]; then
  sudo systemctl enable --now hunger-champion-live.service
  echo "Live champion runner started (hunger-champion-live.service)."
else
  echo "Live champion runner installed but disabled by default."
  echo "After configuring HL_ACCOUNT_ADDRESS & HL_AGENT_PRIVATE_KEY in .env, start it with:"
  echo "  sudo systemctl enable --now hunger-champion-live.service"
fi

echo "Azure deployment complete!"
echo "  Check arena logs:  journalctl -u hunger-arena.service -f"
echo "  Check tunnel URL:  journalctl -u hunger-tunnel.service | grep trycloudflare.com"
