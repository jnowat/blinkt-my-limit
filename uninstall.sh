#!/usr/bin/env bash
# Remove the blinkt-my-limit service. Run with:  ./uninstall.sh
set -euo pipefail

echo "Stopping and removing the blinkt-my-limit service..."
sudo systemctl disable --now blinkt-my-limit 2>/dev/null || true
sudo rm -f /etc/systemd/system/blinkt-my-limit.service
sudo systemctl daemon-reload
sudo rm -f /usr/local/bin/blinkt-my-limit

echo
echo "Done. The service is gone and the LEDs are off."
echo "This folder (and the .venv inside it) was left in place;"
echo "delete the whole folder if you want to remove everything."
