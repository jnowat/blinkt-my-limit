#!/bin/bash
# blinkt-my-limit — stage 2 of headless first-boot setup.
#
# Installed and enabled by firstrun.sh as a systemd oneshot service
# (blinkt-my-limit-bootstrap.service), ordered After=network-online.target
# so, unlike firstrun.sh, this stage can rely on internet access. Runs
# once, as root, then disables and deletes itself.
set +e
BOOTFS=/boot/firmware
STAGE="$BOOTFS/blinkt-my-limit-stage"
LOG="$BOOTFS/blinkt-my-limit-firstrun.log"
echo "=== blinkt-my-limit bootstrap.sh: $(date) ===" | tee -a "$LOG"

# shellcheck disable=SC1091
source "$STAGE/config.env" 2>/dev/null

TARGET_USER="${TARGET_USER:-pi}"
REPO_URL="${REPO_URL:-https://github.com/jnowat/blinkt-my-limit.git}"
HOME_DIR="/home/$TARGET_USER"
REPO_DIR="$HOME_DIR/blinkt-my-limit"
MARKER="$HOME_DIR/.blinkt-my-limit-bootstrapped"

cleanup_and_exit() {
    # Scrub secrets from the (FAT32, plaintext-readable) boot partition
    # now that they're installed on the real filesystem with real
    # permissions. shred is best-effort on FAT32 (no journaling to
    # fight, but no guarantees either); it's still strictly better than
    # leaving the file behind.
    shred -u "$STAGE/credentials.json" 2>/dev/null || rm -f "$STAGE/credentials.json"
    rm -f "$STAGE/config.env" "$STAGE/authorized_keys" "$STAGE/blinkt-my-limit.env" 2>/dev/null
    rmdir "$STAGE" 2>/dev/null
    systemctl disable blinkt-my-limit-bootstrap.service 2>/dev/null
    rm -f /etc/systemd/system/blinkt-my-limit-bootstrap.service
    systemctl daemon-reload 2>/dev/null
    rm -f "$BOOTFS/blinkt-my-limit-bootstrap.sh"
    echo "=== bootstrap.sh done: $(date) (exit $1) ===" | tee -a "$LOG"
    exit "$1"
}

if [ -f "$MARKER" ]; then
    echo "already bootstrapped ($MARKER exists) — nothing to do" | tee -a "$LOG"
    cleanup_and_exit 0
fi

if ! id "$TARGET_USER" >/dev/null 2>&1; then
    echo "user $TARGET_USER does not exist yet — will retry next boot" | tee -a "$LOG"
    exit 1  # do NOT clean up: retry on next boot (unit is not one-shot-forever until it succeeds)
fi

echo "waiting for internet..." | tee -a "$LOG"
ok=0
for _ in $(seq 1 40); do
    if curl -fsS --max-time 5 https://raw.githubusercontent.com >/dev/null 2>&1; then
        ok=1
        break
    fi
    sleep 5
done
if [ "$ok" -ne 1 ]; then
    echo "no internet after ~3 minutes — will retry next boot" | tee -a "$LOG"
    exit 1
fi

echo "installing git..." | tee -a "$LOG"
apt-get update -y >>"$LOG" 2>&1
apt-get install -y git >>"$LOG" 2>&1

if [ ! -d "$REPO_DIR/.git" ]; then
    echo "cloning $REPO_URL..." | tee -a "$LOG"
    su -l "$TARGET_USER" -c "git clone --depth 1 '$REPO_URL' '$REPO_DIR'" >>"$LOG" 2>&1
else
    echo "$REPO_DIR already exists, updating..." | tee -a "$LOG"
    su -l "$TARGET_USER" -c "cd '$REPO_DIR' && git pull --ff-only" >>"$LOG" 2>&1
fi
if [ ! -d "$REPO_DIR/.git" ]; then
    echo "clone failed — will retry next boot" | tee -a "$LOG"
    exit 1
fi

if [ -f "$STAGE/authorized_keys" ]; then
    echo "installing SSH key for $TARGET_USER..." | tee -a "$LOG"
    install -d -o "$TARGET_USER" -g "$TARGET_USER" -m 700 "$HOME_DIR/.ssh"
    install -o "$TARGET_USER" -g "$TARGET_USER" -m 600 \
        "$STAGE/authorized_keys" "$HOME_DIR/.ssh/authorized_keys"
fi

if [ -f "$STAGE/credentials.json" ]; then
    echo "installing Claude credentials for $TARGET_USER..." | tee -a "$LOG"
    install -d -o "$TARGET_USER" -g "$TARGET_USER" -m 700 "$HOME_DIR/.claude"
    install -o "$TARGET_USER" -g "$TARGET_USER" -m 600 \
        "$STAGE/credentials.json" "$HOME_DIR/.claude/.credentials.json"
else
    echo "no staged Claude credentials found at $STAGE/credentials.json — the Blinkt will show the 'not connected' pattern until you add them" | tee -a "$LOG"
fi

if [ -f "$STAGE/blinkt-my-limit.env" ]; then
    install -o "$TARGET_USER" -g "$TARGET_USER" -m 644 \
        "$STAGE/blinkt-my-limit.env" "$REPO_DIR/blinkt-my-limit.env"
fi

echo "running install.sh as $TARGET_USER..." | tee -a "$LOG"
su -l "$TARGET_USER" -c "cd '$REPO_DIR' && ./install.sh" >>"$LOG" 2>&1
install_status=$?
echo "install.sh exit status: $install_status" | tee -a "$LOG"

touch "$MARKER"
chown "$TARGET_USER:$TARGET_USER" "$MARKER"

cleanup_and_exit 0
