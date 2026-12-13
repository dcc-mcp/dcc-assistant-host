"""Offline lifecycle tests for safe Desktop reconnect without a host restart."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.desktop import DesktopSession, _DesktopRejected  # noqa: E402

IDENTITY = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
OLD_SESSION = "cf0b508d-ad21-421c-a18e-a0246809d609"
NEW_SESSION = "142aeb98-1234-4abc-8888-000000000001"


def base_snapshot(session, runs=None):
    return {
        "agent": {"id": "dcc-assistant"},
        "sessions": [
            {"id": OLD_SESSION, "agent_id": "dcc-assistant"},
            {"id": NEW_SESSION, "agent_id": "dcc-assistant"},
        ],
        "sessionId": session,
        "messages": [],
        "runs": runs or [],
        "after": 0,
        "composer": {"attachmentBytes": 4096, "imageBytes": 0, "skills": []},
    }


class AutomaticReconnectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.descriptor = self.home / "run" / "assistant-v1.json"
        self.descriptor.parent.mkdir(parents=True)
        self.environment = patch.dict(os.environ, CUEMESH_HOME=str(self.home))
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.write_descriptor(1234)
        self.host = DesktopSession(IDENTITY, "maya")
        self.clock = [1000.0]
        clock_patch = patch(
            "dcc_assistant_host.desktop.monotonic", side_effect=lambda: self.clock[0]
        )
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def write_descriptor(self, port, *, advance_mtime=False):
        previous = self.descriptor.stat().st_mtime_ns if self.descriptor.exists() else 0
        self.descriptor.write_text(
            json.dumps(
                {
                    "version": 1,
                    "endpoint": "http://127.0.0.1:{}/assistant/v1".format(port),
                }
            ),
            encoding="utf-8",
        )
        if advance_mtime:
            mtime = max(previous + 1_000_000, self.descriptor.stat().st_mtime_ns + 1_000_000)
            os.utime(str(self.descriptor), ns=(mtime, mtime))

    def connect(self, session=NEW_SESSION):
        empty = base_snapshot(None)
        responses = [
            {"grant": "a" * 64},
            empty,
            {"sessionId": session},
            base_snapshot(session),
        ]
        with patch.object(self.host, "_post", side_effect=responses):
            self.host.call({"type": "read"})
            self.host.call({"type": "createSession", "agentId": "dcc-assistant"})
            return self.host.call({"type": "read"})

    def test_descriptor_identity_changes_on_same_port(self):
        _, first = desktop.desktop_endpoint(with_identity=True)
        self.write_descriptor(1234, advance_mtime=True)
        _, second = desktop.desktop_endpoint(with_identity=True)
        self.assertNotEqual(first, second)

    def test_profile_defaults_are_refreshed_without_changing_session_or_rights(self):
        self.connect(session=OLD_SESSION)
        original = {
            "version": 1,
            "theme": "dark",
            "chatFont": "codex-sans",
            "reasoningDisplayMode": "minimal",
            "dictationLocale": "en-US",
        }
        changed = dict(original, theme="light", chatFont="crisp-medium", dictationLocale="zh-CN")
        for prefs, expected in (
            (dict(original, permissionMode="auto", private="hidden"), original),
            (changed, changed),
            (dict(changed, version=True), None),
            (dict(changed, theme="unknown"), None),
            (dict(changed, chatFont="custom"), None),
            (dict(changed, reasoningDisplayMode="private"), None),
            (dict(changed, dictationLocale=[]), None),
            (None, None),
        ):
            with self.subTest(prefs=prefs), patch.object(
                self.host, "_post", return_value=dict(base_snapshot(OLD_SESSION), preferences=prefs)
            ):
                view = self.host.call({"type": "read"})
                self.assertEqual(view.get("preferences"), expected)
                self.assertEqual(view["sessionId"], OLD_SESSION)
                self.assertNotIn("permissionMode", view)
                self.assertNotIn("dictation", view)

    def test_generation_change_rebootstraps_and_marks_old_session(self):
        self.connect(session=OLD_SESSION)
        self.host._workspace = {"supported": True, "selected": {"id": NEW_SESSION, "label": "x"}}
        self.host._dictation = {"supported": True, "languages": ["zh-CN", "en-US"]}
        old_grant = self.host._grant
        self.write_descriptor(1234, advance_mtime=True)
        responses = [
            {"grant": "b" * 64},
            base_snapshot(None),
        ]
        with patch.object(self.host, "_post", side_effect=responses) as post:
            view = self.host.call({"type": "read"})
        operations = [call[0][0] for call in post.call_args_list]
        self.assertEqual(operations[:2], ["bootstrap", "getSnapshot"])
        self.assertNotEqual(self.host._grant, old_grant)
        self.assertIsNone(self.host._workspace)
        self.assertIsNone(self.host._dictation)
        self.assertIsNone(self.host._session_id)
        self.assertTrue(view["reconnected"])
        self.assertEqual(view["previousSessionId"], OLD_SESSION)
        self.assertFalse(view["canSend"])

    def test_same_descriptor_keeps_existing_grant(self):
        self.connect()
        grant = self.host._grant
        with patch.object(self.host, "_post", return_value=base_snapshot(NEW_SESSION)) as post:
            self.host.call({"type": "read"})
        self.assertEqual(self.host._grant, grant)
        self.assertEqual([call[0][0] for call in post.call_args_list], ["getSnapshot"])

    def test_unauthorized_read_renegotiates_with_rate_limit(self):
        self.connect()
        with patch.object(self.host, "_post", side_effect=_DesktopRejected(401)):
            with self.assertRaises(_DesktopRejected):
                self.host.call({"type": "read"})
        self.assertIsNone(self.host._grant)
        self.clock[0] += 3
        responses = [
            {"grant": "c" * 64},
            base_snapshot(NEW_SESSION),
        ]
        with patch.object(
            self.host,
            "_post",
            side_effect=responses,
        ):
            view = self.host.call({"type": "read"})
        self.assertTrue(view["connected"])
        self.assertEqual(self.host._grant, "c" * 64)
        with patch.object(self.host, "_refresh_endpoint", side_effect=_DesktopRejected(403)):
            with self.assertRaises(_DesktopRejected):
                self.host.call({"type": "send", "sessionId": NEW_SESSION, "text": "denied"})
        self.clock[0] += 0.5
        self.host._next_connect = self.clock[0] + 60
        with patch.object(self.host, "_connect") as connect:
            with patch.object(self.host, "_post", return_value=base_snapshot(NEW_SESSION)) as post:
                self.host.call({"type": "read"})
        self.assertIsNone(self.host._grant)
        connect.assert_called_once_with()
        self.assertEqual([call[0][0] for call in post.call_args_list], ["getSnapshot"])

    def test_write_after_generation_change_is_never_replayed(self):
        self.connect()
        self.write_descriptor(1234, advance_mtime=True)
        with patch.object(self.host, "_post", side_effect=AssertionError("write replayed")) as post:
            with self.assertRaisesRegex(RuntimeError, "disconnected"):
                self.host.call({"type": "send", "sessionId": NEW_SESSION, "text": "do not replay"})
        self.assertEqual([call[0][0] for call in post.call_args_list], [])
        self.assertIsNone(self.host._grant)

    def test_invalid_grant_does_not_block_rebootstrap_after_broker_switch(self):
        # First bootstrap succeeds but issues an unusable grant.
        with patch.object(self.host, "_post", return_value={"grant": "not-a-grant"}):
            with self.assertRaisesRegex(RuntimeError, "valid Assistant grant"):
                self.host.call({"type": "read"})
        self.assertIsNone(self.host._grant)
        self.assertFalse(self.host._requested)
        # Switch to a new broker generation and recover within the cooldown.
        self.write_descriptor(1235, advance_mtime=True)
        responses = [{"grant": "f" * 64}, base_snapshot(NEW_SESSION)]
        with patch.object(self.host, "_post", side_effect=responses) as post:
            view = self.host.call({"type": "read"})
        self.assertTrue(view["connected"])
        self.assertEqual(self.host._grant, "f" * 64)
        self.assertEqual(
            [call[0][0] for call in post.call_args_list][:2], ["bootstrap", "getSnapshot"]
        )

    def test_invalid_grant_is_retryable_on_the_same_endpoint(self):
        with patch.object(self.host, "_post", return_value={"grant": "bad"}):
            with self.assertRaises(RuntimeError):
                self.host.call({"type": "read"})
        self.assertFalse(self.host._requested)
        self.clock[0] += 3
        responses = [{"grant": "a" * 64}, base_snapshot(NEW_SESSION)]
        with patch.object(self.host, "_post", side_effect=responses):
            view = self.host.call({"type": "read"})
        self.assertTrue(view["connected"])
        self.assertEqual(self.host._grant, "a" * 64)

    def test_connection_error_falls_back_to_next_read_reconnect(self):
        self.connect()
        with patch.object(self.host, "_post", side_effect=ConnectionRefusedError()):
            with patch("dcc_assistant_host.desktop._start_packaged_service"):
                with self.assertRaises(ConnectionRefusedError):
                    self.host.call({"type": "read"})
        self.assertIsNone(self.host._grant)
        self.clock[0] += 3
        responses = [
            {"grant": "d" * 64},
            base_snapshot(NEW_SESSION),
        ]
        with patch.object(self.host, "_post", side_effect=responses):
            view = self.host.call({"type": "read"})
        self.assertTrue(view["connected"])
        self.assertEqual(self.host._grant, "d" * 64)

    def test_close_clears_reconnect_state(self):
        self.connect()
        self.host._reconnected = {"previousSessionId": OLD_SESSION}
        with patch.object(self.host, "_post", return_value={}):
            self.host.close()
        self.assertIsNone(self.host._grant)
        self.assertIsNone(self.host._reconnected)


class PatchedEndpointCompatibilityTests(unittest.TestCase):
    def test_endpoints_returning_a_plain_port_keep_working(self):
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=4321):
            host = DesktopSession(IDENTITY, "maya")
            responses = [
                {"grant": "e" * 64},
                base_snapshot(None),
            ]
            with patch.object(host, "_post", side_effect=responses):
                view = host.call({"type": "read"})
            self.assertEqual(host._port, 4321)
            self.assertTrue(view["connected"])
