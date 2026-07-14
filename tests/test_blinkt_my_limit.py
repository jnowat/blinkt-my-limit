"""Unit tests for the pure logic in blinkt_my_limit.

Run from the repo root with:  python3 -m unittest discover tests
No hardware, network, or third-party packages required.
"""

import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import blinkt_my_limit as bml


class TestLedLevels(unittest.TestCase):
    def test_zero_is_all_off(self):
        self.assertEqual(bml.led_levels(0), [0.0] * 8)

    def test_hundred_is_all_full(self):
        self.assertEqual(bml.led_levels(100), [1.0] * 8)

    def test_fifty_is_four_full(self):
        self.assertEqual(bml.led_levels(50), [1.0] * 4 + [0.0] * 4)

    def test_exact_led_boundary_lights_no_fraction(self):
        # 12.5% is exactly one LED; the second must stay off.
        self.assertEqual(bml.led_levels(12.5), [1.0] + [0.0] * 7)

    def test_half_of_first_led(self):
        levels = bml.led_levels(6.25)
        self.assertAlmostEqual(levels[0], 0.5)
        self.assertEqual(levels[1:], [0.0] * 7)

    def test_fraction_goes_to_next_led(self):
        # 30% = 2.4 LEDs: two full, third at 0.4.
        levels = bml.led_levels(30)
        self.assertEqual(levels[:2], [1.0, 1.0])
        self.assertAlmostEqual(levels[2], 0.4)
        self.assertEqual(levels[3:], [0.0] * 5)

    def test_clamps_above_hundred(self):
        self.assertEqual(bml.led_levels(250), [1.0] * 8)

    def test_clamps_below_zero(self):
        self.assertEqual(bml.led_levels(-5), [0.0] * 8)

    def test_near_hundred_does_not_overflow(self):
        levels = bml.led_levels(99.999)
        self.assertEqual(len(levels), 8)
        self.assertEqual(levels[:7], [1.0] * 7)
        self.assertGreater(levels[7], 0.9)

    def test_custom_count(self):
        self.assertEqual(bml.led_levels(50, count=4), [1.0, 1.0, 0.0, 0.0])


class TestRgbForLevel(unittest.TestCase):
    def test_zero_is_black(self):
        self.assertEqual(bml.rgb_for_level(0), (0, 0, 0))

    def test_full_is_full_orange(self):
        self.assertEqual(bml.rgb_for_level(1.0), bml.ORANGE)

    def test_half_scales_channels(self):
        r, g, b = bml.rgb_for_level(0.5)
        self.assertEqual(r, round(bml.ORANGE[0] * 0.5))
        self.assertEqual(g, round(bml.ORANGE[1] * 0.5))
        self.assertEqual(b, 0)

    def test_tiny_level_stays_visible(self):
        # A 1% sliver must not round to an unlit LED.
        r, _, _ = bml.rgb_for_level(0.01)
        self.assertGreaterEqual(r, round(bml.ORANGE[0] * bml.MIN_VISIBLE_LEVEL))

    def test_never_exceeds_full_orange(self):
        self.assertEqual(bml.rgb_for_level(5.0), bml.ORANGE)


class TestParseUsage(unittest.TestCase):
    def test_normal_response(self):
        usage = bml.parse_usage(
            {"five_hour": {"utilization": 34.5, "resets_at": "2026-07-14T12:00:00Z"}}
        )
        self.assertEqual(usage.utilization, 34.5)
        self.assertEqual(usage.resets_at, "2026-07-14T12:00:00Z")

    def test_integer_utilization(self):
        self.assertEqual(bml.parse_usage({"five_hour": {"utilization": 7}}).utilization, 7.0)

    def test_clamps_out_of_range(self):
        self.assertEqual(bml.parse_usage({"five_hour": {"utilization": 140}}).utilization, 100.0)
        self.assertEqual(bml.parse_usage({"five_hour": {"utilization": -3}}).utilization, 0.0)

    def test_missing_five_hour_raises(self):
        with self.assertRaises(ValueError):
            bml.parse_usage({"seven_day": {"utilization": 5}})

    def test_null_utilization_raises(self):
        with self.assertRaises(ValueError):
            bml.parse_usage({"five_hour": {"utilization": None}})

    def test_boolean_utilization_raises(self):
        with self.assertRaises(ValueError):
            bml.parse_usage({"five_hour": {"utilization": True}})

    def test_non_dict_payload_raises(self):
        with self.assertRaises(ValueError):
            bml.parse_usage(["not", "a", "dict"])

    def test_missing_resets_at_is_none(self):
        self.assertIsNone(bml.parse_usage({"five_hour": {"utilization": 1}}).resets_at)


class TestTokenExpired(unittest.TestCase):
    NOW_MS = 1_800_000_000_000

    def test_future_expiry_not_expired(self):
        oauth = {"expiresAt": self.NOW_MS + 3_600_000}
        self.assertFalse(bml.token_expired(oauth, now_ms=self.NOW_MS))

    def test_past_expiry_is_expired(self):
        oauth = {"expiresAt": self.NOW_MS - 1}
        self.assertTrue(bml.token_expired(oauth, now_ms=self.NOW_MS))

    def test_within_margin_counts_as_expired(self):
        oauth = {"expiresAt": self.NOW_MS + bml.EXPIRY_MARGIN_MS - 1}
        self.assertTrue(bml.token_expired(oauth, now_ms=self.NOW_MS))

    def test_missing_expiry_assumed_valid(self):
        self.assertFalse(bml.token_expired({}, now_ms=self.NOW_MS))

    def test_non_numeric_expiry_assumed_valid(self):
        self.assertFalse(bml.token_expired({"expiresAt": "soon"}, now_ms=self.NOW_MS))


class TestCredentialsFile(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = os.path.join(self.tmpdir.name, ".credentials.json")

    def write(self, content):
        with open(self.path, "w") as f:
            f.write(content)

    def test_load_valid_file(self):
        data = {"claudeAiOauth": {"accessToken": "tok", "refreshToken": "ref"}}
        self.write(json.dumps(data))
        self.assertEqual(bml.load_credentials(self.path), data)

    def test_missing_file_is_setup_error(self):
        with self.assertRaises(bml.SetupError):
            bml.load_credentials(os.path.join(self.tmpdir.name, "nope.json"))

    def test_garbage_json_is_setup_error(self):
        self.write("{not json")
        with self.assertRaises(bml.SetupError):
            bml.load_credentials(self.path)

    def test_wrong_shape_is_setup_error(self):
        self.write(json.dumps({"something": "else"}))
        with self.assertRaises(bml.SetupError):
            bml.load_credentials(self.path)

    def test_save_roundtrip_and_permissions(self):
        data = {"claudeAiOauth": {"accessToken": "tok"}}
        bml.save_credentials(self.path, data)
        with open(self.path) as f:
            self.assertEqual(json.load(f), data)
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_save_replaces_existing(self):
        self.write(json.dumps({"old": True}))
        bml.save_credentials(self.path, {"new": True})
        with open(self.path) as f:
            self.assertEqual(json.load(f), {"new": True})
        leftovers = [n for n in os.listdir(self.tmpdir.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class TestCredentialStore(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.path = os.path.join(self.tmpdir.name, ".credentials.json")
        self.store = bml.CredentialStore(self.path)

    def write(self, data, mtime_ns=None):
        with open(self.path, "w") as f:
            json.dump(data, f)
        if mtime_ns is not None:
            os.utime(self.path, ns=(mtime_ns, mtime_ns))

    def creds(self, token):
        return {"claudeAiOauth": {"accessToken": token, "refreshToken": "r"}}

    def test_load_caches_until_file_changes(self):
        self.write(self.creds("one"), mtime_ns=1_000)
        first = self.store.load()
        # File content silently changes but mtime does not: cached copy wins.
        self.write(self.creds("two"), mtime_ns=1_000)
        self.assertIs(self.store.load(), first)
        # mtime changes: reloaded.
        self.write(self.creds("three"), mtime_ns=2_000)
        self.assertEqual(
            self.store.load()["claudeAiOauth"]["accessToken"], "three")

    def test_store_persists_and_reload_sees_it(self):
        self.write(self.creds("old"))
        self.store.load()
        self.store.store(self.creds("rotated"))
        with open(self.path) as f:
            self.assertEqual(
                json.load(f)["claudeAiOauth"]["accessToken"], "rotated")
        self.assertFalse(self.store.save_pending)

    def test_failed_save_keeps_rotated_token_in_memory(self):
        self.write(self.creds("old"), mtime_ns=1_000)
        self.store.load()
        with mock.patch.object(bml, "save_credentials",
                               side_effect=OSError("disk full")):
            self.store.store(self.creds("rotated"))
        self.assertTrue(self.store.save_pending)
        # Disk still has the old token, but load() must serve the rotated
        # one — the old refresh token is already revoked server-side.
        self.assertEqual(
            self.store.load()["claudeAiOauth"]["accessToken"], "rotated")
        # And the retry has now written it to disk.
        self.assertFalse(self.store.save_pending)
        with open(self.path) as f:
            self.assertEqual(
                json.load(f)["claudeAiOauth"]["accessToken"], "rotated")

    def test_user_replacing_file_beats_pending_save(self):
        self.write(self.creds("old"), mtime_ns=1_000)
        self.store.load()
        with mock.patch.object(bml, "save_credentials",
                               side_effect=OSError("disk full")):
            self.store.store(self.creds("rotated"))
        # User logs in again: brand-new file with a different mtime.
        self.write(self.creds("fresh-login"), mtime_ns=9_000)
        self.assertEqual(
            self.store.load()["claudeAiOauth"]["accessToken"], "fresh-login")
        # The pending copy must NOT overwrite the user's new login.
        with open(self.path) as f:
            self.assertEqual(
                json.load(f)["claudeAiOauth"]["accessToken"], "fresh-login")


class TestApplyRefresh(unittest.TestCase):
    NOW_MS = 1_800_000_000_000

    def test_applies_new_tokens_and_expiry(self):
        oauth = {"accessToken": "old", "refreshToken": "old-r"}
        bml.apply_refresh(
            oauth,
            {"access_token": "new", "refresh_token": "new-r", "expires_in": 3600},
            now_ms=self.NOW_MS,
        )
        self.assertEqual(oauth["accessToken"], "new")
        self.assertEqual(oauth["refreshToken"], "new-r")
        self.assertEqual(oauth["expiresAt"], self.NOW_MS + 3_600_000)

    def test_keeps_old_refresh_token_when_absent(self):
        oauth = {"accessToken": "old", "refreshToken": "old-r"}
        bml.apply_refresh(oauth, {"access_token": "new"}, now_ms=self.NOW_MS)
        self.assertEqual(oauth["refreshToken"], "old-r")

    def test_missing_expires_in_defaults_to_eight_hours(self):
        # Some token responses omit expires_in; without a default we would
        # consider the new token instantly expired and refresh every poll.
        oauth = {"accessToken": "old"}
        bml.apply_refresh(oauth, {"access_token": "new"}, now_ms=self.NOW_MS)
        self.assertEqual(
            oauth["expiresAt"], self.NOW_MS + bml.DEFAULT_EXPIRES_IN * 1000
        )

    def test_missing_access_token_raises_transient(self):
        with self.assertRaises(bml.TransientError):
            bml.apply_refresh({}, {"refresh_token": "r"}, now_ms=self.NOW_MS)


class TestParseRetryAfter(unittest.TestCase):
    def test_numeric_seconds(self):
        self.assertEqual(bml.parse_retry_after("30"), 30.0)

    def test_missing_header(self):
        self.assertIsNone(bml.parse_retry_after(None))

    def test_http_date_form_unsupported(self):
        self.assertIsNone(bml.parse_retry_after("Wed, 15 Jul 2026 08:00:00 GMT"))

    def test_negative_rejected(self):
        self.assertIsNone(bml.parse_retry_after("-5"))


class TestNextDelay(unittest.TestCase):
    def test_no_failures_is_base(self):
        self.assertEqual(bml.next_delay(120, 0), 120)

    def test_linear_backoff(self):
        self.assertEqual(bml.next_delay(120, 3), 360)

    def test_backoff_caps_at_five_polls(self):
        self.assertEqual(bml.next_delay(60, 50), 300)

    def test_retry_after_wins_when_larger(self):
        self.assertEqual(bml.next_delay(120, 1, retry_after=600), 600)

    def test_hard_cap(self):
        self.assertEqual(bml.next_delay(600, 5, retry_after=5000),
                         bml.MAX_DELAY_SECONDS)


class TestFormatResetTime(unittest.TestCase):
    def test_iso_timestamp_renders(self):
        text = bml.format_reset_time("2026-03-02T11:00:00.521744+00:00")
        self.assertIn(":", text)
        self.assertNotIn("2026-03-02T", text)

    def test_garbage_passes_through(self):
        self.assertEqual(bml.format_reset_time("whenever"), "whenever")

    def test_none_does_not_crash(self):
        self.assertEqual(bml.format_reset_time(None), "None")


class TestCredentialsMtime(unittest.TestCase):
    def test_existing_file(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assertIsInstance(bml.credentials_mtime(f.name), int)

    def test_missing_file(self):
        self.assertIsNone(bml.credentials_mtime("/nonexistent/nope.json"))


class FakeDisplay:
    def __init__(self):
        self.calls = []

    def show_bar(self, levels):
        self.calls.append(("bar", levels))

    def show_attention(self):
        self.calls.append(("attention", None))


class TestPoller(unittest.TestCase):
    """The daemon's retry state machine, one poll step at a time."""

    def setUp(self):
        self.display = FakeDisplay()
        self.poller = bml.Poller()

    def test_success_shows_bar(self):
        with mock.patch.object(bml, "get_usage",
                               return_value=bml.Usage(50.0, None)):
            delay = self.poller.poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "bar")
        self.assertEqual(sum(self.display.calls[-1][1]), 4.0)
        self.assertEqual(delay, bml.POLL_SECONDS)

    def test_transient_error_keeps_last_bar(self):
        with mock.patch.object(bml, "get_usage",
                               return_value=bml.Usage(50.0, None)):
            self.poller.poll(self.display)
        with mock.patch.object(bml, "get_usage",
                               side_effect=bml.TransientError("net down")):
            self.poller.poll(self.display)
        # One bar from the success; no attention pattern yet.
        self.assertEqual([c[0] for c in self.display.calls], ["bar"])

    def test_repeated_transient_errors_show_attention(self):
        with mock.patch.object(bml, "get_usage",
                               return_value=bml.Usage(50.0, None)):
            self.poller.poll(self.display)
        with mock.patch.object(bml, "get_usage",
                               side_effect=bml.TransientError("net down")):
            for _ in range(bml.MAX_STALE_POLLS):
                delay = self.poller.poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "attention")
        # Backoff grew with the failures.
        self.assertGreater(delay, bml.POLL_SECONDS)

    def test_transient_error_without_prior_bar_shows_attention(self):
        with mock.patch.object(bml, "get_usage",
                               side_effect=bml.TransientError("net down")):
            self.poller.poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "attention")

    def test_rate_limit_retry_after_stretches_delay(self):
        error = bml.RateLimitError("429", retry_after=600)
        with mock.patch.object(bml, "get_usage", side_effect=error):
            delay = self.poller.poll(self.display)
        self.assertEqual(delay, 600)

    def test_setup_error_blocks_network_until_credentials_change(self):
        get_usage = mock.Mock(side_effect=bml.SetupError("no creds"))
        with mock.patch.object(bml, "get_usage", get_usage), \
             mock.patch.object(bml, "credentials_mtime", return_value=111):
            self.poller.poll(self.display)
            self.poller.poll(self.display)
            self.poller.poll(self.display)
        # Only the first poll hit the network; the rest waited.
        self.assertEqual(get_usage.call_count, 1)
        self.assertEqual(self.display.calls[-1][0], "attention")

    def test_safe_poll_survives_unexpected_exceptions(self):
        # A crash-restart cycle right after a token rotation would lose
        # the rotated token, so nothing may kill the loop.
        with mock.patch.object(bml, "get_usage",
                               side_effect=RuntimeError("boom")):
            delay = self.poller.safe_poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "attention")
        self.assertGreaterEqual(delay, bml.POLL_SECONDS)

    def test_setup_error_resumes_when_credentials_change(self):
        get_usage = mock.Mock(side_effect=bml.SetupError("no creds"))
        with mock.patch.object(bml, "get_usage", get_usage), \
             mock.patch.object(bml, "credentials_mtime", return_value=111):
            self.poller.poll(self.display)
        get_usage = mock.Mock(return_value=bml.Usage(25.0, None))
        with mock.patch.object(bml, "get_usage", get_usage), \
             mock.patch.object(bml, "credentials_mtime", return_value=222):
            self.poller.poll(self.display)
        self.assertEqual(get_usage.call_count, 1)
        self.assertEqual(self.display.calls[-1][0], "bar")


class TestConsoleDisplay(unittest.TestCase):
    def test_bar_characters_scale(self):
        display = bml.ConsoleDisplay()
        chars = display._chars([1.0, 0.5, 0.0])
        self.assertEqual(len(chars), 3)
        self.assertEqual(chars[0], "█")
        self.assertEqual(chars[2], " ")


if __name__ == "__main__":
    unittest.main()
