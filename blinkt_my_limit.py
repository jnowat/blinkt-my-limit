#!/usr/bin/env python3
"""blinkt-my-limit: show your Claude subscription's 5-hour usage limit
as an orange bar on a Pimoroni Blinkt! (8 APA102 LEDs).

Each LED represents 12.5% of the 5-hour window. LEDs fill from left to
right; the "current" LED dims in proportion to the fraction it covers,
so 30% usage looks like 2 solid LEDs plus a partially lit third.

Usage data comes from the same (undocumented) endpoint that Claude
Code's /usage screen reads, authenticated with the Claude Code OAuth
credentials in ~/.claude/.credentials.json. The access token is
refreshed automatically when it expires; refresh tokens rotate
(single-use), so the rotated token is always written back to the file
— and kept authoritative in memory if the write fails, because losing
a rotated token would force the user to log in again.

Commands:
    run    poll usage and drive the LEDs forever (default; used by systemd)
    check  one-shot diagnosis: are credentials OK, what is usage right now
    demo   sweep the bar 0 -> 100% once, to verify the Blinkt is working

Environment overrides (see blinkt-my-limit.env.example):
    BML_BRIGHTNESS        LED brightness 0.04-1.0  (default 0.1)
    BML_POLL_SECONDS      seconds between checks   (default 120, min 30)
    BML_CREDENTIALS_FILE  path to .credentials.json
    BML_DEBUG             set to 1 for verbose logging

Only the Python standard library is used, plus the `blinkt` library for
the LEDs themselves.
"""

import argparse
import http.client
import json
import logging
import os
import signal
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import namedtuple
from datetime import datetime

__version__ = "1.0.0"

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

NUM_PIXELS = 8
ORANGE = (255, 80, 0)  # a proper amber-orange on APA102 LEDs
# Below this fill level an LED's color would round down to invisible,
# so partially lit LEDs never dim past it.
MIN_VISIBLE_LEVEL = 0.15
# The Blinkt quantizes brightness to 32 steps; below 1/31 the LEDs turn
# off entirely, so user-set brightness is clamped to stay visible.
MIN_BRIGHTNESS = 0.04
HTTP_TIMEOUT = 15  # seconds
USER_AGENT = "blinkt-my-limit/%s (+https://github.com/jnowat/blinkt-my-limit)" % __version__
# Refresh the token this long before it actually expires.
EXPIRY_MARGIN_MS = 5 * 60 * 1000
# Access tokens last 8 hours; used when a refresh response omits expires_in.
DEFAULT_EXPIRES_IN = 28800
# After this many consecutive failed polls, stop showing the (stale) bar
# and show the attention pattern instead.
MAX_STALE_POLLS = 5
# Never wait longer than this between polls, even when backing off.
MAX_DELAY_SECONDS = 900

# The endpoint Claude Code's /usage screen reads. Undocumented but widely
# used by open-source usage monitors; may change without notice. It is
# also known to rate-limit aggressively, hence the gentle default poll
# rate and the 429 backoff below.
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
OAUTH_BETA_HEADER = "oauth-2025-04-20"
# Claude Code's public OAuth client id (not a secret; the PKCE flow has
# no client secret). Needed to refresh the access token. Two hosts serve
# the token endpoint; the second is a fallback.
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
TOKEN_URLS = (
    "https://platform.claude.com/v1/oauth/token",
    "https://console.anthropic.com/v1/oauth/token",
)

# Exceptions urllib can raise for network/response trouble. HTTPException
# covers truncated bodies (IncompleteRead) and bad status lines;
# ValueError covers json.JSONDecodeError and UnicodeDecodeError.
NETWORK_ERRORS = (urllib.error.URLError, http.client.HTTPException,
                  OSError, ValueError)


def _env_float(name, default):
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


BRIGHTNESS = max(MIN_BRIGHTNESS, min(1.0, _env_float("BML_BRIGHTNESS", 0.1)))
POLL_SECONDS = max(30.0, _env_float("BML_POLL_SECONDS", 120))
CREDENTIALS_FILE = os.environ.get(
    "BML_CREDENTIALS_FILE",
    os.path.expanduser("~/.claude/.credentials.json"),
)

log = logging.getLogger("blinkt-my-limit")

Usage = namedtuple("Usage", ["utilization", "resets_at"])


class SetupError(Exception):
    """Something the user must fix (missing/revoked credentials)."""


class TransientError(Exception):
    """Something that may fix itself (network down, API hiccup)."""


class RateLimitError(TransientError):
    """The API said 429; back off before asking again."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class AuthError(Exception):
    """The API rejected our token; try a refresh."""


# ---------------------------------------------------------------------------
# Pure logic (unit tested, no hardware or network)
# ---------------------------------------------------------------------------

def led_levels(utilization, count=NUM_PIXELS):
    """Map a 0-100 utilization percentage to per-LED fill levels (0.0-1.0).

    >>> led_levels(50)
    [1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0]
    """
    pct = max(0.0, min(100.0, float(utilization)))
    filled = pct / 100.0 * count
    full = int(filled)
    levels = [1.0] * full + [0.0] * (count - full)
    fraction = filled - full
    if full < count and fraction > 0:
        levels[full] = fraction
    return levels


def rgb_for_level(level):
    """Scale ORANGE by a fill level, keeping partial LEDs visible."""
    if level <= 0:
        return (0, 0, 0)
    level = min(1.0, max(level, MIN_VISIBLE_LEVEL))
    return tuple(int(round(channel * level)) for channel in ORANGE)


def parse_usage(payload):
    """Extract the 5-hour window usage from the API response."""
    five_hour = payload.get("five_hour") if isinstance(payload, dict) else None
    if not isinstance(five_hour, dict):
        raise ValueError(
            "response has no 'five_hour' usage window — is this account "
            "on a Claude subscription (Pro/Max)?"
        )
    utilization = five_hour.get("utilization")
    if not isinstance(utilization, (int, float)) or isinstance(utilization, bool):
        raise ValueError("'five_hour.utilization' is not a number")
    return Usage(
        utilization=max(0.0, min(100.0, float(utilization))),
        resets_at=five_hour.get("resets_at"),
    )


def token_expired(oauth, now_ms=None):
    """True when the access token is expired or about to expire."""
    expires_at = oauth.get("expiresAt")
    if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
        # No usable expiry info; assume valid and let a 401 trigger refresh.
        return False
    if now_ms is None:
        now_ms = time.time() * 1000
    return now_ms >= expires_at - EXPIRY_MARGIN_MS


def apply_refresh(oauth, payload, now_ms=None):
    """Fold a token-endpoint response into the claudeAiOauth dict."""
    if "access_token" not in payload:
        raise TransientError("token refresh response had no access_token")
    if now_ms is None:
        now_ms = time.time() * 1000
    oauth["accessToken"] = payload["access_token"]
    if payload.get("refresh_token"):
        oauth["refreshToken"] = payload["refresh_token"]
    expires_in = payload.get("expires_in")
    if not isinstance(expires_in, (int, float)) or isinstance(expires_in, bool):
        expires_in = DEFAULT_EXPIRES_IN
    oauth["expiresAt"] = int(now_ms + expires_in * 1000)
    return oauth


def parse_retry_after(value):
    """Parse a Retry-After header (seconds form only) to a float, or None."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds >= 0 else None


def next_delay(base, failures, retry_after=None):
    """Seconds to sleep before the next poll: linear backoff, capped."""
    delay = base * max(1, min(failures, 5))
    if retry_after:
        delay = max(delay, retry_after)
    return min(delay, MAX_DELAY_SECONDS)


def format_reset_time(resets_at):
    """Render an ISO-8601 reset timestamp as friendly local time."""
    try:
        moment = datetime.fromisoformat(resets_at).astimezone()
    except (TypeError, ValueError):
        return str(resets_at)
    if moment.date() == datetime.now().astimezone().date():
        return moment.strftime("%H:%M today")
    return moment.strftime("%H:%M on %b %d")


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------

def load_credentials(path):
    """Read Claude Code's credentials file; raise SetupError if unusable."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise SetupError(
            "no Claude credentials at %s — see the README section "
            "'Connect your Claude account'" % path
        )
    except (json.JSONDecodeError, OSError) as e:
        raise SetupError("could not read %s: %s" % (path, e))
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oauth, dict) or not oauth.get("accessToken"):
        raise SetupError(
            "%s does not look like a Claude Code credentials file "
            "(no claudeAiOauth.accessToken)" % path
        )
    return data


def save_credentials(path, data):
    """Atomically write credentials with owner-only permissions.

    fsyncs before the atomic rename: after a token rotation the old
    refresh token is already revoked, so losing the new one to a power
    cut would force the user to log in again.
    """
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".credentials.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def credentials_mtime(path):
    """Modification time of the credentials file, or None if missing."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


class CredentialStore:
    """Credentials with the in-memory copy as the source of truth.

    After a refresh the rotated token only exists here until the save
    succeeds, so a full disk or read-only SD card must not lose it:
    failed saves are retried on later polls, and the file is only
    re-read when someone else (e.g. Claude Code) actually changed it.
    """

    def __init__(self, path):
        self.path = path
        self.data = None
        self.loaded_mtime = None
        self.save_pending = False
        self.pending_base_mtime = None

    def load(self):
        """Return current credentials, reading the file only if it changed."""
        mtime = credentials_mtime(self.path)
        if self.save_pending:
            if mtime != self.pending_base_mtime:
                # Someone else rewrote the file while our save was
                # failing (e.g. the user logged in again). Their version
                # wins; drop our pending copy.
                log.info("credentials file changed on disk; using it")
                self.save_pending = False
                self.data = None
            else:
                self._try_save()
                return self.data
        if self.data is None or mtime != self.loaded_mtime:
            self.data = load_credentials(self.path)
            self.loaded_mtime = mtime
        return self.data

    def store(self, data):
        """Adopt refreshed credentials and try to persist them."""
        self.data = data
        self.save_pending = True
        self.pending_base_mtime = credentials_mtime(self.path)
        self._try_save()

    def file_changed(self):
        """True if the file on disk differs from what we last loaded."""
        return credentials_mtime(self.path) != self.loaded_mtime

    def _try_save(self):
        try:
            save_credentials(self.path, self.data)
        except OSError as e:
            # Never let a disk problem discard a rotated token: keep it
            # in memory and retry on the next poll.
            log.error(
                "could not save the refreshed Claude token to %s: %s — "
                "keeping it in memory and retrying (fix the disk, and "
                "avoid rebooting until this clears, or you may need to "
                "log in again)", self.path, e,
            )
        else:
            self.save_pending = False
            self.loaded_mtime = credentials_mtime(self.path)


def refresh_credentials(store):
    """Exchange the refresh token for a new access token and persist it.

    Refresh tokens are single-use: the response contains a new one and
    the old one is revoked immediately, so the result is stored (and
    written back) before anything else happens.
    """
    data = store.data
    oauth = data["claudeAiOauth"]
    refresh_token = oauth.get("refreshToken")
    if not refresh_token:
        raise SetupError(
            "credentials file has no refresh token; log in to Claude Code "
            "again on this machine"
        )
    log.info("access token expired; refreshing")
    body = json.dumps(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CLIENT_ID,
        }
    ).encode()
    last_error = None
    payload = None
    for url in TOKEN_URLS:
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
                payload = json.load(response)
            break
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimitError(
                    "token refresh rate-limited (HTTP 429)",
                    retry_after=parse_retry_after(e.headers.get("Retry-After")),
                )
            if 400 <= e.code < 500:
                raise SetupError(
                    "token refresh rejected (HTTP %d) — the login this "
                    "credentials file came from is no longer valid; log in "
                    "again (see README)" % e.code
                )
            last_error = TransientError(
                "token refresh failed at %s: HTTP %d" % (url, e.code)
            )
        except NETWORK_ERRORS as e:
            last_error = TransientError("token refresh failed at %s: %s" % (url, e))
    if payload is None:
        raise last_error
    apply_refresh(oauth, payload)
    store.store(data)
    log.info("token refreshed")
    return data


# ---------------------------------------------------------------------------
# Usage API
# ---------------------------------------------------------------------------

def fetch_usage(access_token):
    """GET the usage endpoint and return a Usage tuple."""
    request = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": "Bearer " + access_token,
            "anthropic-beta": OAUTH_BETA_HEADER,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise AuthError("usage request rejected: HTTP %d" % e.code)
        if e.code == 429:
            raise RateLimitError(
                "usage endpoint rate-limited (HTTP 429)",
                retry_after=parse_retry_after(e.headers.get("Retry-After")),
            )
        raise TransientError("usage request failed: HTTP %d" % e.code)
    except NETWORK_ERRORS as e:
        raise TransientError("usage request failed: %s" % e)
    try:
        return parse_usage(payload)
    except ValueError as e:
        raise TransientError(
            "could not understand the usage response (%s) — has the API "
            "changed? Check for a newer blinkt-my-limit." % e
        )


def _refresh_watching_for_races(store):
    """Refresh, but if it is rejected because another process (Claude
    Code, or a concurrently running check) already used our single-use
    refresh token and rewrote the file, treat it as transient — the
    next poll will pick up the fresh file."""
    try:
        return refresh_credentials(store)
    except SetupError:
        if store.file_changed():
            raise TransientError(
                "credentials changed on disk while refreshing "
                "(another process refreshed first) — will retry"
            )
        raise


def get_usage(credentials_path=None, store=None):
    """Load credentials, refresh if needed, and fetch current usage."""
    if store is None:
        store = CredentialStore(credentials_path or CREDENTIALS_FILE)
    data = store.load()
    oauth = data["claudeAiOauth"]
    if token_expired(oauth):
        data = _refresh_watching_for_races(store)
        oauth = data["claudeAiOauth"]
    try:
        return fetch_usage(oauth["accessToken"])
    except AuthError:
        # Token rejected despite not looking expired: refresh once, retry.
        data = _refresh_watching_for_races(store)
        try:
            return fetch_usage(data["claudeAiOauth"]["accessToken"])
        except AuthError:
            raise SetupError(
                "Anthropic rejected the token even after a refresh; "
                "log in to Claude Code again on this machine"
            )


# ---------------------------------------------------------------------------
# Displays
# ---------------------------------------------------------------------------

class BlinktDisplay:
    """Drives the real Blinkt! hardware."""

    def __init__(self):
        try:
            import blinkt
        except ImportError as e:
            raise SetupError(
                "the 'blinkt' library is not installed (%s). Run install.sh, "
                "or pass --console to run without the hardware." % e
            )
        self._blinkt = blinkt
        blinkt.set_clear_on_exit(True)  # LEDs turn off when we stop

    def show_bar(self, levels):
        for i, level in enumerate(levels):
            r, g, b = rgb_for_level(level)
            self._blinkt.set_pixel(i, r, g, b, BRIGHTNESS)
        self._blinkt.show()

    def show_attention(self):
        """Alternating dim orange: 'I cannot read your usage right now'."""
        for i in range(NUM_PIXELS):
            r, g, b = rgb_for_level(0.3) if i % 2 == 0 else (0, 0, 0)
            self._blinkt.set_pixel(i, r, g, b, BRIGHTNESS)
        self._blinkt.show()


class ConsoleDisplay:
    """ASCII stand-in for machines without a Blinkt (--console)."""

    BLOCKS = " ▏▎▍▌▋▊▉█"

    def _chars(self, levels):
        return "".join(
            self.BLOCKS[min(8, int(round(level * 8)))] for level in levels
        )

    def show_bar(self, levels):
        pct = sum(levels) / len(levels) * 100
        print("LEDs [%s] %3.0f%%" % (self._chars(levels), pct), flush=True)

    def show_attention(self):
        print("LEDs [%s] (cannot read usage)" % ("· " * (NUM_PIXELS // 2)),
              flush=True)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

class Poller:
    """One poll step at a time, so the retry logic is unit-testable."""

    def __init__(self):
        self.store = CredentialStore(CREDENTIALS_FILE)
        self.failures = 0
        self.have_bar = False
        self.last_logged = None
        # After a SetupError we stop calling the network until the
        # credentials file changes — retrying a rejected refresh token
        # would just hammer Anthropic's token endpoint with
        # invalid_grant errors.
        self.waiting_for_new_credentials = False
        self.blocked_mtime = None

    def poll(self, display):
        """Fetch usage once, update the display, return seconds to sleep."""
        if (self.waiting_for_new_credentials
                and credentials_mtime(CREDENTIALS_FILE) == self.blocked_mtime):
            log.debug("waiting for %s to change", CREDENTIALS_FILE)
            return next_delay(POLL_SECONDS, 0)
        self.waiting_for_new_credentials = False
        retry_after = None
        try:
            usage = get_usage(store=self.store)
        except SetupError as e:
            log.error("%s", e)
            log.error(
                "fix the credentials (see README), then I will notice "
                "the file change and resume by myself"
            )
            display.show_attention()
            self.have_bar = False
            self.failures = 0
            self.waiting_for_new_credentials = True
            self.blocked_mtime = credentials_mtime(CREDENTIALS_FILE)
        except TransientError as e:
            self.failures += 1
            retry_after = getattr(e, "retry_after", None)
            log.warning("%s (failure %d)", e, self.failures)
            if self.failures >= MAX_STALE_POLLS or not self.have_bar:
                display.show_attention()
                self.have_bar = False
        else:
            self.failures = 0
            levels = led_levels(usage.utilization)
            display.show_bar(levels)
            self.have_bar = True
            lit = round(sum(levels), 1)
            if self.last_logged != lit:
                self.last_logged = lit
                log.info(
                    "5-hour window at %.0f%% — %.1f of %d LEDs lit",
                    usage.utilization, lit, NUM_PIXELS,
                )
        return next_delay(POLL_SECONDS, self.failures, retry_after)

    def safe_poll(self, display):
        """poll(), but no exception ever kills the daemon — a crash-restart
        cycle right after a token rotation would lose the rotated token."""
        try:
            return self.poll(display)
        except Exception:
            log.exception("unexpected error (please report this)")
            try:
                display.show_attention()
            except Exception:
                pass
            return next_delay(POLL_SECONDS, MAX_STALE_POLLS)


def cmd_run(display):
    log.info(
        "watching the 5-hour limit for the Claude account in %s "
        "(poll every %.0fs, brightness %.2f)",
        CREDENTIALS_FILE, POLL_SECONDS, BRIGHTNESS,
    )
    poller = Poller()
    while True:
        time.sleep(poller.safe_poll(display))


def cmd_check():
    print("blinkt-my-limit %s — checking your setup\n" % __version__)
    print("Credentials file: %s" % CREDENTIALS_FILE)
    try:
        usage = get_usage()
    except SetupError as e:
        print("  PROBLEM: %s" % e)
        return 1
    except TransientError as e:
        print("  PROBLEM (may be temporary): %s" % e)
        return 1
    print("  OK: credentials work")
    lit = sum(led_levels(usage.utilization))
    print("\nYour 5-hour window is at %.0f%% — the Blinkt shows %.1f of %d LEDs."
          % (usage.utilization, lit, NUM_PIXELS))
    if usage.resets_at:
        print("It resets at %s." % format_reset_time(usage.resets_at))
    return 0


def cmd_demo(display):
    print("Sweeping the bar 0%% -> 100%% on %s..." % type(display).__name__)
    for pct in list(range(0, 101, 2)) + [100] * 20:
        display.show_bar(led_levels(pct))
        time.sleep(0.05)
    time.sleep(1)
    display.show_bar(led_levels(0))
    print("Done. If you saw an orange bar fill up, your Blinkt works!")
    return 0


def make_display(console):
    return ConsoleDisplay() if console else BlinktDisplay()


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="blinkt-my-limit",
        description="Show your Claude 5-hour usage limit on a Pimoroni Blinkt!",
    )
    parser.add_argument("command", nargs="?", default="run",
                        choices=["run", "check", "demo"],
                        help="run (default): poll forever; check: one-shot "
                             "diagnosis; demo: test the LEDs")
    parser.add_argument("--console", action="store_true",
                        help="print an ASCII bar instead of using the Blinkt")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if os.environ.get("BML_DEBUG") else logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stdout,
    )
    # Exit cleanly on systemd stop so blinkt's atexit hook clears the LEDs.
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))

    try:
        if args.command == "check":
            return cmd_check()
        display = make_display(args.console)
        if args.command == "demo":
            return cmd_demo(display)
        cmd_run(display)
        return 0
    except SetupError as e:
        log.error("%s", e)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
