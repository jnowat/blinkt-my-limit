#!/usr/bin/env bash
# blinkt-my-limit installer for Raspberry Pi OS (Bookworm or newer).
#
# Run it from the cloned repo folder as your normal user:
#     ./install.sh
# It will ask for your password when it needs sudo. Safe to re-run any
# time (for example after `git pull` to update).

set -euo pipefail

# Pimoroni's Pi 5-compatible gpiod port of the blinkt library. It lives on
# the unreleased "repackage" branch; the PyPI release (0.1.2, from 2018)
# still uses RPi.GPIO and does not work on Pi 5. Pinned to the branch head
# commit of 2024-06-03 for reproducible installs.
BLINKT_URL="https://github.com/pimoroni/blinkt/archive/a2dc72934ad81d7a1beac78fad440c7a129e9ae0.tar.gz"

SERVICE_NAME="blinkt-my-limit"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PY="$DIR/.venv/bin/python"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
step() { printf '\n\033[1;33m==>\033[0m \033[1m%s\033[0m\n' "$*"; }

bold "blinkt-my-limit installer"
echo "This sets up a service that shows your Claude 5-hour usage limit"
echo "as an orange bar on your Blinkt!."

# --- Who are we installing for? -------------------------------------------
if [ "$(id -u)" -eq 0 ]; then
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        TARGET_USER="$SUDO_USER"
    else
        echo
        echo "Please run this as your normal user, not as root:"
        echo "    ./install.sh"
        exit 1
    fi
else
    TARGET_USER="$USER"
fi
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
CREDS_FILE="$TARGET_HOME/.claude/.credentials.json"

# The paths end up inside a systemd unit rendered with sed, so keep them
# to characters that can't break either. Home-dir clones always pass.
case "$DIR$TARGET_USER" in
    (*[!A-Za-z0-9._/-]*)
        echo
        echo "Sorry: the folder path or username contains characters this"
        echo "installer can't handle safely (spaces or punctuation like & |)."
        echo "Folder: $DIR"
        echo "Please move the folder somewhere plain, e.g. /home/$TARGET_USER/blinkt-my-limit"
        exit 1
        ;;
esac

# Runs a command as the target user even if the installer itself was
# started with sudo — so .venv and pip caches never end up root-owned.
run_as_user() {
    if [ "$(id -u)" -eq 0 ]; then
        sudo -u "$TARGET_USER" -- "$@"
    else
        "$@"
    fi
}

echo
echo "  Install folder : $DIR"
echo "  Service user   : $TARGET_USER"
echo "  Credentials    : $CREDS_FILE"

if [ -r /proc/device-tree/model ]; then
    echo "  This computer  : $(tr -d '\0' < /proc/device-tree/model)"
else
    echo
    echo "  NOTE: this does not look like a Raspberry Pi. Installing anyway;"
    echo "  the LEDs will only work on a Pi with a Blinkt! attached."
fi

# --- System packages --------------------------------------------------------
step "Installing system packages (you may be asked for your password)"
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev gcc git ca-certificates

# Stop a previously installed service before touching its files: pip must
# not upgrade the library under a running process, and the LED test below
# needs the GPIO lines free (the service holds them exclusively).
sudo systemctl stop "$SERVICE_NAME" 2>/dev/null || true

# --- Python environment ------------------------------------------------------
step "Setting up the Python environment in $DIR/.venv"
if [ ! -x "$VENV_PY" ]; then
    run_as_user python3 -m venv "$DIR/.venv"
fi
run_as_user "$DIR/.venv/bin/pip" install --quiet --upgrade "blinkt @ $BLINKT_URL"
run_as_user "$VENV_PY" -c "import blinkt" \
    || { echo "The blinkt library failed to install."; exit 1; }

# --- Permissions -------------------------------------------------------------
step "Making sure $TARGET_USER can use the LEDs (gpio group)"
if getent group gpio >/dev/null; then
    sudo usermod -aG gpio "$TARGET_USER"
else
    echo "  No 'gpio' group on this system (not Raspberry Pi OS?) — skipping."
fi

# Heal any root-owned leftovers (e.g. from an earlier `sudo ./install.sh`).
sudo chown -R "$TARGET_USER:$(id -gn "$TARGET_USER")" "$DIR"

# --- A quick hardware test ---------------------------------------------------
step "Testing your Blinkt! with a quick sweep"
# sudo -u re-reads group membership, so this works even if the gpio group
# was granted a moment ago.
if sudo -u "$TARGET_USER" -- "$VENV_PY" "$DIR/blinkt_my_limit.py" demo; then
    :
else
    echo
    echo "  The LED test failed. Check that the Blinkt! is pushed onto the"
    echo "  GPIO pins the right way around (rounded corners matching the"
    echo "  Pi's corners, facing the USB ports). Continuing the install —"
    echo "  re-test any time with:  blinkt-my-limit demo"
fi

# --- systemd service ---------------------------------------------------------
step "Installing the $SERVICE_NAME service (starts at every boot)"
sed -e "s|__USER__|$TARGET_USER|g" \
    -e "s|__DIR__|$DIR|g" \
    -e "s|__CREDS__|$CREDS_FILE|g" \
    "$DIR/systemd/blinkt-my-limit.service.in" \
    | sudo tee "/etc/systemd/system/$SERVICE_NAME.service" > /dev/null
sudo systemctl daemon-reload

# --- Handy command -----------------------------------------------------------
sudo tee /usr/local/bin/blinkt-my-limit > /dev/null <<WRAPPER
#!/usr/bin/env bash
# Run blinkt-my-limit with the same settings as the service.
# Installed by $DIR/install.sh — safe to delete; re-running install.sh
# recreates it.
if [ "\$(id -u)" -eq 0 ]; then
    # Run as the user who owns the credentials, not as root.
    exec sudo -u $TARGET_USER -- "\$0" "\$@"
fi
set -a
[ -f "$DIR/blinkt-my-limit.env" ] && . "$DIR/blinkt-my-limit.env"
set +a
export BML_CREDENTIALS_FILE="\${BML_CREDENTIALS_FILE:-$CREDS_FILE}"
exec "$VENV_PY" "$DIR/blinkt_my_limit.py" "\$@"
WRAPPER
sudo chmod +x /usr/local/bin/blinkt-my-limit

# --- Are we connected to Claude yet? ----------------------------------------
# Done BEFORE starting the service: if the token needs a refresh, two
# processes must not race for it (refresh tokens are single-use).
step "Checking your Claude connection"
CONNECTED=no
if [ -f "$CREDS_FILE" ]; then
    if sudo -u "$TARGET_USER" BML_CREDENTIALS_FILE="$CREDS_FILE" \
        "$VENV_PY" "$DIR/blinkt_my_limit.py" check; then
        CONNECTED=yes
    fi
else
    echo "  No Claude credentials on this Pi yet — that's the one manual step."
fi

# --- Start it ----------------------------------------------------------------
step "Starting the service"
sudo systemctl enable "$SERVICE_NAME"
sudo systemctl restart "$SERVICE_NAME"

echo
if [ "$CONNECTED" = yes ]; then
    bold "All done! The bar on your Blinkt! is live."
else
    bold "Installed! One step left: connect your Claude account."
    echo
    echo "  See 'Connect your Claude account' in the README:"
    echo "  https://github.com/jnowat/blinkt-my-limit#connect-your-claude-account"
    echo
    echo "  The LEDs show a dim alternating pattern until then. The moment"
    echo "  the credentials appear, the service picks them up by itself."
fi

echo
echo "Useful commands:"
echo "  blinkt-my-limit check                       # test your setup"
echo "  blinkt-my-limit demo                        # sweep the LEDs (stop the service first)"
echo "  systemctl status blinkt-my-limit            # is the service running?"
echo "  journalctl -u blinkt-my-limit -n 20         # recent service logs"
echo "  sudo systemctl restart blinkt-my-limit      # apply settings changes"
