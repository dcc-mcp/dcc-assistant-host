"""Exercise the document gate without loading Maya or a native WebView."""

import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.context import UnconfirmedHandoff  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402


class TestRegistrationChanges(unittest.TestCase):
    A = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
    B = "cf0b508d-ad21-421c-a18e-a0246809d609"
    SEND = {"type": "send", "sessionId": "s", "text": "once"}

    def setUp(self):
        owner = threading.get_ident()
        self.context = SimpleNamespace(dcc="maya", instance_id=self.A)
        self.reader_threads = []

        def read_context():
            self.reader_threads.append(threading.get_ident())
            return self.context

        self.transport = Mock()
        self.transport.call.return_value = "reply"
        view = Mock(current_url="", is_loading=False)
        self.bridge = WebBridge(view, "", self.A, self.transport, read_context, "maya")
        self.addCleanup(lambda: self.assertEqual(set(self.reader_threads), {owner}))
        self.addCleanup(self.bridge._worker.shutdown, wait=True)
        self.addCleanup(self.bridge.close)
        self.nonce = self.bridge._nonce
        self.assertTrue(self.bridge.ready(self.nonce))

    def submit(self, intent):
        ticket = self.bridge.submit(intent, self.nonce)
        self.assertIsNotNone(ticket)
        return ticket

    def collect(self, ticket):
        return self.bridge.collect(ticket, self.nonce)

    def hold_worker(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.bridge._worker.submit(release.wait, 3)
        return release

    def test_observed_switch_cancels_queued_send_even_when_original_id_returns(self):
        release = self.hold_worker()
        ticket = self.submit(self.SEND)
        self.context.instance_id = self.B
        self.assertIsNone(self.bridge.submit({"type": "read"}, self.nonce))
        self.context.instance_id = self.A
        release.set()
        self.bridge._worker.submit(lambda: None).result(timeout=2)
        self.transport.call.assert_not_called()
        self.assertEqual(self.collect(ticket), {"status": "failed"})
        self.assertFalse(self.bridge._leases)

    def test_dequeued_send_checks_ticket_when_cancellation_is_too_late(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        dispatch = self.bridge._call_registered

        def before_dispatch(ticket, intent):
            entered.set()
            release.wait(3)
            return dispatch(ticket, intent)

        with patch.object(self.bridge, "_call_registered", before_dispatch):
            ticket = self.submit(self.SEND)
        self.assertTrue(entered.wait(2))
        request = self.bridge._requests[ticket]
        self.assertTrue(request.running())
        self.context.instance_id = self.B
        with self.assertRaises(RuntimeError):
            self.bridge.replace_document(Mock(), "https://auroraview.localhost/index.html")
        self.context.instance_id = self.A
        release.set()
        self.assertIsInstance(request.exception(timeout=2), RuntimeError)
        self.transport.call.assert_not_called()
        self.assertEqual(self.collect(ticket), {"status": "failed"})

    def test_pending_poll_invalidates_inflight_and_completed_replies_and_queued_writes(self):
        done = self.submit({"type": "read"})
        self.bridge._requests[done].result(timeout=2)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def blocked(intent):
            entered.set()
            release.wait(3)
            return "old"

        self.transport.call.side_effect = blocked
        running = self.submit({"type": "read"})
        self.assertTrue(entered.wait(2))
        queued = self.submit(self.SEND)
        self.context.instance_id = self.B
        self.assertNotEqual(self.collect(running)["status"], "ok")
        self.context.instance_id = self.A
        release.set()
        self.bridge._worker.submit(lambda: None).result(timeout=2)
        for ticket in (done, running, queued):
            self.assertEqual(self.collect(ticket), {"status": "failed"})
        self.assertEqual(self.transport.call.call_count, 2)

    def test_changed_host_invalidates_uncollected_reply_even_with_same_uuid(self):
        ticket = self.submit({"type": "read"})
        self.bridge._requests[ticket].result(timeout=2)
        self.context.dcc = "houdini"
        self.assertFalse(self.bridge.ready(self.nonce))
        self.context.dcc = "maya"
        self.assertEqual(self.collect(ticket), {"status": "failed"})
        fresh = self.submit({"type": "read"})
        self.bridge._requests[fresh].result(timeout=2)
        self.assertEqual(self.collect(fresh), {"status": "ok", "value": "reply"})

    def test_maya_cache_refresh_preserves_admitted_send_without_replay(self):
        release = self.hold_worker()
        ticket = self.submit(self.SEND)
        self.context.instance_id = None
        self.assertEqual(self.collect(ticket), {"status": "pending"})
        self.assertIsNone(self.bridge.submit(self.SEND, self.nonce))
        release.set()
        self.bridge._requests[ticket].result(timeout=2)
        self.assertEqual(self.collect(ticket), {"status": "pending"})
        self.context.instance_id = self.A
        self.assertEqual(self.collect(ticket), {"status": "ok", "value": "reply"})
        self.assertEqual(self.collect(ticket), {"status": "failed"})
        self.transport.call.assert_called_once_with(self.SEND)

    def test_empty_maya_cache_cannot_hold_a_completed_send_past_its_deadline(self):
        with patch("dcc_assistant_host.web_bridge.monotonic", return_value=10.0) as clock:
            ticket = self.submit(self.SEND)
            self.bridge._requests[ticket].result(timeout=2)
            self.context.instance_id = ""
            self.assertEqual(self.collect(ticket), {"status": "pending"})
            clock.return_value = 75.0
            self.assertEqual(self.collect(ticket), {"status": "failed"})
        self.assertFalse(self.bridge._requests)
        self.assertFalse(self.bridge._leases)
        self.transport.call.assert_called_once_with(self.SEND)

    def test_close_interrupts_startup_and_drops_queued_send_once(self):
        release = self.hold_worker()
        ticket = self.submit(self.SEND)
        self.bridge.close()
        self.bridge.close()
        self.transport.cancel_startup.assert_called_once_with()
        release.set()
        self.bridge._worker.shutdown(wait=True)
        self.transport.call.assert_not_called()
        self.transport.close.assert_called_once_with()
        self.assertEqual(self.collect(ticket), {"status": "failed"})


class TestDocumentGate(unittest.TestCase):
    def test_image_preflight_counts_every_byte_of_the_compact_utf8_intent(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        context = SimpleNamespace(dcc="maya", instance_id=identity)
        transport = Mock()
        view = Mock(current_url="", is_loading=False)
        bridge = WebBridge(view, "", identity, transport, lambda: context, "maya")
        self.addCleanup(bridge.close)
        nonce = bridge._nonce
        self.assertTrue(bridge.ready(nonce))
        first = {"name": "视图.png", "mimeType": "image/png", "encoding": "base64", "data": "YQ=="}
        files = [first, {**first, "data": "+/8="}]
        intent = {
            "type": "send",
            "sessionId": "s",
            "text": 'compare "图"',
            "context": {"attachments": files, "referenceSessionIds": [], "skillIds": []},
        }
        size = len(json.dumps(intent, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        with patch.object(desktop, "MAX_COMPOSER_REQUEST", size):
            self.assertIsNotNone(bridge.submit(intent, nonce))
            intent["text"] += "x"
            self.assertIsNone(bridge.submit(intent, nonce))
        for invalid in ('a"bc', "a\nbc", "a\\bc", "图", None):
            files[1]["data"] = invalid
            self.assertIsNone(bridge.submit(intent, nonce))

    def test_send_bounds_the_utf8_intent_and_detaches_queued_attachments(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        context = SimpleNamespace(dcc="maya", instance_id=identity)
        view = Mock(current_url="", is_loading=False)
        transport = Mock()
        bridge = WebBridge(view, "", identity, transport, lambda: context, "maya")
        self.addCleanup(bridge.close)
        nonce = bridge._nonce
        self.assertTrue(bridge.ready(nonce))
        files = [{"name": "note", "mimeType": "text/plain", "encoding": "text", "data": "图"}]
        intent = {
            "type": "send",
            "sessionId": "s",
            "text": "compare",
            "context": {"attachments": files, "referenceSessionIds": [], "skillIds": []},
        }
        # The content alone fills the wire limit, before keys and other fields.
        files[0]["data"] = "图" * (6 * 1024 * 1024)
        self.assertIsNone(bridge.submit(intent, nonce))
        self.assertFalse(bridge._requests)
        transport.call.assert_not_called()

        files[0]["data"] = "图"
        ticket = bridge.submit(intent, nonce)
        self.assertIsNotNone(ticket)
        files[0]["data"] = "changed"
        files.clear()
        bridge._requests[ticket].result(timeout=3)
        queued = transport.call.call_args[0][0]["context"]["attachments"]
        self.assertEqual([file["data"] for file in queued], ["图"])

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
        self.assertIsInstance(bridge._requests[ticket].exception(timeout=2), UnconfirmedHandoff)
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
        bridge._requests[ticket].result(timeout=2)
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
