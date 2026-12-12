"""Bounded recovery when a paused embedded WebView misses collect replies."""

import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402


class PausedBridgeTests(unittest.TestCase):
    def setUp(self):
        identity = "49e6fb0c-3f78-4e11-8e9b-9859d4aa79c1"
        self.context = SimpleNamespace(dcc="maya", instance_id=identity)
        self.transport = Mock()
        self.transport.call.return_value = {"ok": True}
        self.bridge = WebBridge(
            Mock(current_url="", is_loading=False),
            "",
            identity,
            self.transport,
            lambda: self.context,
            "maya",
        )
        self.addCleanup(self.bridge.close)
        self.nonce = self.bridge._nonce
        self.assertTrue(self.bridge.ready(self.nonce))
        self.clock = 1.0
        clock = patch("dcc_assistant_host.web_bridge.monotonic", lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)

    def submit(self, intent=None):
        return self.bridge.submit(intent or {"type": "read"}, self.nonce)

    def test_paused_document_can_reconcile_after_losing_four_read_callbacks(self):
        tickets = [self.submit() for _ in range(4)]
        for ticket in tickets:
            self.bridge._requests[ticket].result(timeout=2)
        self.assertIsNone(self.submit())
        self.clock += 4
        self.assertIsNone(self.bridge.submit({"type": "read"}, "bad nonce"))
        self.assertEqual(len(self.bridge._requests), 4)
        current = self.submit()
        self.bridge._requests[current].result(timeout=2)
        for ticket in tickets:
            self.assertEqual(self.bridge.collect(ticket, self.nonce), {"status": "failed"})
        self.assertEqual(self.bridge.collect(current, self.nonce)["status"], "ok")
        self.assertFalse(self.bridge._requests)
        self.assertFalse(self.bridge._leases)

    def test_mutations_keep_their_collection_window_and_never_replay(self):
        send = {"type": "send", "sessionId": "s", "text": "hello"}
        tickets = [self.submit(send) for _ in range(4)]
        for ticket in tickets:
            self.bridge._requests[ticket].result(timeout=2)
        self.clock += 5
        self.assertIsNone(self.submit())
        self.clock += 61
        fresh = self.submit()
        self.bridge._requests[fresh].result(timeout=2)
        self.assertEqual(self.transport.call.call_count, 5)
        self.assertEqual(self.transport.call.call_args[0][0], {"type": "read"})
        self.assertEqual(self.bridge.collect(tickets[0], self.nonce)["status"], "failed")

    def test_neither_running_nor_queued_work_is_evicted(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.transport.call.side_effect = lambda _: release.wait(5)
        jobs = [self.submit() for _ in range(4)]
        self.clock += 100
        self.assertIsNone(self.submit())
        self.assertEqual(list(self.bridge._requests), jobs)
        release.set()
        for ticket in jobs:
            self.bridge._requests[ticket].result(timeout=2)
        self.bridge._reset()
        self.assertFalse(self.bridge._leases)
        self.assertIsNone(self.submit())
