#!/bin/bash
# blinkt-my-limit — stage 1 of headless first-boot setup.
#
# Copied verbatim onto the boot partition by sdcard-setup.sh and run
# ONCE, as root, very early in the Pi's first boot (via the
# `systemd.run=` kernel command-line hook — the same mechanism
# Raspberry Pi Imager's own "OS Customisation" uses). Network is not
# guaranteed to be up yet at this point, so this stage only does things
# that don't need it: writing the wifi profile, installing the SSH key,
# and registering stage 2 (bootstrap.sh) to run later, after the system
# reaches network-online.target. All the network-dependent work
# (cloning the repo, installing credentials, running install.sh)
# happens there instead.
#
# If Raspberry Pi Imager's own customisation was ALSO used, its
# generated firstrun.sh has been renamed to firstrun-imager-orig.sh by
# sdcard-setup.sh; we run it first so nothing it configured is lost.
set +e
exec >>/boot/firmware/blinkt-my-limit-firstrun.log 2>&1
echo "=== blinkt-my-limit firstrun.sh: $(date) ==="

BOOTFS=/boot/firmware
STAGE="$BOOTFS/blinkt-my-limit-stage"

if [ -x "$BOOTFS/firstrun-imager-orig.sh" ]; then
    echo "running Raspberry Pi Imager's own firstrun.sh first..."
    "$BOOTFS/firstrun-imager-orig.sh"
fi

if [ -f "$STAGE/config.env" ]; then
    # shellcheck disable=SC1091
    source "$STAGE/config.env"
else
    echo "no $STAGE/config.env — was this SD card set up with sdcard-setup.sh?"
    exit 0
fi

# --- Wifi --------------------------------------------------------------
# NetworkManager isn't running yet at this point in boot, so we write its
# connection profile straight to disk instead of going through `nmcli`
# (which `raspi-config nonint do_wifi_ssid_passphrase` needs a live
# NetworkManager for). This mirrors exactly what Raspberry Pi Imager's
# own customisation does via imager_custom's set_wlan, right down to the
# file it writes — imager_custom is used directly when present, since
# it's the more battle-tested path; the inline fallback below only
# exists for images that don't ship it.
if [ -n "${SSID:-}" ]; then
    echo "configuring wifi for SSID '$SSID' (country $WIFI_COUNTRY)..."
    if [ -x /usr/lib/raspberrypi-sys-mods/imager_custom ]; then
        /usr/lib/raspberrypi-sys-mods/imager_custom set_wlan "$SSID" "$WIFI_PASSWORD" "$WIFI_COUNTRY"
    else
        raspi-config nonint do_wifi_country "$WIFI_COUNTRY" 2>/dev/null
        mkdir -p /etc/NetworkManager/system-connections
        CONNFILE=/etc/NetworkManager/system-connections/preconfigured.nmconnection
        UUID="$(cat /proc/sys/kernel/random/uuid)"
        {
            echo "[connection]"
            echo "id=preconfigured"
            echo "uuid=$UUID"
            echo "type=wifi"
            echo "[wifi]"
            echo "mode=infrastructure"
            echo "ssid=$SSID"
            echo "hidden=false"
            echo "[ipv4]"
            echo "method=auto"
            echo "[ipv6]"
            echo "addr-gen-mode=default"
            echo "method=auto"
            echo "[proxy]"
        } > "$CONNFILE"
        if [ -n "$WIFI_PASSWORD" ]; then
            {
                echo "[wifi-security]"
                echo "key-mgmt=wpa-psk"
                echo "psk=$WIFI_PASSWORD"
            } >> "$CONNFILE"
        fi
        chmod 600 "$CONNFILE"
    fi
    rfkill unblock wifi 2>/dev/null
fi

# --- Hostname ------------------------------------------------------------
# Same two calls imager_custom's set_hostname makes.
if [ -n "${TARGET_HOSTNAME:-}" ]; then
    echo "setting hostname to $TARGET_HOSTNAME..."
    raspi-config nonint do_hostname "$TARGET_HOSTNAME"
    echo "$TARGET_HOSTNAME" > /etc/hostname
fi

TARGET_USER="${TARGET_USER:-pi}"
HOME_DIR="/home/$TARGET_USER"

# Enable SSH. (The SSH key itself, if any, is installed by stage 2
# instead of here: this stage runs so early that userconf.txt's account
# creation isn't guaranteed to have happened yet, but the password from
# userconf.txt works as soon as SSH is up either way.)
touch "$BOOTFS/ssh"

# --- Register stage 2 to run once network is up -------------------------
echo "installing blinkt-my-limit-bootstrap.service..."
cat > /etc/systemd/system/blinkt-my-limit-bootstrap.service <<UNIT
[Unit]
Description=blinkt-my-limit one-time headless bootstrap (clone, credentials, install)
Wants=network-online.target
After=network-online.target
ConditionPathExists=!$HOME_DIR/.blinkt-my-limit-bootstrapped

[Service]
Type=oneshot
ExecStart=/boot/firmware/blinkt-my-limit-bootstrap.sh
RemainAfterExit=yes
TimeoutStartSec=1800
StandardOutput=append:/boot/firmware/blinkt-my-limit-firstrun.log
StandardError=append:/boot/firmware/blinkt-my-limit-firstrun.log

[Install]
WantedBy=multi-user.target
UNIT
chmod +x "$BOOTFS/blinkt-my-limit-bootstrap.sh" 2>/dev/null
systemctl enable blinkt-my-limit-bootstrap.service

# --- Standard first-boot cleanup (matches Imager's own firstrun.sh) -----
rm -f "$BOOTFS/firstrun.sh" "$BOOTFS/firstrun-imager-orig.sh"
cp "$BOOTFS/cmdline.txt" "$BOOTFS/cmdline.txt.bak" 2>/dev/null
sed -i 's| systemd.run[^ ]*||g; s| systemd\.run_success_action[^ ]*||g; s| systemd\.unit=kernel-command-line\.target||g' \
    "$BOOTFS/cmdline.txt" 2>/dev/null

echo "=== firstrun.sh done: $(date) — bootstrap.service will finish the rest after boot ==="
exit 0
