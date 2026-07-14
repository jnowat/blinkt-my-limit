"""Integration tests: the daemon against a local fake of Anthropic's API.

Exercises the full poll loop — credentials file, token refresh with
single-use rotation, the usage endpoint, and the failure modes that
matter on an unattended Pi. Localhost only: no hardware, no internet.

Run from the repo root with:  python3 -m unittest discover tests
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import blinkt_my_limit as bml

USAGE_BODY = {
    "five_hour": {"utilization": 43.7,
                  "resets_at": "2026-07-14T12:00:00.521744+00:00"},
    "seven_day": {"utilization": 12.0, "resets_at": None},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False},
}


class FakeAnthropic(BaseHTTPRequestHandler):
    """Fake token + usage endpoints with single-use refresh rotation."""

    state = None  # set per test

    def log_message(self, *args):
        pass

    def _json(self, code, obj, headers=()):
        body = json.dumps(obj).encode()
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        state = self.state
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        state["refresh_calls"] += 1
        hook = state.get("on_refresh")
        if hook:
            hook()
        if request["refresh_token"] in state["used_refresh_tokens"]:
            self._json(400, {"error": "invalid_grant"})
            return
        assert request["grant_type"] == "refresh_token"
        assert request["client_id"] == bml.CLIENT_ID
        state["used_refresh_tokens"].append(request["refresh_token"])
        token = "sk-ant-oat01-new-%d" % state["refresh_calls"]
        state["valid_token"] = token
        # Deliberately no expires_in: exercises the 8-hour default.
        self._json(200, {"access_token": token,
                         "refresh_token": "sk-ant-ort01-rotated-%d" % state["refresh_calls"],
                         "token_type": "Bearer"})

    def do_GET(self):
        state = self.state
        state["usage_calls"] += 1
        mode = state.get("mode", "normal")
        if mode == "ratelimit":
            state["mode"] = "normal"
            self._json(429, {"error": "rate_limited"}, [("Retry-After", "300")])
            return
        if mode == "garbage-bytes":
            body = b"\xff\xfe not json at all \xff"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if mode == "truncated":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b'{"five_hour"')
            return  # connection closes with 988 bytes missing
        token = self.headers["Authorization"].removeprefix("Bearer ")
        if token != state["valid_token"]:
            self._json(401, {"error": "unauthorized"})
            return
        self._json(200, USAGE_BODY)


class FakeDisplay:
    def __init__(self):
        self.calls = []

    def show_bar(self, levels):
        self.calls.append(("bar", levels))

    def show_attention(self):
        self.calls.append(("attention", None))


class IntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1"
        cls.server = HTTPServer(("127.0.0.1", 0), FakeAnthropic)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.state = {"refresh_calls": 0, "usage_calls": 0,
                      "valid_token": None, "used_refresh_tokens": [],
                      "mode": "normal"}
        FakeAnthropic.state = self.state
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.creds_path = os.path.join(self.tmpdir.name, ".credentials.json")

        patches = [
            mock.patch.object(bml, "USAGE_URL", self.base + "/api/oauth/usage"),
            mock.patch.object(bml, "TOKEN_URLS", (self.base + "/v1/oauth/token",)),
            mock.patch.object(bml, "CREDENTIALS_FILE", self.creds_path),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.display = FakeDisplay()

    def write_credentials(self, access="sk-ant-oat01-EXPIRED",
                          refresh="sk-ant-ort01-original", expired=True):
        expires = int(time.time() * 1000) + (-1000 if expired else 3_600_000)
        with open(self.creds_path, "w") as f:
            json.dump({"claudeAiOauth": {
                "accessToken": access,
                "refreshToken": refresh,
                "expiresAt": expires,
                "scopes": ["user:inference", "user:profile"],
                "subscriptionType": "max",
            }}, f)
        if not expired:
            self.state["valid_token"] = access

    def saved_oauth(self):
        with open(self.creds_path) as f:
            return json.load(f)["claudeAiOauth"]

    def test_expired_token_refresh_rotation_bar_and_backoff(self):
        self.write_credentials(expired=True)
        poller = bml.Poller()

        # Poll 1: refresh (rotating), then a 43.7% bar = 3.5 LEDs.
        delay = poller.poll(self.display)
        self.assertEqual(self.state["refresh_calls"], 1)
        self.assertEqual(self.display.calls[-1][0], "bar")
        self.assertAlmostEqual(sum(self.display.calls[-1][1]), 3.496)
        self.assertEqual(delay, bml.POLL_SECONDS)

        saved = self.saved_oauth()
        self.assertEqual(saved["accessToken"], "sk-ant-oat01-new-1")
        self.assertEqual(saved["refreshToken"], "sk-ant-ort01-rotated-1")
        self.assertGreater(saved["expiresAt"],
                           time.time() * 1000 + 7 * 3600 * 1000)
        self.assertEqual(saved["subscriptionType"], "max")  # untouched
        self.assertEqual(os.stat(self.creds_path).st_mode & 0o777, 0o600)

        # Poll 2: token cached and fresh — no second refresh.
        poller.poll(self.display)
        self.assertEqual(self.state["refresh_calls"], 1)

        # Poll 3: 429 with Retry-After stretches the delay, bar kept.
        self.state["mode"] = "ratelimit"
        delay = poller.poll(self.display)
        self.assertEqual(delay, 300.0)
        self.assertEqual(self.display.calls[-1][0], "bar")  # no new frame

        # Poll 4: back to normal.
        self.assertEqual(poller.poll(self.display), bml.POLL_SECONDS)

    def test_check_command(self):
        self.write_credentials(expired=True)
        self.assertEqual(bml.cmd_check(), 0)

    def test_garbage_bytes_are_transient_not_fatal(self):
        self.write_credentials(access="good", expired=False)
        poller = bml.Poller()
        self.state["mode"] = "garbage-bytes"
        delay = poller.poll(self.display)  # must not raise
        self.assertEqual(poller.failures, 1)
        self.assertEqual(delay, bml.POLL_SECONDS)  # failures=1 -> base

    def test_truncated_response_is_transient_not_fatal(self):
        self.write_credentials(access="good", expired=False)
        poller = bml.Poller()
        self.state["mode"] = "truncated"
        poller.poll(self.display)  # http.client.IncompleteRead inside
        self.assertEqual(poller.failures, 1)

    def test_disk_failure_after_rotation_does_not_lose_login(self):
        self.write_credentials(expired=True)
        poller = bml.Poller()

        # The rotation succeeds server-side but the save fails.
        with mock.patch.object(bml, "save_credentials",
                               side_effect=OSError("No space left on device")):
            poller.poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "bar")
        self.assertEqual(self.saved_oauth()["refreshToken"],
                         "sk-ant-ort01-original")  # disk is stale

        # Next poll: disk is writable again. The in-memory rotated token
        # is used (the old one is revoked!) and finally hits the disk.
        poller.poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "bar")
        self.assertEqual(self.state["refresh_calls"], 1)  # no re-refresh
        self.assertEqual(self.saved_oauth()["refreshToken"],
                         "sk-ant-ort01-rotated-1")

    def test_losing_refresh_race_is_transient_and_recovers(self):
        self.write_credentials(expired=True)
        poller = bml.Poller()

        # Another process (e.g. Claude Code) wins the refresh race: by the
        # time our POST lands, the token is used and the file was rewritten.
        def other_process_won():
            if self.state["refresh_calls"] == 1:
                self.state["used_refresh_tokens"].append("sk-ant-ort01-original")
                self.state["valid_token"] = "sk-ant-oat01-theirs"
                with open(self.creds_path, "w") as f:
                    json.dump({"claudeAiOauth": {
                        "accessToken": "sk-ant-oat01-theirs",
                        "refreshToken": "sk-ant-ort01-theirs",
                        "expiresAt": int(time.time() * 1000) + 3_600_000,
                    }}, f)

        self.state["on_refresh"] = other_process_won
        poller.poll(self.display)
        # Not a SetupError: the poller is NOT stuck waiting for the user.
        self.assertFalse(poller.waiting_for_new_credentials)
        self.assertEqual(poller.failures, 1)

        # Next poll picks up the other process's fresh file and works.
        poller.poll(self.display)
        self.assertEqual(self.display.calls[-1][0], "bar")


if __name__ == "__main__":
    unittest.main()
