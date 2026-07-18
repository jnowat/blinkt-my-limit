# blinkt-my-limit

Turn a Raspberry Pi with a [Pimoroni Blinkt!](https://shop.pimoroni.com/products/blinkt)
into a tiny desk gauge for your Claude subscription: the 8 LEDs fill up
**orange** as you use up your **5-hour usage limit** — the same number
Claude Code shows on its `/usage` screen.

```
  your 5-hour window at 30%:

  ┌───────────────────────────────┐
  │ 🟠 🟠 🔸 ·  ·  ·  ·  ·        │   2 solid LEDs + a dimmer third
  └───────────────────────────────┘
```

Each LED is 12.5% of the window. The "current" LED glows dimmer or
brighter in proportion to the fraction it covers, so the bar moves
smoothly. When all 8 are lit, you've hit the limit — time for a tea
break until the window resets.

## What the LEDs mean

| LEDs | Meaning |
| --- | --- |
| Orange bar, filling left to right | Your 5-hour usage. More LEDs = closer to the limit. |
| All 8 solid orange | Limit reached (it resets on its own — the bar will drop). |
| Dim alternating pattern (every other LED) | The Pi can't read your usage right now. Run `blinkt-my-limit check` to see why. Usually it means the Claude account isn't connected yet. |
| All off | The service isn't running (`systemctl status blinkt-my-limit`). |

## What you need

- A Raspberry Pi (any model with a 40-pin header — Pi 5, 4, 3, Zero 2 W,
  Zero W all work) running **Raspberry Pi OS Bookworm or newer**, with
  internet access. A Pi Zero W (the original, single-core one — not the
  Zero 2 W) needs the **32-bit** build of Raspberry Pi OS; every other
  board here works with either 32- or 64-bit. Note the Zero W's 40-pin
  header often isn't soldered on unless you bought the "WH" variant or
  add one yourself — the Blinkt! needs it either way.
- A Pimoroni Blinkt! pushed onto the GPIO pins. The Blinkt!'s **rounded
  corners** should match the Pi's corners (the LEDs face the USB ports).
- A Claude **Pro or Max subscription** (that's what has the 5-hour limit).

**No keyboard, mouse, or monitor for the Pi?** Skip straight to [Fully
headless setup](provisioning/README.md) — it covers everything below
(wifi, login, and connecting your Claude account) from your own
computer, before the Pi is ever powered on.

## Install

Open a terminal on the Pi (or SSH in) and paste these three blocks one
at a time:

```bash
sudo apt update && sudo apt install -y git
```

```bash
git clone https://github.com/jnowat/blinkt-my-limit.git
cd blinkt-my-limit
```

```bash
./install.sh
```

The installer sets everything up (Python environment, permissions, a
service that starts at every boot) and sweeps the LEDs once so you can
see the Blinkt! working. It ends by telling you whether your Claude
account is connected yet — for a fresh Pi it won't be, so do the one
manual step below.

## Connect your Claude account

The Pi reads your usage with the same login file Claude Code uses:
`~/.claude/.credentials.json`. Get one onto the Pi in either way — the
service notices the file appear and starts showing your usage within a
couple of minutes, no restart needed.

### Option A — log in to Claude Code on the Pi (recommended)

Best on a Pi 4 or Pi 5 with 64-bit Raspberry Pi OS (Claude Code needs a
64-bit OS and likes 4 GB+ RAM):

```bash
curl -fsSL https://claude.ai/install.sh | bash
~/.local/bin/claude
```

Claude Code opens — choose **log in with your Claude account**
(subscription), finish in the browser, then quit Claude Code (`Ctrl+C`
twice or `/exit`). That's it: the login file now exists on the Pi and
stays fresh on its own.

### Option B — copy the login file from your computer

For smaller Pis (Zero 2 W, Pi 3) or if you'd rather not install Claude
Code on the Pi. Run **one** command on the computer where you already
use Claude Code (replace `YOUR_PI_USER` with your Pi's username):

**Linux / WSL:**

```bash
ssh YOUR_PI_USER@raspberrypi.local 'mkdir -p ~/.claude && umask 077 && cat > ~/.claude/.credentials.json && chmod 600 ~/.claude/.credentials.json' < ~/.claude/.credentials.json
```

**macOS** (the login lives in the Keychain, not a file):

```bash
security find-generic-password -s "Claude Code-credentials" -w | ssh YOUR_PI_USER@raspberrypi.local 'mkdir -p ~/.claude && umask 077 && cat > ~/.claude/.credentials.json && chmod 600 ~/.claude/.credentials.json'
```

No temporary files anywhere, and the file lands on the Pi readable only
by you.

> **Heads-up:** a Claude login can only be kept fresh from one place.
> After the copy, the Pi takes over refreshing this login, so the
> computer you copied it from will likely ask you to log in to Claude
> Code again once. That's expected and harmless — afterwards both keep
> working independently.

Finally, verify from the Pi:

```bash
blinkt-my-limit check
```

## Settings

Want it dimmer, brighter, or checked more often?

```bash
cd ~/blinkt-my-limit
cp blinkt-my-limit.env.example blinkt-my-limit.env
nano blinkt-my-limit.env          # uncomment and edit what you like
sudo systemctl restart blinkt-my-limit
```

The two knobs that matter: `BML_BRIGHTNESS` (0.04–1.0, default 0.1 —
the Blinkt! is *very* bright, and below 0.04 the LEDs would turn off
entirely, so lower values are bumped up) and `BML_POLL_SECONDS`
(default 120, minimum 30; Anthropic rate-limits this data, so lower
isn't better — if the Pi is told to slow down it backs off politely on
its own).

## Troubleshooting

| Symptom | Try this |
| --- | --- |
| Nothing ever lights up | Stop the service (`sudo systemctl stop blinkt-my-limit`), run `blinkt-my-limit demo`, start it again (`sudo systemctl start blinkt-my-limit`). No sweep? Re-seat the Blinkt! (rounded corners matching the Pi's, LEDs facing the USB ports). The service holds the LEDs while running, which is why it needs stopping first. |
| Dim alternating pattern | `blinkt-my-limit check` explains what's wrong in plain words. |
| "token refresh rejected" in check | The login was revoked (e.g. you logged out everywhere). Redo [Connect your Claude account](#connect-your-claude-account). |
| Want to see what the service is doing | `journalctl -u blinkt-my-limit -n 30` |
| Bar seems stuck | The data source rate-limits; the service keeps the last good bar and retries with backoff. Give it a few minutes, then check the logs. |
| Set up with [Fully headless setup](provisioning/README.md) and nothing's happening | Put the SD card back in your computer and read `/boot/firmware/blinkt-my-limit-firstrun.log` — it records every step of the first-boot process, including why it stopped. |

## Updating

```bash
cd ~/blinkt-my-limit
git pull
./install.sh
```

The installer stops the service while it updates and starts the new
version when it's done.

## Uninstall

```bash
cd ~/blinkt-my-limit
./uninstall.sh
```

Already deleted the folder? Remove the service by hand:

```bash
sudo systemctl disable --now blinkt-my-limit
sudo rm -f /etc/systemd/system/blinkt-my-limit.service /usr/local/bin/blinkt-my-limit
sudo systemctl daemon-reload
```

## How it works (and honest caveats)

- A small Python service (`blinkt_my_limit.py`, standard library only)
  polls the endpoint Claude Code's `/usage` screen reads
  (`api.anthropic.com/api/oauth/usage`) every 2 minutes and maps
  `five_hour.utilization` (0–100%) onto the 8 LEDs.
- **This endpoint is not officially documented.** It's what the Claude
  Code app itself uses and what community usage monitors use, but
  Anthropic could change it any day. If the bar ever goes to the
  alternating pattern and `check` says the response format changed,
  look for an update of this project.
- Reading your usage does **not** consume any of your usage.
- Access tokens expire after ~8 hours, so the service refreshes them
  with your refresh token and writes the rotated tokens back to
  `~/.claude/.credentials.json` (atomically, permissions `600`) — the
  same thing Claude Code does. If the refresh is ever rejected, the
  service stops trying (no hammering) and waits for you to fix the
  file, showing the alternating pattern.
- Your credentials never leave the Pi and are only ever sent to
  Anthropic's own servers. Treat the Pi accordingly: anyone with access
  to it can use your Claude account.

## Developing / running without a Blinkt

```bash
python3 -m unittest discover tests        # no hardware, no internet needed
python3 blinkt_my_limit.py demo --console # ASCII bar in your terminal
python3 blinkt_my_limit.py run --console  # the real loop, ASCII output
```

The tests include an integration suite that runs the daemon against a
local fake of Anthropic's API, covering token rotation, rate limiting,
and disk-failure recovery.
