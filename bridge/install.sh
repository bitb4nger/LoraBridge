#!/usr/bin/env bash
# Installs the bridge as a systemd service. Run from the bridge folder:
#   ./install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"

sudo apt update
sudo apt install -y python3-serial python3-paho-mqtt
sudo usermod -aG dialout "$USER"   # permission to open the Pico's serial port

if [ ! -f "$DIR/config.toml" ]; then
  cp "$DIR/config.example.toml" "$DIR/config.toml"
  echo "Created config.toml - edit it to add your MQTT username and password."
fi

sed -e "s|__USER__|$USER|" -e "s|__DIR__|$DIR|g" "$DIR/lora-bridge.service" \
  | sudo tee /etc/systemd/system/lora-bridge.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable lora-bridge
echo
echo "Installed. Edit config.toml, then: sudo systemctl start lora-bridge"
echo "Logs: journalctl -u lora-bridge -f"
