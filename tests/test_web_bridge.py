"""Exercise the document gate without loading Maya or a native WebView."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host.context import UnconfirmedHandoff  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402


class TestDocumentGate(unittest.TestCase):
    def test_empty_native_url_requires_the_challenge_and_rejects_old_documents(self):
        context = Mock()
        context.return_value = SimpleNamespace(
            dcc="maya", instance_id="bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        )
        view = Mock(current_url="", is_loading=False)
        transport = Mock()
        url = "https://auroraview.localhost/index.html"
        bridge = WebBridge(
            view, url, "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", transport, context, "maya"
        )
        self.addCleanup(bridge.close)
        bridge.install()

        nonce = bridge._nonce
        script = view.eval_js.call_args[0][0]
        self.assertLess(script.index("window.location.href"), script.index(nonce))
        self.assertIsNone(bridge.submit({"type": "read"}, nonce))
        self.assertFalse(bridge.ready("0" * 64))
        self.assertTrue(bridge.ready(nonce))

        bridge._reset()
        self.assertFalse(bridge.ready(nonce))
        view.current_url = "https://elsewhere.invalid/index.html"
        view.eval_js.reset_mock()
        bridge.bootstrap()
        view.eval_js.assert_not_called()
        self.assertFalse(bridge.ready(bridge._nonce))
        transport.call.assert_not_called()

    def test_unconfirmed_handoff_is_a_distinct_sanitized_outcome(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        context = Mock(return_value=SimpleNamespace(dcc="maya", instance_id=identity))
        view = Mock(current_url="", is_loading=False)
        transport = Mock()
        bridge = WebBridge(view, "", identity, transport, context, "maya")
        self.addCleanup(bridge.close)
        bridge.install()
        nonce = bridge._nonce
        self.assertTrue(bridge.ready(nonce))

        transport.call.side_effect = UnconfirmedHandoff("internal detail must not leak")
        ticket = bridge.submit({"type": "send", "sessionId": "s", "text": "hi"}, nonce)
        self.assertIsNotNone(ticket)
        result = bridge.collect(ticket, nonce)
        self.assertEqual(result, {"status": "unconfirmed"})
        script = bridge.bootstrap_script()
        self.assertIn("reply.status === 'unconfirmed'", script)
        self.assertNotIn("internal detail must not leak", script)

    def test_bootstrap_offers_a_bound_progress_only_operation(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        context = Mock(return_value=SimpleNamespace(dcc="maya", instance_id=identity))
        view = Mock(current_url="", is_loading=False)
        transport = Mock()
        bridge = WebBridge(view, "", identity, transport, context, "maya")
        self.addCleanup(bridge.close)
        bridge.install()
        self.assertTrue(bridge.ready(bridge._nonce))

        script = bridge.bootstrap_script()
        self.assertIn("readProgress: progress", script)
        self.assertIn("{type: 'progress', sessionId, runKey}", script)
        self.assertIn("performance.now()", script)
        self.assertIn("const deadline = clock() + 65000", script)
        self.assertIn("const backoff = [8, 16, 32, 64, 96, 250]", script)
        self.assertIn("clock() < deadline", script)
        self.assertNotIn("await sleep(100);", script)
        self.assertIn('value.instanceId !== "' + identity + '"', script)
        self.assertIn("window.location.href !== entry", script)
        self.assertTrue(
            bridge.submit({"type": "progress", "sessionId": "s", "runKey": "r"}, bridge._nonce)
        )
        self.assertIsNone(
            bridge.submit(
                {"type": "progress", "sessionId": "s", "runKey": "r", "extra": 1}, bridge._nonce
            )
        )

    def test_bootstrap_exposes_optional_workspace_actions_without_a_fake_button(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        context = Mock(return_value=SimpleNamespace(dcc="maya", instance_id=identity))
        view = Mock(current_url="", is_loading=False)
        bridge = WebBridge(view, "", identity, context, context, "maya")
        self.addCleanup(bridge.close)
        bridge.install()
        self.assertTrue(bridge.ready(bridge._nonce))

        script = bridge.bootstrap_script()
        self.assertIn("chooseWorkspace,", script)
        self.assertIn("clearWorkspace,", script)
        self.assertIn("{type: 'chooseWorkspace', sessionId}", script)
        self.assertIn("{type: 'clearWorkspace', sessionId, workspaceId}", script)
        self.assertNotIn("localStorage", script)
        self.assertTrue(bridge.submit({"type": "chooseWorkspace", "sessionId": "s"}, bridge._nonce))
        self.assertTrue(
            bridge.submit(
                {"type": "clearWorkspace", "sessionId": "s", "workspaceId": "w"}, bridge._nonce
            )
        )
        self.assertIsNone(
            bridge.submit(
                {
                    "type": "clearWorkspace",
                    "sessionId": "s",
                    "workspaceId": "w",
                    "path": "C:/",
                },
                bridge._nonce,
            )
        )
        self.assertTrue(
            bridge.submit(
                {"type": "progress", "sessionId": "s", "runKey": "r", "attempt": 2},
                bridge._nonce,
            )
        )
        self.assertIsNone(
            bridge.submit(
                {"type": "progress", "sessionId": "s", "runKey": "r", "attempt": -1},
                bridge._nonce,
            )
        )

    def test_submit_rejects_hostile_values_without_throwing_or_leaking_tickets(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        recording = "cf0b508d-ad21-421c-a18e-a0246809d609"
        context = SimpleNamespace(dcc="maya", instance_id=identity)
        view = Mock(current_url="", is_loading=False)
        transport = Mock()
        transport.call.return_value = {"ok": True}
        bridge = WebBridge(view, "", identity, transport, lambda: context, "maya")
        self.addCleanup(bridge.close)
        bridge.install()
        nonce = bridge._nonce
        self.assertTrue(bridge.ready(nonce))

        class Unserializable:
            def __repr__(self):
                raise RuntimeError("secret from repr")

        cyclic = {}
        cyclic["self"] = cyclic
        invalid = [
            None,
            [],
            "dictation",
            {"type": None},
            {"type": ["dictation"]},
            {"type": "dictation", "action": 1, "sessionId": "s", "recordingId": recording},
            {"type": "dictation", "action": None, "sessionId": "s", "recordingId": recording},
            {
                "type": "dictation",
                "action": "start",
                "sessionId": "s",
                "recordingId": 123,
                "language": "zh-CN",
            },
            {
                "type": "dictation",
                "action": "start",
                "sessionId": "s",
                "recordingId": None,
                "language": "zh-CN",
            },
            {
                "type": "dictation",
                "action": "start",
                "sessionId": "s",
                "recordingId": recording,
                "language": None,
            },
            {
                "type": "dictation",
                "action": "read",
                "sessionId": "s",
                "recordingId": recording,
                "language": "zh-CN",
            },
            {"type": "send", "sessionId": "s", "text": "hello", "mode": None},
            {
                "type": "send",
                "sessionId": "s",
                "text": "hello",
                "context": {"bad": Unserializable()},
            },
            {
                "type": "send",
                "sessionId": "s",
                "text": "hello",
                "context": cyclic,
            },
        ]
        for intent in invalid:
            with self.subTest(intent=type(intent).__name__):
                self.assertIsNone(bridge.submit(intent, nonce))
        transport.call.assert_not_called()
        self.assertFalse(bridge._requests)
        self.assertFalse(bridge._leases)

        ticket = bridge.submit({"type": "read"}, nonce)
        self.assertIsNotNone(ticket)
        self.assertEqual(bridge.collect(ticket, nonce)["status"], "ok")
        transport.call.reset_mock()
        valid = bridge.submit(
            {
                "type": "dictation",
                "action": "start",
                "sessionId": "s",
                "recordingId": recording,
                "language": "en-US",
            },
            nonce,
        )
        self.assertIsNotNone(valid)
        bridge._requests[valid].result(timeout=2)
        transport.call.assert_any_call(
            {
                "type": "dictation",
                "action": "start",
                "sessionId": "s",
                "recordingId": recording,
                "language": "en-US",
            }
        )
