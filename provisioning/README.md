# Fully headless setup

For a Pi with no keyboard, mouse, or monitor attached — the normal case
for a tiny desk gauge. You do everything from your own computer before
the Pi is ever powered on; when it boots, it configures its own wifi,
creates its login, and installs blinkt-my-limit by itself.

This works for any Pi Zero W, Zero 2 W, 3, 4, or 5 running Raspberry Pi
OS **Bookworm or newer**. A Pi Zero W (the original, single-core one —
not the Zero 2 W) needs the **32-bit** version of Raspberry Pi OS; every
other supported board can use either 32- or 64-bit.

## What you need

- The SD card, a card reader for your computer, and this repo cloned
  (or just the `provisioning/` folder) somewhere on your computer.
- A [Pimoroni Blinkt!](https://shop.pimoroni.com/products/blinkt)
  pushed onto the Pi's GPIO pins (rounded corners matching the Pi's,
  facing the USB ports). A Pi Zero W needs a 40-pin header — either the
  "WH" variant (comes with one pre-soldered) or one you've soldered/
  pressed on yourself.
- Your wifi network's name, password, and country (the two-letter
  regulatory code, e.g. `US`, `GB`, `DE` — required for the wifi radio
  to legally operate, and it's not guessable from the SSID).
- Claude Code logged in on this computer already (`claude` — see
  <https://claude.ai/download> if not), so its login file exists at
  `~/.claude/.credentials.json` (or in the macOS Keychain).
- `bash`, `openssl`, and `python3` on your computer. All three are
  already on macOS and virtually every Linux distro; on Windows, run
  this from WSL.

## Steps

1. **Flash the SD card.** Use [Raspberry Pi
   Imager](https://www.raspberrypi.com/software/), `rpi-imager --cli`,
   balenaEtcher, or `dd` to write **Raspberry Pi OS Lite** to the card
   (32-bit for a Pi Zero W, either bitness for everything else). Skip
   Imager's "OS Customisation" dialog — `sdcard-setup.sh` below does
   the equivalent job. (If you already used it, that's fine too:
   `sdcard-setup.sh` detects and preserves it.)

   Leave the card's boot partition mounted (don't eject) once flashing
   finishes.

2. **Run the setup script** from your computer, pointed at the SD
   card and your wifi details:

   ```bash
   cd blinkt-my-limit
   ./provisioning/sdcard-setup.sh \
       --ssid "Your Wifi Name" \
       --country US \
       --hostname blinkt-my-limit
   ```

   It'll prompt for the wifi password (hidden input) if you don't pass
   `--password`, auto-detect the boot partition (or pass `--boot PATH`
   if it can't), auto-detect your SSH public key and Claude login, and
   print exactly what it staged. Run `./provisioning/sdcard-setup.sh
   --help` for the full list of options — you can also set a login
   password, brightness, poll interval, a different user or hostname,
   or point at a different credentials file or repo fork.

   Everything it needs to write only touches the SD card's boot
   partition (the one every OS can read and write without extra
   tools) — it never touches your computer's own settings.

3. **Eject the card, insert it in the Pi, and power it on.** No
   keyboard or monitor needed from here. On first boot the Pi:
   - brings up wifi using the network profile that was staged,
   - creates the login user,
   - installs its SSH key (if you had one),
   - waits for internet, then clones blinkt-my-limit, installs your
     staged Claude credentials, and runs `install.sh`,
   - deletes the staged wifi password and Claude credentials from the
     SD card once they're safely installed on the real filesystem.

   Give it 3-5 minutes — longer on a Pi Zero W the first time, since
   it's compiling and installing packages over wifi on a single core.
   The Blinkt! sweeps once installation finishes, then starts showing
   your usage bar (or the dim "not connected" pattern if you skipped
   the Claude credentials step).

4. **Check on it**, if you want to:

   ```bash
   ssh YOUR_USER@blinkt-my-limit.local
   blinkt-my-limit check
   ```

   Setup progress and any errors are also logged on the Pi itself at
   `/boot/firmware/blinkt-my-limit-firstrun.log` — readable by putting
   the SD card back in your computer if SSH isn't reachable yet.

## How it works

Two scripts get copied onto the boot partition and chained together
via systemd, because the Pi's network isn't up yet at the earliest
point a first-boot script can run:

- **`firstrun.sh`** runs once, very early in the first boot, via the
  same `systemd.run=` kernel command-line hook Raspberry Pi Imager's
  own "OS Customisation" uses. At this point there's no network yet,
  so it only does things that don't need one: writing the wifi
  connection profile directly (the same file format Imager's own
  `imager_custom` tool writes), enabling SSH, and installing+enabling
  a second systemd service to run the rest once the network is up.
- **`blinkt-my-limit-bootstrap.service`** (its payload is
  `blinkt-my-limit-bootstrap.sh`, also staged on the boot partition)
  is ordered `After=network-online.target`, so by the time it runs,
  wifi is guaranteed to be working. It waits for internet, installs
  git, clones blinkt-my-limit, installs your SSH key and Claude
  credentials with the right ownership and permissions, runs
  `install.sh`, then disables and deletes itself — including scrubbing
  the staged secrets off the boot partition.

If it fails partway (no internet yet, a flaky download), the bootstrap
service simply retries on the next boot — power-cycling the Pi is a
safe way to retry.

## Security notes

- Your wifi password and Claude login sit in **plain text** on the
  SD card's boot partition (any OS can read a FAT32 partition, so
  there's no way around this) until first boot consumes and deletes
  them. Treat the card as sensitive between running `sdcard-setup.sh`
  and that first boot completing — same as you'd treat a piece of
  paper with your wifi password on it.
- After the Pi's `blinkt-my-limit-bootstrap.sh` installs your Claude
  credentials, the same caveat from the main README applies: the Pi
  starts refreshing that login itself, so the computer you copied it
  from will likely need to log in to Claude Code again once. That's
  expected — afterwards both machines work independently.
- The account `sdcard-setup.sh` creates gets Raspberry Pi OS's normal
  passwordless `sudo` for the first configured user — same as if you'd
  set it up through Raspberry Pi Imager or a keyboard and monitor.
