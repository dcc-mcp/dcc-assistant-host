"""Offline contracts for constrained local dictation pass-through."""

import http.client
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.desktop import DesktopSession  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402

IDENTITY = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
SESSION = "cf0b508d-ad21-421c-a18e-a0246809d609"
RECORDING = "9a5f2b3c-4d1e-4f80-9a2b-6c7d8e9f0a1b"
CAPABILITY = {"supported": True, "languages": ["zh-CN", "en-US"]}


def snapshot(runs=None, dictation=True):
    result = {
        "agent": {"id": "dcc-assistant"},
        "sessions": [{"id": SESSION, "agent_id": "dcc-assistant"}],
        "sessionId": SESSION,
        "messages": [],
        "runs": runs or [],
        "after": 0,
        "composer": {"attachmentBytes": 4096, "imageBytes": 0, "skills": []},
    }
    if dictation:
        result["dictation"] = CAPABILITY
    return result


class DictationSessionTests(unittest.TestCase):
    def setUp(self):
        self.host = DesktopSession(IDENTITY, "maya")
        self.endpoint = patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234)
        self.endpoint.start()
        self.addCleanup(self.endpoint.stop)

    def connect(self, *, dictation=True):
        empty = snapshot(dictation=dictation)
        empty["sessionId"] = None
        with patch.object(
            self.host,
            "_post",
            side_effect=[
                {"grant": "a" * 64},
                empty,
                {"sessionId": SESSION},
                snapshot(dictation=dictation),
            ],
        ):
            self.host.call({"type": "read"})
            self.host.call({"type": "createSession", "agentId": "dcc-assistant"})
            view = self.host.call({"type": "read"})
        return view

    def intent(self, action, **fields):
        result = {
            "type": "dictation",
            "action": action,
            "sessionId": SESSION,
            "recordingId": RECORDING,
        }
        result.update(fields)
        return result

    def test_capability_accepts_the_supported_installed_languages(self):
        view = self.connect()
        self.assertEqual(view["dictation"], CAPABILITY)

    def test_disabled_capability_is_not_projected(self):
        view = self.connect(dictation=False)
        self.assertNotIn("dictation", view)

    def test_single_installed_language_and_malformed_receipts(self):
        capability = {"supported": True, "languages": ["zh-CN"]}
        self.assertEqual(desktop._dictation_capability(capability), capability)
        for languages in ([], ["de-DE"], [{}], ["zh-CN", "zh-CN"]):
            self.assertIsNone(
                desktop._dictation_capability({"supported": True, "languages": languages})
            )
        row = {"recordingId": RECORDING, "state": "ended", "text": "你好", "partial": ""}
        self.assertEqual(desktop._dictation(row, (IDENTITY, SESSION), RECORDING)["text"], "你好")
        for bad in (
            {"sessionId": "different"},
            {"instanceId": "different"},
            {"partial": 3},
            {"text": None},
            {"state": []},
            {"text": "🧊" * 4200},
        ):
            self.assertIsNone(desktop._dictation(dict(row, **bad), (IDENTITY, SESSION), RECORDING))

    def test_start_read_finish_round_trip_and_projection(self):
        self.connect()
        responses = [
            {
                "instanceId": IDENTITY,
                "sessionId": SESSION,
                "recordingId": RECORDING,
                "state": "starting",
                "text": "",
                "partial": "",
            },
            {
                "instanceId": IDENTITY,
                "sessionId": SESSION,
                "recordingId": RECORDING,
                "state": "listening",
                "text": "你好",
                "partial": "你好",
            },
            {
                "instanceId": IDENTITY,
                "sessionId": SESSION,
                "recordingId": RECORDING,
                "state": "ended",
                "text": "你好世界",
                "partial": "",
            },
        ]
        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(self.host, "_post", side_effect=responses) as post:
                started = self.host.call(self.intent("start", language="zh-CN"))
                read = self.host.call(self.intent("read"))
                ended = self.host.call(self.intent("finish"))
        self.assertEqual(
            post.call_args_list[0][0],
            (
                "dictation",
                {
                    "action": "start",
                    "sessionId": SESSION,
                    "recordingId": RECORDING,
                    "language": "zh-CN",
                },
            ),
        )
        self.assertEqual(post.call_args_list[0][1], {"timeout": 60})
        self.assertEqual(started["state"], "starting")
        self.assertEqual(read["text"], "你好")
        self.assertNotIn("secret", read)
        self.assertEqual(ended["state"], "ended")
        self.assertEqual(ended["text"], "你好世界")
        self.assertIsNone(self.host._dictation_recording)

    def test_requires_exact_v4_recording_and_action_fields(self):
        view = self.connect()
        self.assertIn("dictation", view)
        invalid = [
            self.intent("read", recordingId="9a5f2b3c-4d1e-1f80-9a2b-6c7d8e9f0a1b"),
            self.intent("read", recordingId=RECORDING.upper()),
            self.intent("read", recordingId="not-a-uuid"),
            self.intent("start"),
            self.intent("read", language="zh-CN"),
            self.intent("start", language="fr-FR"),
            self.intent("read", path="C:/"),
        ]
        for intent in invalid:
            with self.subTest(intent=intent):
                with patch.object(self.host, "_post") as post:
                    with self.assertRaises((ValueError, RuntimeError)):
                        self.host.call(intent)
                post.assert_not_called()

    def test_rejects_unsupported_invalid_state_and_wrong_binding(self):
        self.connect()
        self.host._dictation = None
        with patch.object(self.host, "_post") as post:
            with self.assertRaises(RuntimeError):
                self.host.call(self.intent("start", language="zh-CN"))
            post.assert_not_called()
        self.host._dictation = CAPABILITY
        self.host._dictation_recording = RECORDING
        self.host._dictation_session = SESSION
        bad_response = {
            "instanceId": IDENTITY,
            "sessionId": SESSION,
            "recordingId": RECORDING,
            "state": "listening",
            "text": "x" * 9000,
            "partial": "",
        }
        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(self.host, "_post", return_value=bad_response):
                with self.assertRaisesRegex(RuntimeError, "Unexpected dictation response"):
                    self.host.call(self.intent("read"))
        # A rejected receipt must not drop the cancel binding: the broker may
        # still have a live recording that close/session-switch must release.
        self.assertEqual(self.host._dictation_recording, RECORDING)
        self.assertEqual(self.host._dictation_session, SESSION)
        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(
                self.host,
                "_post",
                return_value={
                    "instanceId": IDENTITY,
                    "sessionId": SESSION,
                    "recordingId": RECORDING,
                    "state": "unknown",
                    "text": "",
                    "partial": "",
                },
            ):
                with self.assertRaises(RuntimeError):
                    self.host.call(self.intent("read"))
        self.assertEqual(self.host._dictation_recording, RECORDING)
        self.assertEqual(self.host._dictation_session, SESSION)

    def test_busy_session_and_recording_change_are_refused(self):
        self.connect()
        self.host._active_run = {"sessionId": SESSION, "runKey": "run", "status": "running"}
        with patch.object(self.host, "_post") as post:
            with self.assertRaises(RuntimeError):
                self.host.call(self.intent("start", language="zh-CN"))
            post.assert_not_called()
        self.host._active_run = None
        with patch.object(self.host, "_post") as post:
            with self.assertRaises(RuntimeError):
                self.host.call(self.intent("read", recordingId=RECORDING))
            post.assert_not_called()

    def test_missing_agent_cancels_dictation_before_dropping_the_grant(self):
        self.connect()
        self.host._dictation_recording = RECORDING
        self.host._dictation_session = SESSION
        cancelled = []

        def post(operation, payload, timeout=10):
            if operation == "getSnapshot":
                return {**snapshot(), "agent": None}
            self.assertEqual(operation, "dictation")
            self.assertIsNotNone(self.host._grant)
            cancelled.append(payload)
            return {}

        with patch.object(self.host, "_post", side_effect=post):
            with self.assertRaisesRegex(RuntimeError, "identify"):
                self.host.call({"type": "read"})
        self.assertEqual(
            cancelled, [{"sessionId": SESSION, "recordingId": RECORDING, "action": "cancel"}]
        )
        self.assertIsNone(self.host._grant)
        self.assertIsNone(self.host._dictation_recording)
        self.assertGreater(self.host._next_connect, 0)

    def test_missing_agent_survives_dictation_cancel_http_error(self):
        self.connect()
        self.host._dictation_recording = RECORDING
        self.host._dictation_session = SESSION

        def post(operation, payload, timeout=10):
            if operation == "getSnapshot":
                return {**snapshot(), "agent": None}
            self.assertEqual(operation, "dictation")
            raise http.client.IncompleteRead(b"")

        with patch.object(self.host, "_post", side_effect=post):
            with self.assertRaisesRegex(RuntimeError, "identify"):
                self.host.call({"type": "read"})
        self.assertIsNone(self.host._grant)
        self.assertIsNone(self.host._session_id)
        self.assertIsNone(self.host._dictation_recording)
        self.assertGreater(self.host._next_connect, 0)

    def test_close_survives_dictation_cancel_http_error(self):
        self.connect()
        self.host._dictation_recording = RECORDING

        def post(operation, payload, timeout=10):
            raise http.client.BadStatusLine("bad")

        with patch.object(self.host, "_post", side_effect=post):
            self.host.close()
        self.assertIsNone(self.host._grant)
        self.assertIsNone(self.host._session_id)
        self.assertIsNone(self.host._dictation_recording)

    def test_disconnect_releases_recording_before_revoke(self):
        self.connect()
        self.host._dictation_recording = RECORDING
        calls = []

        def post(operation, payload, timeout=10):
            calls.append(operation)
            return {}

        with patch.object(self.host, "_post", side_effect=post):
            self.host.close()
        self.assertEqual(calls, ["dictation", "revoke"])
        self.assertIsNone(self.host._dictation_recording)

    def test_session_switch_cancels_recording_on_its_original_session(self):
        self.connect()
        self.host._dictation_recording = RECORDING
        self.host._dictation_session = SESSION
        other_session = "142aeb98-1234-4abc-8888-000000000001"
        calls = []

        def post(operation, payload, timeout=10):
            calls.append((operation, payload))
            if operation == "create":
                return {"sessionId": other_session}
            return {}

        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(self.host, "_post", side_effect=post):
                self.host.call({"type": "createSession", "agentId": "dcc-assistant"})
        cancels = [p for op, p in calls if op == "dictation"]
        self.assertEqual(
            cancels,
            [{"sessionId": SESSION, "recordingId": RECORDING, "action": "cancel"}],
        )
        self.assertEqual(self.host._session_id, other_session)
        self.assertIsNone(self.host._dictation_recording)
        self.assertIsNone(self.host._dictation_session)

    def test_open_session_also_cancels_original_recording(self):
        self.connect()
        self.host._dictation_recording = RECORDING
        self.host._dictation_session = SESSION
        other_session = "142aeb98-1234-4abc-8888-000000000001"
        calls = []

        def post(operation, payload, timeout=10):
            calls.append((operation, payload))
            return {}

        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(self.host, "_post", side_effect=post):
                self.host.call({"type": "openSession", "sessionId": other_session})
        cancels = [p for op, p in calls if op == "dictation"]
        self.assertEqual(cancels[0]["sessionId"], SESSION)
        self.assertEqual(self.host._session_id, other_session)

    def test_start_binds_recording_to_session_for_later_cancel(self):
        self.connect()
        started = {
            "instanceId": IDENTITY,
            "sessionId": SESSION,
            "recordingId": RECORDING,
            "state": "starting",
            "text": "",
            "partial": "",
        }
        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(self.host, "_post", return_value=started):
                self.host.call(self.intent("start", language="zh-CN"))
        self.assertEqual(self.host._dictation_session, SESSION)

    def test_start_transport_failure_cancels_the_bound_recording(self):
        self.connect()
        calls = []

        def post(operation, payload, timeout=10):
            calls.append((operation, payload))
            if payload.get("action") == "start":
                raise TimeoutError("start timed out")
            return {}

        with patch.object(self.host, "_post", side_effect=post):
            with self.assertRaises(TimeoutError):
                self.host.call(self.intent("start", language="zh-CN"))
        self.assertEqual(
            [(operation, payload["action"]) for operation, payload in calls],
            [("dictation", "start"), ("dictation", "cancel")],
        )
        self.assertEqual(calls[1][1]["recordingId"], RECORDING)
        self.assertEqual(calls[1][1]["sessionId"], SESSION)
        self.assertIsNone(self.host._dictation_recording)

    def test_start_rejection_clears_the_bound_recording(self):
        self.connect()
        calls = []

        def post(operation, payload, timeout=10):
            calls.append((operation, payload))
            raise desktop._DesktopRejected(409)

        with patch.object(self.host, "_post", side_effect=post):
            with self.assertRaises(desktop._DesktopRejected):
                self.host.call(self.intent("start", language="zh-CN"))
        self.assertEqual([payload["action"] for _, payload in calls], ["start"])
        self.assertIsNone(self.host._dictation_recording)
        self.assertIsNone(self.host._dictation_session)

    def test_cancel_transport_failure_still_revokes_on_close(self):
        self.connect()
        self.host._dictation_recording = RECORDING
        self.host._dictation_session = SESSION
        calls = []

        def post(operation, payload, timeout=10):
            calls.append(operation)
            if operation == "dictation":
                raise OSError("transport down")
            return {}

        with patch.object(self.host, "_post", side_effect=post):
            self.host.close()
        self.assertEqual(calls, ["dictation", "revoke"])
        self.assertIsNone(self.host._dictation_recording)


class DictationBridgeTests(unittest.TestCase):
    def setUp(self):
        identity = IDENTITY
        self.context = SimpleNamespace(dcc="maya", instance_id=identity)
        self.transport = Mock()
        self.view = Mock(current_url="", is_loading=False)
        self.bridge = WebBridge(
            self.view, "", identity, self.transport, lambda: self.context, "maya"
        )
        self.addCleanup(self.bridge.close)
        self.bridge.install()
        self.nonce = self.bridge._nonce
        self.assertTrue(self.bridge.ready(self.nonce))

    def test_bootstrap_exposes_only_explicit_dictation_and_validates_intent(self):
        script = self.bridge.bootstrap_script()
        self.assertIn("const dictation = async intent", script)
        self.assertIn("dictation,", script)
        self.assertIn("action !== 'start' && action !== 'read' && action !== 'finish'", script)
        self.assertIn(
            "/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/",
            script,
        )
        self.assertNotIn("dispatch: dictation", script)
        valid = {
            "type": "dictation",
            "action": "read",
            "sessionId": SESSION,
            "recordingId": RECORDING,
        }
        self.assertTrue(self.bridge.submit(valid, self.nonce))
        self.assertIsNone(self.bridge.submit(dict(valid, action="click"), self.nonce))
        self.assertIsNone(self.bridge.submit(dict(valid, language="zh-CN"), self.nonce))
        self.assertIsNone(self.bridge.submit(dict(valid, recordingId="BAD"), self.nonce))

    def test_dictation_is_not_a_superseded_read_ticket(self):
        intent = {
            "type": "dictation",
            "action": "read",
            "sessionId": SESSION,
            "recordingId": RECORDING,
        }
        # Use one clock throughout. Runner uptime is unrelated to ticket age.
        with patch("dcc_assistant_host.web_bridge.monotonic", return_value=10.0) as clock:
            tickets = [self.bridge.submit(intent, self.nonce) for _ in range(4)]
            for ticket in tickets:
                self.bridge._requests[ticket].result(timeout=2)
            clock.return_value = 14.0  # Supersedes reads, not dictation results.
            self.assertIsNone(self.bridge.submit({"type": "read"}, self.nonce))
            self.assertIsNone(self.bridge.submit(intent, self.nonce))
            self.assertEqual(set(self.bridge._requests), set(tickets))
            clock.return_value = 75.0  # Collection deadline has now elapsed.
            self.assertTrue(self.bridge.submit({"type": "read"}, self.nonce))
            self.assertTrue(set(tickets).isdisjoint(self.bridge._requests))
