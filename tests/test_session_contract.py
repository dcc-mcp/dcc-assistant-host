"""Exercise native HTTP routing in memory without a listener, Desktop or a DCC."""

import http.client
import io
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


class Recorder:
    """Let HTTPConnection serialize the request and parse the response without a socket."""

    def __init__(self, observed):
        self.observed = observed
        self.stream = io.BytesIO()

    def sendall(self, data):
        self.stream.write(data)

    def setsockopt(self, *args):
        pass

    def close(self):
        self.stream.close()

    def makefile(self, mode):
        self.stream.seek(0)
        method, path, _ = self.stream.readline().decode("ascii").split()
        headers = http.client.parse_headers(self.stream)
        received = json.loads(self.stream.read(int(headers["Content-Length"])))
        self.observed.append((method, path, received, headers.get("Authorization")))
        action = received["operation"]
        result = {
            "bootstrap": {"grant": "0" * 64},
            "getSnapshot": {
                "agent": {"id": "agent"},
                "messages": [],
                "sessions": [
                    {"id": item, "agent_id": "agent"} for item in ("conversation-a", "ref")
                ],
                "composer": {"attachmentBytes": 4096, "imageBytes": 0, "skills": []},
                "runs": [],
                "sessionId": received["payload"].get("sessionId"),
            },
            "create": {"sessionId": "conversation-a"},
            "send": {},
            "revoke": {},
        }[action]
        data = json.dumps({"version": 1, "ok": True, "data": result}).encode()
        return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(data) + data)


class ContractTest(unittest.TestCase):
    def test_http_keeps_same_pid_and_uuid_for_all_hosts(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, CUEMESH_HOME=directory
        ):
            path = Path(directory) / "run" / "assistant-v1.json"
            path.parent.mkdir()
            endpoint = "http://127.0.0.1:1234/assistant/v1"
            path.write_text(json.dumps({"version": 1, "endpoint": endpoint}))
            context = {"referenceSessionIds": ["ref"], "skillIds": [], "attachments": []}
            for host in sorted(SUPPORTED_HOSTS):
                observed = []

                def connect(address, *args):
                    self.assertEqual(address, ("127.0.0.1", 1234))
                    return Recorder(observed)

                with self.subTest(host=host), patch("socket.create_connection", connect):
                    session = DesktopSession(A, host)
                    self.assertTrue(session.call({"type": "read"})["connected"])
                    session.call({"type": "createSession", "agentId": "agent"})
                    self.assertTrue(session.call({"type": "read"})["canSend"])
                    with self.assertRaisesRegex(RuntimeError, "conversation changed"):
                        session.call({"type": "send", "text": "reject", "sessionId": "b"})
                    session.call(
                        {
                            "type": "send",
                            "sessionId": "conversation-a",
                            "text": "read",
                            "context": context,
                        }
                    )
                    session.close()
                    self.assertEqual(
                        [req["operation"] for _, _, req, _ in observed],
                        ["bootstrap", "getSnapshot", "create", "getSnapshot", "send", "revoke"],
                    )
                    for method, route, req, auth in observed:
                        self.assertEqual((method, route), ("POST", "/assistant/v1"))
                        self.assertEqual(
                            req["instance"],
                            {"dccType": host, "instanceId": A, "pid": os.getpid()},
                        )
                        self.assertEqual(
                            auth,
                            None if req["operation"] == "bootstrap" else "Bearer " + "0" * 64,
                        )
                    self.assertEqual(observed[3][2]["payload"], {"sessionId": "conversation-a"})
                    sent = observed[4][2]["payload"]
                    self.assertEqual(sent["context"], context)
                    self.assertTrue(sent["requestId"])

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
