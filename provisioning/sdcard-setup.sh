#!/usr/bin/env bash
# sdcard-setup.sh — headless setup for blinkt-my-limit on a Pi with no
# keyboard, mouse, or monitor of its own.
#
# Run this on YOUR computer (Linux, macOS, or WSL) after flashing
# Raspberry Pi OS (Bookworm or newer, Lite is fine) onto the SD card
# with Raspberry Pi Imager, rpi-imager --cli, balenaEtcher, or plain
# dd — with or without using Imager's own "OS Customisation" dialog.
# Leave the SD card's boot partition mounted (don't eject after
# flashing) and run this against it.
#
# It stages your wifi credentials, an SSH key, and your Claude Code
# login onto the boot partition (the only partition every OS can read
# and write without extra tools) and installs a two-stage first-boot
# script that, on first power-up, brings up wifi, creates your login,
# clones blinkt-my-limit, installs your Claude credentials, and runs
# install.sh — all with no interaction. See provisioning/README.md (or
# the "Fully headless setup" section of the main README) for the walk-
# through.
set -euo pipefail

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
step() { printf '\n\033[1;33m==>\033[0m \033[1m%s\033[0m\n' "$*"; }
err() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33mWarning:\033[0m %s\n' "$*" >&2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_URL="https://github.com/jnowat/blinkt-my-limit.git"

usage() {
    cat <<'EOF'
Usage: sdcard-setup.sh --boot PATH --ssid SSID --country CC [options]

Required:
  --boot PATH            Path to the SD card's mounted boot partition
                          (e.g. /Volumes/bootfs on macOS, /media/you/bootfs
                          on Linux). Omit to try auto-detection.
  --ssid SSID             Wifi network name.
  --country CC            Two-letter wifi regulatory country code
                          (e.g. US, GB, DE) — required for the wifi
                          radio to legally operate.

Wifi:
  --password PASS         Wifi password. Prompted (hidden) if omitted.
                          Pass "" for an open network.

Pi login:
  --user NAME             Username to create on the Pi (default: pi).
  --user-password PASS    Password for that account. If omitted, a
                          random one is generated and printed once —
                          you'll mainly use the SSH key below instead.
  --ssh-key PATH           Public key file to authorize for SSH login.
                          Default: the first of ~/.ssh/id_ed25519.pub,
                          ~/.ssh/id_rsa.pub that exists. Pass "" to skip.
  --hostname NAME          Pi hostname (default: blinkt-my-limit). Once
                          booted, reachable at NAME.local.

Claude account:
  --credentials PATH       Path to Claude Code's credentials.json.
                          Default: ~/.claude/.credentials.json, falling
                          back to the macOS Keychain. Pass "" to skip
                          (the Blinkt shows "not connected" until you
                          add it later, see the main README).

Misc:
  --brightness N           BML_BRIGHTNESS override (0.04-1.0).
  --poll-seconds N         BML_POLL_SECONDS override (min 30).
  --repo URL                Repo to clone (default: this project's own
                          GitHub URL — override for a fork).
  -h, --help               Show this help.
EOF
}

BOOT=""
SSID=""
WIFI_PASSWORD=""
WIFI_PASSWORD_SET=0
WIFI_COUNTRY=""
TARGET_USER="pi"
USER_PASSWORD=""
SSH_KEY=""
SSH_KEY_SET=0
TARGET_HOSTNAME="blinkt-my-limit"
CREDS_PATH=""
CREDS_SET=0
BRIGHTNESS=""
POLL_SECONDS=""

while [ $# -gt 0 ]; do
    case "$1" in
        --boot) BOOT="$2"; shift 2 ;;
        --ssid) SSID="$2"; shift 2 ;;
        --password) WIFI_PASSWORD="$2"; WIFI_PASSWORD_SET=1; shift 2 ;;
        --country) WIFI_COUNTRY="$2"; shift 2 ;;
        --user) TARGET_USER="$2"; shift 2 ;;
        --user-password) USER_PASSWORD="$2"; shift 2 ;;
        --ssh-key) SSH_KEY="$2"; SSH_KEY_SET=1; shift 2 ;;
        --hostname) TARGET_HOSTNAME="$2"; shift 2 ;;
        --credentials) CREDS_PATH="$2"; CREDS_SET=1; shift 2 ;;
        --brightness) BRIGHTNESS="$2"; shift 2 ;;
        --poll-seconds) POLL_SECONDS="$2"; shift 2 ;;
        --repo) REPO_URL="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) err "unknown option: $1"; usage; exit 1 ;;
    esac
done

whoami_safe() { echo "${USER:-$(id -un 2>/dev/null)}"; }

# --- Locate the boot partition ---------------------------------------------
if [ -z "$BOOT" ]; then
    ME="$(whoami_safe)"
    for candidate in /Volumes/bootfs /Volumes/boot \
                      "/media/$ME"/bootfs "/media/$ME"/boot* \
                      "/run/media/$ME"/bootfs; do
        if [ -f "$candidate/config.txt" ] 2>/dev/null; then
            BOOT="$candidate"
            break
        fi
    done
fi
if [ -z "$BOOT" ] || [ ! -f "$BOOT/config.txt" ] || [ ! -f "$BOOT/cmdline.txt" ]; then
    err "couldn't find the Pi's boot partition."
    echo "Pass it explicitly with --boot PATH — it's the small FAT32 volume" >&2
    echo "that appears when you insert the freshly-flashed SD card, and it" >&2
    echo "contains config.txt and cmdline.txt." >&2
    exit 1
fi
if [ ! -w "$BOOT" ]; then
    err "$BOOT is not writable (read-only mount?)."
    exit 1
fi
step "Target SD card: $BOOT"

# --- Validate required inputs ------------------------------------------------
if [ -z "$SSID" ]; then err "--ssid is required"; usage; exit 1; fi
if [ -z "$WIFI_COUNTRY" ]; then
    err "--country is required (two-letter wifi regulatory code, e.g. US, GB, DE)"
    usage
    exit 1
fi
WIFI_COUNTRY="$(printf '%s' "$WIFI_COUNTRY" | tr '[:lower:]' '[:upper:]')"
if ! [[ "$WIFI_COUNTRY" =~ ^[A-Z]{2}$ ]]; then
    err "--country must be exactly two letters (e.g. US, GB, DE)"
    exit 1
fi
if ! [[ "$TARGET_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
    err "--user '$TARGET_USER' doesn't look like a valid unix username"
    exit 1
fi
if [ "$WIFI_PASSWORD_SET" -eq 0 ] && [ -n "$SSID" ]; then
    read -r -s -p "Wifi password for '$SSID' (leave blank for an open network): " WIFI_PASSWORD
    echo
fi

# --- Wifi password sanity (WPA needs 8-63 chars; blank means open network) -
if [ -n "$WIFI_PASSWORD" ] && { [ "${#WIFI_PASSWORD}" -lt 8 ] || [ "${#WIFI_PASSWORD}" -gt 63 ]; }; then
    err "wifi password must be 8-63 characters (WPA/WPA2), or empty for an open network"
    exit 1
fi

# --- Existing firstrun.sh from Raspberry Pi Imager? preserve it ------------
if [ -f "$BOOT/firstrun.sh" ] && ! grep -q "blinkt-my-limit" "$BOOT/firstrun.sh" 2>/dev/null; then
    step "Found an existing firstrun.sh (from Raspberry Pi Imager's OS Customisation) — chaining it"
    mv "$BOOT/firstrun.sh" "$BOOT/firstrun-imager-orig.sh"
    chmod +x "$BOOT/firstrun-imager-orig.sh"
fi

# --- User account: don't clobber an Imager-created userconf.txt -----------
if [ -f "$BOOT/userconf.txt" ]; then
    step "Found an existing userconf.txt — keeping the account it defines"
    EXISTING_USER="$(cut -d: -f1 "$BOOT/userconf.txt")"
    if [ -n "$EXISTING_USER" ]; then
        TARGET_USER="$EXISTING_USER"
        echo "  Using existing user: $TARGET_USER"
    fi
else
    step "Setting up the login for user '$TARGET_USER'"
    if [ -z "$USER_PASSWORD" ]; then
        USER_PASSWORD="$(openssl rand -base64 18)"
        GENERATED_PASSWORD=1
    fi
    HASH=""
    if command -v openssl >/dev/null 2>&1; then
        HASH="$(openssl passwd -6 "$USER_PASSWORD" 2>/dev/null || true)"
    fi
    if [ -z "$HASH" ] && command -v python3 >/dev/null 2>&1; then
        HASH="$(python3 - "$USER_PASSWORD" <<'PY' 2>/dev/null
import crypt, sys
print(crypt.crypt(sys.argv[1], crypt.mksalt(crypt.METHOD_SHA512)))
PY
)"
    fi
    if [ -z "$HASH" ] && command -v mkpasswd >/dev/null 2>&1; then
        HASH="$(mkpasswd -m sha-512 "$USER_PASSWORD" 2>/dev/null || true)"
    fi
    if [ -z "$HASH" ]; then
        err "couldn't hash the account password (need 'openssl passwd -6', or python3 with the 'crypt' module, or 'mkpasswd')."
        echo "On macOS, try:  docker run --rm alpine sh -c \"apk add -q mkpasswd >/dev/null && mkpasswd -m sha-512\"" >&2
        exit 1
    fi
    printf '%s:%s\n' "$TARGET_USER" "$HASH" > "$BOOT/userconf.txt"
    if [ "${GENERATED_PASSWORD:-0}" -eq 1 ]; then
        bold "  Generated console password for '$TARGET_USER': $USER_PASSWORD"
        echo "  (Write this down — it's not saved anywhere else. You'll mostly log"
        echo "  in with the SSH key below instead, this is just a fallback.)"
    fi
fi

# --- SSH key -----------------------------------------------------------------
if [ "$SSH_KEY_SET" -eq 0 ]; then
    for candidate in "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_rsa.pub"; do
        if [ -f "$candidate" ]; then
            SSH_KEY="$candidate"
            break
        fi
    done
fi
STAGE="$BOOT/blinkt-my-limit-stage"
mkdir -p "$STAGE"
if [ -n "$SSH_KEY" ]; then
    if [ ! -f "$SSH_KEY" ]; then
        err "--ssh-key $SSH_KEY not found"
        exit 1
    fi
    cp "$SSH_KEY" "$STAGE/authorized_keys"
    step "SSH key staged: $SSH_KEY"
    echo "  Once booted:  ssh $TARGET_USER@$TARGET_HOSTNAME.local"
else
    warn "no SSH key staged — you'll need the console password above to log in over SSH."
fi

# --- Claude credentials --------------------------------------------------
step "Claude account credentials"
if [ "$CREDS_SET" -eq 1 ] && [ -z "$CREDS_PATH" ]; then
    # --credentials "" : explicit skip.
    warn "skipping Claude credentials (--credentials \"\") — the Blinkt will show its"
    warn "'not connected' pattern until you add them later (see the main README)."
elif [ "$CREDS_SET" -eq 1 ]; then
    # --credentials PATH : must exist and be valid.
    if [ ! -f "$CREDS_PATH" ]; then
        err "--credentials $CREDS_PATH not found"
        exit 1
    fi
    if ! python3 -c "import json,sys; d=json.load(open(sys.argv[1])); assert d['claudeAiOauth']['accessToken']" "$CREDS_PATH" 2>/dev/null; then
        err "$CREDS_PATH doesn't look like a Claude Code credentials file"
        exit 1
    fi
    install -m 600 "$CREDS_PATH" "$STAGE/credentials.json"
    echo "  Staged from $CREDS_PATH"
else
    # Default: ~/.claude/.credentials.json, falling back to the macOS Keychain.
    DEFAULT_CREDS="$HOME/.claude/.credentials.json"
    if [ -f "$DEFAULT_CREDS" ] && python3 -c "import json,sys; d=json.load(open(sys.argv[1])); assert d['claudeAiOauth']['accessToken']" "$DEFAULT_CREDS" 2>/dev/null; then
        install -m 600 "$DEFAULT_CREDS" "$STAGE/credentials.json"
        echo "  Staged from $DEFAULT_CREDS"
    elif [ "$(uname)" = "Darwin" ] && command -v security >/dev/null 2>&1 && \
         security find-generic-password -s "Claude Code-credentials" -w >/tmp/.bml-creds.$$ 2>/dev/null; then
        install -m 600 /tmp/.bml-creds.$$ "$STAGE/credentials.json"
        rm -f /tmp/.bml-creds.$$
        echo "  Staged from the macOS Keychain"
    else
        warn "no Claude credentials found at $DEFAULT_CREDS (or the macOS Keychain)."
        warn "Log in with 'claude' on this computer first and re-run, or connect the"
        warn "Pi's Claude account later (see the main README). Continuing without it —"
        warn "the Blinkt will show its 'not connected' pattern until then."
    fi
fi

# --- Optional env overrides ------------------------------------------------
if [ -n "$BRIGHTNESS" ] || [ -n "$POLL_SECONDS" ]; then
    {
        [ -n "$BRIGHTNESS" ] && printf 'BML_BRIGHTNESS=%s\n' "$BRIGHTNESS"
        [ -n "$POLL_SECONDS" ] && printf 'BML_POLL_SECONDS=%s\n' "$POLL_SECONDS"
    } > "$STAGE/blinkt-my-limit.env"
fi

# --- config.env: every value is shell-quoted (%q), so firstrun.sh/bootstrap.sh
# can safely `source` it regardless of what characters are in the wifi
# password or hostname. -------------------------------------------------------
{
    printf 'SSID=%q\n' "$SSID"
    printf 'WIFI_PASSWORD=%q\n' "$WIFI_PASSWORD"
    printf 'WIFI_COUNTRY=%q\n' "$WIFI_COUNTRY"
    printf 'TARGET_USER=%q\n' "$TARGET_USER"
    printf 'TARGET_HOSTNAME=%q\n' "$TARGET_HOSTNAME"
    printf 'REPO_URL=%q\n' "$REPO_URL"
} > "$STAGE/config.env"
chmod 600 "$STAGE/config.env"

# --- Install the two-stage first-boot scripts -------------------------------
step "Installing the first-boot scripts"
install -m 755 "$SCRIPT_DIR/firstrun.sh" "$BOOT/firstrun.sh"
install -m 755 "$SCRIPT_DIR/bootstrap.sh" "$BOOT/blinkt-my-limit-bootstrap.sh"

# Hook firstrun.sh into the boot process, unless something already has
# (e.g. Raspberry Pi Imager's own customisation already added this).
if ! grep -q 'systemd.run=' "$BOOT/cmdline.txt"; then
    cp "$BOOT/cmdline.txt" "$BOOT/cmdline.txt.bak"
    sed -i.tmp -e '$ s/$/ systemd.run=\/boot\/firmware\/firstrun.sh systemd.run_success_action=none systemd.unit=kernel-command-line.target/' \
        "$BOOT/cmdline.txt"
    rm -f "$BOOT/cmdline.txt.tmp"
fi

step "Done"
bold "SD card ready. Next steps:"
cat <<EOF
  1. Eject "$BOOT" safely from your computer.
  2. Put the SD card in the Pi and power it on.
  3. Wait 3-5 minutes (longer on a Pi Zero W the first time — it's
     installing packages over wifi on a single core). The Blinkt! will
     sweep once install.sh finishes, then start showing your usage bar
     (or the dim "not connected" pattern if you skipped credentials).
  4. If you want to check on it: ssh $TARGET_USER@$TARGET_HOSTNAME.local
     then run: blinkt-my-limit check
     Progress/errors are also logged on the Pi itself at
     /boot/firmware/blinkt-my-limit-firstrun.log (readable by re-inserting
     the SD card into your computer if SSH isn't reachable).

Heads-up: your wifi password and Claude login sit in plain text on the
SD card's boot partition until first boot consumes and deletes them, so
treat the card as sensitive in the meantime (don't lose it, don't hand
it to anyone) — same as you would with any wifi password or login.
EOF
