"""Headless tests for the authenticated, single-attempt input route."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402

INSTANCE = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
BODY = {"content": "  add detail\n", "idempotency_key": "input-1"}
SCOPE = {"sessionId": "s", "runKey": "run_1", "attempt": 2}
REQUEST = {**SCOPE, "method": "POST", "path": "/api/v1/runs/run_1/inputs", "body": BODY}
RUN = {**SCOPE, "status": "running", "canSubmitInput": True}
REPLY = {"run_id": "run_1", "outcome": "queued", "reason": "pending_approval"}


def intent(**changes):
    return {"type": "postRunInput", "request": {**REQUEST, **changes}}


class TestRunInput(unittest.TestCase):
    def setUp(self):
        self.host = desktop.DesktopSession(INSTANCE, "maya")
        self.calls = []
        self.run = RUN
        self.events = []
        self.agent = "agent"
        self.reply = REPLY
        self.status = 200
        for hook in (
            patch.object(desktop, "desktop_endpoint", return_value=4321),
            patch.object(desktop.http.client, "HTTPConnection", side_effect=self.connection),
        ):
            hook.start()
            self.addCleanup(hook.stop)
        self.read()
        self.host.call({"type": "openSession", "sessionId": "s"})

    def connection(self, address, port, timeout):
        self.assertEqual((address, port), ("127.0.0.1", 4321))
        conn = Mock()

        def post(method, path, raw, headers):
            envelope = json.loads(raw)
            action, payload = envelope["operation"], envelope["payload"]
            self.calls.append((action, payload))
            self.assertEqual((method, path), ("POST", "/assistant/v1"))
            self.assertEqual(envelope["instance"]["instanceId"], INSTANCE)
            if action != "bootstrap":
                self.assertEqual(headers["Authorization"], "Bearer " + "a" * 64)
            if action == "postRunInput" and isinstance(self.reply, Exception):
                raise self.reply
            value = {
                "bootstrap": {"grant": "a" * 64},
                "open": {},
                "getSnapshot": {
                    "agent": {"id": "agent"},
                    "sessions": [{"id": "s", "agent_id": self.agent, "updated_at": ""}],
                    "sessionId": payload.get("sessionId"),
                    "runs": [self.run],
                    "messages": [],
                },
                "events": {"sessionId": "s", "after": 1, "events": self.events},
                "postRunInput": self.reply,
                "revoke": {},
            }[action]
            response = conn.getresponse.return_value
            response.status = self.status if action == "postRunInput" else 200
            response.read.return_value = json.dumps(
                {"version": 1, "ok": True, "data": value}
            ).encode()

        conn.request.side_effect = post
        return conn

    def read(self):
        return self.host.call({"type": "read"})

    def test_missing_agent_invalidates_an_already_advertised_input(self):
        self.assertTrue(self.read()["canSubmitInput"])
        with patch.object(self.host, "_post", return_value={"agent": None}):
            with self.assertRaisesRegex(RuntimeError, "identify"):
                self.read()
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            self.host.call(intent())
        self.assertNotIn("postRunInput", [action for action, _ in self.calls])

    def bridge(self):
        bridge = WebBridge(
            Mock(is_loading=False, current_url=""),
            "",
            INSTANCE,
            self.host,
            lambda: Mock(dcc="maya", instance_id=INSTANCE),
            "maya",
        )
        # Drain the asynchronous revoke before restoring the HTTP test double.
        self.addCleanup(bridge._worker.shutdown, wait=True)
        self.addCleanup(bridge.close)
        return bridge

    def test_document_gate_and_narrow_receipts(self):
        bridge = self.bridge()
        self.assertIn("postRunInput: request => invoke(", bridge.bootstrap_script())
        self.assertIsNone(bridge.submit(intent(), bridge._nonce))
        self.assertTrue(bridge.ready(bridge._nonce))
        self.assertTrue(self.read()["canSubmitInput"])
        for outcome, reason in (
            ("queued", "pending_approval"),
            ("steered", "runtime_accepted"),
            ("refused", "needs_reconciliation"),
        ):
            expected = {**REPLY, "outcome": outcome, "reason": reason}
            self.reply = {**expected, "private": "ignored"}
            ticket = bridge.submit(intent(), bridge._nonce)
            bridge._requests[ticket].result(timeout=3)
            self.assertEqual(
                bridge.collect(ticket, bridge._nonce), {"status": "ok", "value": expected}
            )
            self.assertEqual(self.calls[-1], ("postRunInput", {**SCOPE, "body": BODY}))
        for bad in (
            {"method": "DELETE"},
            {"path": "/api/v1/runs/run_1/cancel"},
            {"path": "http://localhost/"},
            {"attempt": True},
            {"attempt": 2**53},
            {"runKey": ".."},
            {"headers": {}},
            {"body": {**BODY, "approve": True}},
            {"body": {**BODY, "idempotency_key": "bad/key"}},
            {"body": {**BODY, "content": "\U0001f600" * 32769}},
            {"body": {**BODY, "content": "\ud800"}},
            {"body": {**BODY, "content": " "}},
        ):
            with self.subTest(bad=list(bad)):
                self.assertIsNone(bridge.submit(intent(**bad), bridge._nonce))
                with self.assertRaises(ValueError):
                    self.host.call(intent(**bad))

    def test_conflicts_and_revocation_never_retry_or_expose_broker_errors(self):
        bridge = self.bridge()
        self.assertTrue(bridge.ready(bridge._nonce))
        self.read()
        self.calls.clear()
        for status in (409, 404, 403):
            self.status = status
            ticket = bridge.submit(intent(), bridge._nonce)
            self.assertIsNotNone(bridge._requests[ticket].exception(timeout=3))
            expected = (
                {"status": "failed"} if status == 403 else {"status": "rejected", "code": status}
            )
            self.assertEqual(bridge.collect(ticket, bridge._nonce), expected)
        with self.assertRaises(RuntimeError):
            self.host.call(intent())
        self.assertIsNone(self.host._grant)
        self.assertEqual([op for op, _ in self.calls], ["postRunInput"] * 3)

    def test_legacy_unauthorized_and_stale_attempts_never_write(self):
        self.assertTrue(self.read()["canSubmitInput"])
        for changes in (
            {"attempt": 1},
            {"sessionId": "other"},
            {"runKey": "old", "path": "/api/v1/runs/old/inputs"},
        ):
            with self.assertRaises(RuntimeError):
                self.host.call(intent(**changes))
        for change in (
            {"canSubmitInput": 1},
            {"canSubmitInput": False},
            {"sessionId": "other"},
            {"attempt": None},
            {"status": "cancel_requested"},
            {"status": "completed"},
            {},
        ):
            self.run = {**RUN, **change} if change else SCOPE.copy()
            self.run.setdefault("status", "running")
            self.assertFalse(self.read().get("canSubmitInput"))
            with self.assertRaises(RuntimeError):
                self.host.call(intent())
        self.run = RUN
        self.agent = "other"
        self.assertFalse(self.read().get("canSubmitInput"))
        self.agent = "agent"
        for kind in ("prompt.completed", "prompt.cancel_requested"):
            self.events = [{"type": kind, "data": {"runKey": "run_1", "attempt": 2}}]
            self.assertFalse(self.read().get("canSubmitInput"))
        with self.assertRaises(RuntimeError):
            self.host.call(intent())
        self.assertTrue(
            all(op in {"bootstrap", "open", "getSnapshot", "events"} for op, _ in self.calls)
        )

    def test_ambiguous_reply_requires_explicit_retry_with_original_key(self):
        self.read()
        self.calls.clear()
        for index, reply in enumerate(
            (
                TimeoutError(),
                {**REPLY, "run_id": "other"},
                {**REPLY, "outcome": "ok"},
                {**REPLY, "reason": "raw data"},
            )
        ):
            self.reply = reply
            with self.assertRaises((TimeoutError, RuntimeError)):
                self.host.call(intent())
            self.assertEqual(self.calls, [("postRunInput", {**SCOPE, "body": BODY})] * (index + 1))
        self.reply = REPLY
        self.assertEqual(self.host.call(intent()), REPLY)
        self.assertEqual(self.calls[-1], ("postRunInput", {**SCOPE, "body": BODY}))

    def test_switch_or_replaced_broker_invalidates_capability(self):
        self.read()
        self.host.call({"type": "openSession", "sessionId": "s"})
        with self.assertRaises(RuntimeError):
            self.host.call(intent())
        self.read()
        with patch.object(desktop, "desktop_endpoint", return_value=4322), self.assertRaises(
            RuntimeError
        ):
            self.host.call(intent())
        self.assertIsNone(self.host._grant)
        self.assertNotIn("postRunInput", [op for op, _ in self.calls])
