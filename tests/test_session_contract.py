"""Exercise native HTTP routing with a local recorder, without an embedded desktop or DCC."""

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host.context import SUPPORTED_HOSTS, SourceContext  # noqa: E402
from dcc_assistant_host.desktop import DesktopSession  # noqa: E402
from dcc_assistant_host.qt_assistant_panel import read_server_context  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402

A = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
B = "cf0b508d-ad21-421c-a18e-a0246809d609"


class Recorder(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.observed.append((self.path, received, self.headers.get("Authorization")))
        action = received["operation"]
        result = {
            "bootstrap": {"grant": "0" * 64},
            "getSnapshot": {
                "agent": {"id": "agent"},
                "messages": [],
                "sessions": [],
                "runs": [],
                "sessionId": received["payload"].get("sessionId"),
            },
            "create": {"sessionId": "conversation-a"},
            "send": {},
            "revoke": {},
        }[action]
        data = json.dumps({"version": 1, "ok": True, "data": result}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ContractTest(unittest.TestCase):
    def test_http_keeps_same_pid_and_uuid_for_all_hosts(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, CUEMESH_HOME=directory
        ), http.server.HTTPServer(("127.0.0.1", 0), Recorder) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                path = Path(directory) / "run" / "assistant-v1.json"
                path.parent.mkdir()
                endpoint = f"http://127.0.0.1:{server.server_port}/assistant/v1"
                path.write_text(json.dumps({"version": 1, "endpoint": endpoint}))
                for host in sorted(SUPPORTED_HOSTS):
                    with self.subTest(host=host):
                        server.observed = []
                        session = DesktopSession(A, host)
                        self.assertTrue(session.call({"type": "read"})["connected"])
                        session.call({"type": "createSession", "agentId": "agent"})
                        with self.assertRaisesRegex(RuntimeError, "conversation changed"):
                            session.call({"type": "send", "text": "reject", "sessionId": "b"})
                        session.call(
                            {
                                "type": "send",
                                "sessionId": "conversation-a",
                                "text": "read",
                                "context": {"references": [{"id": "ref"}]},
                            }
                        )
                        session.close()
                        self.assertEqual(
                            [req["operation"] for _, req, _ in server.observed],
                            ["bootstrap", "getSnapshot", "create", "send", "revoke"],
                        )
                        for route, req, auth in server.observed:
                            self.assertEqual(route, "/assistant/v1")
                            self.assertEqual(
                                req["instance"],
                                {"dccType": host, "instanceId": A, "pid": os.getpid()},
                            )
                            self.assertEqual(
                                auth,
                                None if req["operation"] == "bootstrap" else "Bearer " + "0" * 64,
                            )
                        sent = server.observed[3][1]["payload"]
                        self.assertEqual(sent["context"]["references"], [{"id": "ref"}])
                        self.assertTrue(sent["requestId"])
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_malformed_registration_stays_unbound(self):
        for value in ("", None, "0" * 32, A[:8], A.replace("-", ""), "{" + A + "}", " " + A):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    DesktopSession(value, "maya")
                self.assertIsNone(SourceContext(value, "maya-panel", "maya").instance_id)
        with self.assertRaises(ValueError):
            DesktopSession(A, "unknown")
        server = SimpleNamespace(instance_id=A, is_running=False)
        with patch.dict(sys.modules, registered=SimpleNamespace(get_server=lambda: server)):
            self.assertIsNone(read_server_context("registered", "3dsmax").instance_id)
            server.is_running = True
            self.assertEqual(read_server_context("registered", "3dsmax").instance_id, A)

    def test_no_registration_queries_on_transport_worker_and_no_cross_host_delivery(self):
        owner = threading.get_ident()
        identity = SourceContext(A, "unreal-panel", "unreal")

        def read_context():
            self.assertEqual(threading.get_ident(), owner)
            return identity

        view = Mock(is_loading=False, current_url="")
        transport = Mock()
        transport.call.side_effect = lambda _: threading.get_ident()
        bridge = WebBridge(view, "", A, transport, read_context, "unreal")
        self.addCleanup(bridge.close)
        self.assertTrue(bridge.ready(bridge._nonce))
        ticket = bridge.submit({"type": "read"}, bridge._nonce)
        self.assertNotEqual(bridge._requests[ticket].result(timeout=2), owner)
        identity = SourceContext(B, "unreal-panel", "unreal")
        self.assertEqual(bridge.collect(ticket, bridge._nonce), {"status": "failed"})
        identity = SourceContext(A, "maya-panel", "maya")
        self.assertIsNone(bridge.submit({"type": "read"}, bridge._nonce))
        self.assertFalse(bridge.ready(bridge._nonce))
        transport.call.assert_called_once()
