"""Exercise the host projection without a native window or a Desktop process."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.desktop import DesktopSession, desktop_endpoint  # noqa: E402


class TestDesktop(unittest.TestCase):
    def test_only_reads_may_start_an_opted_in_service_and_duplicate_polls_coalesce(self):
        with tempfile.TemporaryDirectory() as directory:
            service = Path(directory) / "dcc-buddy-service.exe"
            service.touch()
            (service.parent / ".service-sha256").write_text(
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
            )
            with patch.dict(os.environ, CUEMESH_HOME=directory, DCC_BUDDY_AUTOSTART="0"), patch(
                "dcc_assistant_host.desktop.sys.platform", "win32"
            ), patch.object(desktop, "_SERVICE", service), patch.object(
                desktop, "_service_process", None
            ), patch.object(desktop, "_retry_service_after", 0.0), patch.object(
                desktop.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True
            ), patch.object(desktop.subprocess, "Popen") as spawn:
                host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
                with self.assertRaises(FileNotFoundError):
                    host.call({"type": "read"})
                spawn.assert_not_called()
                os.environ["DCC_BUDDY_AUTOSTART"] = "1"
                with self.assertRaises(RuntimeError):
                    host.call({"type": "send", "text": "old draft"})
                spawn.assert_not_called()
                spawn.return_value.poll.return_value = None
                for client in (
                    host,
                    DesktopSession("cf0b508d-ad21-421c-a18e-a0246809d609", "maya"),
                ):
                    with self.assertRaises(FileNotFoundError):
                        client.call({"type": "read"})
                self.assertEqual(spawn.call_count, 1)
                self.assertEqual(spawn.call_args[0][0], [str(service)])

    def test_service_discovery_loss_drops_the_previous_grant_before_a_send(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._port = 1234
        host._grant = "a" * 64
        host._session_id = "old"
        with patch.object(desktop, "desktop_endpoint", side_effect=FileNotFoundError), patch.object(
            desktop, "_start_packaged_service"
        ) as start, patch.object(host, "_post") as post:
            with self.assertRaises(FileNotFoundError):
                host.call({"type": "send", "sessionId": "old", "text": "old draft"})
        self.assertIsNone(host._grant)
        self.assertIsNone(host._session_id)
        post.assert_not_called()
        start.assert_not_called()

    def test_descriptor_accepts_only_the_native_loopback_endpoint(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, CUEMESH_HOME=home):
            run = Path(home) / "run"
            run.mkdir()
            descriptor = run / "assistant-v1.json"
            for endpoint in (
                "http://localhost:1234/assistant/v1",
                "http://127.0.0.1:1234/assistant/v1?grant=x",
                "http://operator@127.0.0.1:1234/assistant/v1",
                "http://127.0.0.1:1234/other",
            ):
                descriptor.write_text(json.dumps({"version": 1, "endpoint": endpoint}))
                with self.assertRaises(ValueError):
                    desktop_endpoint()
            descriptor.write_text(
                json.dumps({"version": 1, "endpoint": "http://127.0.0.1:1234/assistant/v1"})
            )
            self.assertEqual(desktop_endpoint(), 1234)

    def test_connection_recovers_after_a_bootstrap_timeout(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        clock = patch("dcc_assistant_host.desktop.monotonic", side_effect=[1, 2, 4])
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234), clock:
            with patch.object(
                host, "_post", side_effect=[TimeoutError(), {"grant": "a" * 64}]
            ) as post, patch.object(host, "_snapshot"):
                with self.assertRaises(TimeoutError):
                    host.call({"type": "read"})
                with self.assertRaisesRegex(RuntimeError, "Waiting to reconnect"):
                    host.call({"type": "read"})
                host.call({"type": "read"})
        self.assertEqual(post.call_count, 2)
        self.assertEqual(host._grant, "a" * 64)

    def test_new_desktop_endpoint_invalidates_an_open_conversation(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234) as endpoint:
            with patch.object(
                host,
                "_post",
                side_effect=[{"grant": "a" * 64}, {"sessionId": "one"}, {"grant": "b" * 64}],
            ) as post, patch.object(host, "_snapshot"):
                host.call({"type": "read"})
                host.call({"type": "createSession", "agentId": "dcc-assistant"})
                endpoint.return_value = 2345
                with self.assertRaisesRegex(RuntimeError, "disconnected"):
                    host.call({"type": "send", "sessionId": "one", "text": "Old draft"})
                self.assertEqual(post.call_count, 2)
                host.call({"type": "read"})
        self.assertIsNone(host._session_id)
        self.assertEqual(host._grant, "b" * 64)
        self.assertEqual(host._port, 2345)
        self.assertEqual(post.call_args[0], ("bootstrap", {}))

    def test_bound_snapshot_projects_pending_output_and_revokes_on_close(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        running = {
            "agent": {"id": "dcc-assistant"},
            "sessions": [{"id": "one", "agent_id": "dcc-assistant", "updated_at": ""}],
            "sessionId": "one",
            "messages": [{"id": "message", "role": "user", "content": "Read the scene"}],
            "runs": [{"runKey": "run", "status": "running"}],
        }
        page = {
            "after": 1,
            "events": [
                {"type": "prompt.delta", "data": {"runKey": "other", "delta": "wrong"}},
                {"type": "prompt.delta", "data": {"runKey": "run", "delta": "right"}},
            ],
        }
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234):
            with patch.object(
                host,
                "_post",
                side_effect=[
                    {"grant": "a" * 64},
                    {**running, "runs": []},
                    {"sessionId": "one"},
                    running,
                    page,
                    {},
                ],
            ) as post:
                host.call({"type": "read"})
                host.call({"type": "createSession", "agentId": "dcc-assistant"})
                view = host.call({"type": "read"})
                host.close()
        self.assertEqual(view["instanceId"], "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89")
        self.assertTrue(view["canCancel"])
        self.assertFalse(view["canSend"])
        self.assertEqual(view["pending"]["text"], "right")
        self.assertEqual(view["pending"]["userMessageId"], "message")
        self.assertNotIn("grant", view)
        self.assertEqual(post.call_args[0], ("revoke", {}))
        with self.assertRaises(RuntimeError):
            host.call({"type": "send", "sessionId": "one", "text": "Read again"})
