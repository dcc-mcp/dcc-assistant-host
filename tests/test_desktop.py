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

    def test_reopening_active_session_restores_parked_streamed_text(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._port = 1234
        host._grant = "a" * 64
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._partial_reply = "streamed"

        def post(operation, payload, timeout=10):
            return {}

        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(host, "_post", side_effect=post):
                host.call({"type": "openSession", "sessionId": "two"})
                # Switching away parks the streamed text under the original session.
                self.assertEqual(host._partial_replies["one"]["text"], "streamed")
                self.assertEqual(host._partial_replies["one"]["runKey"], "run")
                host._session_id = "one"
                # _begin_run restores matching text instead of discarding it.
                host._begin_run("run", 1)
        self.assertEqual(host._partial_reply, "streamed")
        self.assertNotIn("one", host._partial_replies)

    def test_reopening_active_session_restores_parked_public_activity(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._port = 1234
        host._grant = "a" * 64
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._event_cursor = 7
        host._activity_calls = {
            ("prompt", "call-a"): {
                "kind": "mcp",
                "status": "running",
                "token": "b" * 64,
            }
        }
        host._activity_approvals = {"approval-a"}

        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(host, "_post", return_value={"sessionId": "two"}):
                host.call({"type": "openSession", "sessionId": "two"})
                host._session_id = "one"
                host._begin_run("run", 1)

        self.assertEqual(host._event_cursor, 7)
        self.assertEqual(host._activity_approvals, {"approval-a"})
        self.assertEqual(host._activity_calls[("prompt", "call-a")]["kind"], "mcp")
        self.assertEqual(host._activity_view()["phase"], "waiting")

    def test_unhashable_inspection_values_do_not_break_snapshot_reads(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        for bad in ([], {}, ["structure"], 1, True):
            with self.subTest(inspection=bad):
                self.assertIsNone(desktop._inspection_kind({"inspection": bad}))
        snapshot = {
            "agent": {"id": "dcc-assistant"},
            "sessions": [],
            "sessionId": None,
            "messages": [],
            "runs": [],
            "composer": {
                "attachmentBytes": 4096,
                "imageBytes": 0,
                "skills": [
                    {"id": "s1", "inspection": []},
                    {"id": "s2", "inspection": "structure"},
                    {"id": "s3"},
                ],
            },
        }
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234):
            with patch.object(
                host,
                "_post",
                side_effect=[{"grant": "a" * 64}, snapshot],
            ):
                view = host.call({"type": "read"})
        kinds = {s["id"]: s.get("inspection") for s in view["composer"]["skills"]}
        self.assertEqual(kinds, {"s1": None, "s2": "structure", "s3": None})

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
            "sessionId": "one",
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

    def test_pending_activity_projects_only_public_tool_metadata(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 4
        host._active_run = {
            "sessionId": "one",
            "runKey": "run",
            "status": "running",
            "attempt": 1,
        }
        page = {
            "sessionId": "one",
            "after": 3,
            "events": [
                {
                    "seq": 1,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run",
                        "attempt": 4,
                        "toolId": "private-tool-call",
                        "toolTransport": "mcp",
                        "kind": "cua",
                        "status": "running",
                        "arguments": {"credential": "private-secret"},
                        "path": "C:/private/path",
                        "model": "private-model-text",
                        "toolName": "private-tool-name",
                    },
                },
                {
                    "seq": 2,
                    "type": "prompt.tool.updated",
                    "data": {
                        "runKey": "run",
                        "attempt": 4,
                        "toolId": "private-tool-call",
                        "toolTransport": "mcp",
                        "kind": "mcp",
                        "status": "running",
                        "result": "private-result",
                    },
                },
                {
                    "seq": 3,
                    "type": "dcc.mcp.tool",
                    "data": {
                        "runKey": "run",
                        "attempt": 4,
                        "tool": "private-dcc-tool-name",
                        "success": False,
                        "responseRequestIdSha256": "a" * 64,
                        "arguments": {"token": "private-token"},
                    },
                },
            ],
        }
        with patch.object(host, "_post", return_value=page):
            pending = host._pending_turn("run", [{"role": "user", "content": "ask", "id": "m"}])

        self.assertEqual(pending["phase"], "executing")
        self.assertEqual(len(pending["publicDetails"]), 2)
        self.assertEqual(pending["publicDetails"][0]["protocol"], "mcp")
        self.assertEqual(pending["publicDetails"][0]["kind"], "tool")
        self.assertEqual(pending["publicDetails"][0]["status"], "running")
        self.assertEqual(pending["publicDetails"][0]["attempt"], 4)
        self.assertEqual(pending["publicDetails"][1]["status"], "failed")
        for detail in pending["publicDetails"]:
            self.assertEqual(
                set(detail), {"kind", "status", "name", "protocol", "callId", "attempt"}
            )
            self.assertEqual(len(detail["callId"]), 64)
            self.assertNotIn("private", detail["callId"])
        self.assertNotIn("private", repr(pending))
        self.assertNotIn("credential", repr(pending))
        self.assertNotIn("path", repr(pending))
        self.assertNotIn("model", repr(pending))

    def test_pending_activity_ignores_other_runs_and_stale_attempts(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run-current"
        host._run_attempt = 2
        host._active_run = {
            "sessionId": "one",
            "runKey": "run-current",
            "status": "running",
        }
        page = {
            "sessionId": "one",
            "after": 3,
            "events": [
                {
                    "seq": 1,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run-old",
                        "attempt": 2,
                        "toolId": "old-call",
                        "toolTransport": "mcp",
                        "kind": "mcp",
                        "status": "running",
                    },
                },
                {
                    "seq": 2,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run-current",
                        "attempt": 1,
                        "toolId": "stale-call",
                        "toolTransport": "mcp",
                        "kind": "cua",
                        "status": "running",
                    },
                },
                {
                    "seq": 3,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run-current",
                        "attempt": 2,
                        "toolId": "current-call",
                        "toolTransport": "mcp",
                        "kind": "cua",
                        "status": "running",
                    },
                },
            ],
        }
        with patch.object(host, "_post", return_value=page):
            pending = host._pending_turn("run-current", [])

        self.assertEqual(pending["phase"], "executing")
        self.assertEqual(len(pending["publicDetails"]), 1)
        self.assertEqual(pending["publicDetails"][0]["protocol"], "cua")
        self.assertNotIn("old-call", repr(pending))
        self.assertNotIn("stale-call", repr(pending))

    def test_pending_activity_is_cleared_when_a_new_attempt_requires_refresh(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run-current"
        host._run_attempt = 1
        host._active_run = {"sessionId": "one", "runKey": "run-current", "status": "running"}
        page = {
            "sessionId": "one",
            "after": 2,
            "events": [
                {
                    "seq": 1,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run-current",
                        "attempt": 1,
                        "toolId": "call-a",
                        "toolTransport": "mcp",
                        "kind": "mcp",
                        "status": "running",
                    },
                },
                {
                    "seq": 2,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run-current",
                        "attempt": 2,
                        "toolId": "call-b",
                        "toolTransport": "mcp",
                        "kind": "mcp",
                        "status": "running",
                    },
                },
            ],
        }
        with patch.object(host, "_post", return_value=page):
            pending = host._pending_turn("run-current", [])

        self.assertNotIn("publicDetails", pending)
        self.assertNotIn("phase", pending)
        self.assertIsNotNone(host._refresh_run)

    def test_pending_activity_waits_for_approval_and_clears_on_terminal_event(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._active_run = {"sessionId": "one", "runKey": "run", "status": "running"}
        pages = [
            {
                "sessionId": "one",
                "after": 2,
                "events": [
                    {
                        "seq": 1,
                        "type": "prompt.tool.started",
                        "data": {
                            "runKey": "run",
                            "attempt": 1,
                            "toolId": "call-a",
                            "toolTransport": "mcp",
                            "kind": "cua",
                            "status": "running",
                        },
                    },
                    {
                        "seq": 2,
                        "type": "prompt.approval.requested",
                        "data": {
                            "runKey": "run",
                            "attempt": 1,
                            "approvalId": "approval-a",
                            "title": "private approval title",
                            "options": ["private option"],
                        },
                    },
                ],
            },
            {
                "sessionId": "one",
                "after": 4,
                "events": [
                    {
                        "seq": 3,
                        "type": "prompt.approval.resolved",
                        "data": {"runKey": "run", "attempt": 1, "approvalId": "approval-a"},
                    },
                    {
                        "seq": 4,
                        "type": "prompt.tool.started",
                        "data": {
                            "runKey": "run",
                            "attempt": 1,
                            "toolId": "call-b",
                            "toolTransport": "mcp",
                            "kind": "mcp",
                            "status": "running",
                        },
                    },
                ],
            },
            {
                "sessionId": "one",
                "after": 5,
                "events": [
                    {
                        "seq": 5,
                        "type": "prompt.tool.failed",
                        "data": {"runKey": "run", "attempt": 1, "toolId": "call-b"},
                    }
                ],
            },
        ]
        with patch.object(host, "_post", side_effect=pages):
            waiting = host._pending_turn("run", [])
            running = host._pending_turn("run", [])
            cleared = host._pending_turn("run", [])

        self.assertEqual(waiting["phase"], "waiting")
        self.assertNotIn("publicDetails", waiting)
        self.assertEqual(running["phase"], "executing")
        self.assertEqual(running["publicDetails"][0]["protocol"], "mcp")
        self.assertNotIn("phase", cleared)
        self.assertNotIn("publicDetails", cleared)

    def test_pending_activity_tolerates_missing_or_malformed_event_pages(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._active_run = {"sessionId": "one", "runKey": "run", "status": "running"}
        page = {"sessionId": "one", "after": 3, "events": [None, {"type": "unknown"}, {"data": []}]}
        with patch.object(host, "_post", return_value=page):
            pending = host._pending_turn("run", [])
        self.assertEqual(pending["key"], "run")
        self.assertNotIn("publicDetails", pending)

    def test_activity_token_rejects_unencodable_identifiers(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        self.assertIsNone(host._activity_token("run\ud800", 1, "toolId", "call-a"))
        self.assertIsNone(host._activity_token("run", 1, "toolId", "call\udcff"))

    def test_unencodable_tool_id_does_not_block_following_events(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._active_run = {"sessionId": "one", "runKey": "run", "status": "running"}
        page = {
            "sessionId": "one",
            "after": 2,
            "events": [
                {
                    "seq": 1,
                    "type": "prompt.tool.started",
                    "data": {
                        "runKey": "run",
                        "attempt": 1,
                        "toolId": "\ud800",
                        "toolTransport": "mcp",
                        "kind": "mcp",
                        "status": "running",
                    },
                },
                {
                    "seq": 2,
                    "type": "prompt.completed",
                    "data": {"runKey": "run", "attempt": 1},
                },
            ],
        }
        with patch.object(host, "_post", return_value=page):
            changed, refresh = host._consume_events("run", "one")

        self.assertFalse(changed)
        self.assertTrue(refresh)
        self.assertTrue(host._activity_stopped)

    def test_non_string_event_type_is_skipped_without_failing(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._active_run = {"sessionId": "one", "runKey": "run", "status": "running"}
        pages = [
            {
                "sessionId": "one",
                "after": 2,
                "events": [
                    {"seq": 1, "type": ["bad"], "data": {"runKey": "run", "attempt": 1}},
                    {"seq": 2, "type": {"bad": True}, "data": {"runKey": "run", "attempt": 1}},
                ],
            },
            {
                "sessionId": "one",
                "after": 3,
                "events": [
                    {"seq": 3, "type": "prompt.completed", "data": {"runKey": "run", "attempt": 1}},
                ],
            },
        ]
        with patch.object(host, "_post", side_effect=pages):
            changed, refresh = host._consume_events("run", "one")
            self.assertFalse(changed)
            self.assertFalse(refresh)
            self.assertEqual(host._event_cursor, 2)
            changed, refresh = host._consume_events("run", "one")
            self.assertFalse(changed)
            self.assertTrue(refresh)

    def test_approval_replay_at_limit_preserves_waiting_state(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._run_key = "run"
        host._run_attempt = 1
        for index in range(desktop._ACTIVITY_LIMIT):
            host._consume_activity_approval(
                "prompt.approval.requested", {"approvalId": f"approval-{index}"}
            )

        self.assertEqual(len(host._activity_approvals), desktop._ACTIVITY_LIMIT)
        self.assertEqual(host._activity_view(), {"phase": "waiting"})

        # Replaying an existing approval identifier at capacity must keep tracking active.
        host._consume_activity_approval("prompt.approval.requested", {"approvalId": "approval-0"})
        self.assertFalse(host._activity_stopped)
        self.assertEqual(len(host._activity_approvals), desktop._ACTIVITY_LIMIT)
        self.assertEqual(host._activity_view(), {"phase": "waiting"})

        # A distinct identifier beyond the limit still stops tracking.
        host._consume_activity_approval("prompt.approval.requested", {"approvalId": "approval-new"})
        self.assertTrue(host._activity_stopped)
        self.assertEqual(host._activity_view(), {})

    def test_progress_projects_public_activity_changes(self):
        host = DesktopSession("bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", "maya")
        host._port = 1234
        host._grant = "a" * 64
        host._session_id = "one"
        host._session_current = True
        host._run_key = "run"
        host._run_attempt = 1
        host._active_run = {
            "sessionId": "one",
            "runKey": "run",
            "status": "running",
            "attempt": 1,
        }
        page = {
            "sessionId": "one",
            "after": 1,
            "events": [
                {
                    "seq": 1,
                    "type": "dcc.mcp.tool",
                    "data": {
                        "runKey": "run",
                        "attempt": 1,
                        "requestId": "private-request-id",
                        "success": True,
                    },
                }
            ],
        }
        with patch.object(desktop, "desktop_endpoint", return_value=1234):
            with patch.object(host, "_post", return_value=page):
                result = host.call(
                    {"type": "progress", "sessionId": "one", "runKey": "run", "attempt": 1}
                )

        self.assertTrue(result["activityChanged"])
        self.assertEqual(result["phase"], "executing")
        self.assertEqual(len(result["publicDetails"]), 1)
        self.assertNotIn("private-request-id", repr(result))

    def test_progress_uses_idle_cursor_and_only_returns_changed_bound_text(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        host = DesktopSession(identity, "maya")
        idle = {
            "agent": {"id": "dcc-assistant"},
            "sessions": [{"id": "one", "agent_id": "dcc-assistant"}],
            "sessionId": "one",
            "messages": [],
            "runs": [],
            "after": 7,
        }
        running = {**idle, "runs": [{"runKey": "run-a", "status": "running"}]}
        first = {
            "sessionId": "one",
            "after": 8,
            "events": [
                {"seq": 8, "type": "prompt.delta", "data": {"runKey": "run-a", "delta": "你好"}},
            ],
        }
        second = {"sessionId": "one", "after": 9, "events": []}
        snapshot_events = {"sessionId": "one", "after": 7, "events": []}
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234):
            with patch.object(
                host,
                "_post",
                side_effect=[
                    {"grant": "a" * 64},
                    {**idle, "sessionId": None},
                    {"sessionId": "one"},
                    idle,
                    running,
                    snapshot_events,
                    first,
                    second,
                ],
            ) as post:
                self.assertTrue(host.call({"type": "read"})["connected"])
                host.call({"type": "createSession", "agentId": "dcc-assistant"})
                host.call({"type": "read"})
                view = host.call({"type": "read"})
                progress = host.call(
                    {
                        "type": "progress",
                        "sessionId": "one",
                        "runKey": "run-a",
                    }
                )
                unchanged = host.call(
                    {
                        "type": "progress",
                        "sessionId": "one",
                        "runKey": "run-a",
                    }
                )
        self.assertTrue(view["canCancel"])
        self.assertEqual(
            progress,
            {
                "instanceId": identity,
                "sessionId": "one",
                "runKey": "run-a",
                "text": "你好",
            },
        )
        self.assertEqual(
            unchanged,
            {
                "instanceId": identity,
                "sessionId": "one",
                "runKey": "run-a",
            },
        )
        event_posts = [call for call in post.call_args_list if call[0] and call[0][0] == "events"]
        self.assertNotIn("text", unchanged)
        self.assertEqual([call[0][1]["after"] for call in event_posts][-2:], [7, 8])

    def test_progress_refuses_mismatched_scope_and_unexpected_order(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        host = DesktopSession(identity, "maya")
        idle = {
            "agent": {"id": "dcc-assistant"},
            "sessions": [{"id": "one", "agent_id": "dcc-assistant"}],
            "sessionId": "one",
            "messages": [],
            "runs": [],
            "after": 4,
        }
        running = {**idle, "runs": [{"runKey": "run-a", "status": "running"}]}
        wrong_page = {
            "sessionId": "one",
            "after": 6,
            "events": [
                {"seq": 5, "type": "dcc.mcp.tool", "data": {"runKey": "run-a", "tool": "private"}},
                {"seq": 6, "type": "prompt.delta", "data": {"runKey": "run-b", "delta": "secret"}},
            ],
        }
        snapshot_events = {"sessionId": "one", "after": 4, "events": []}
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234):
            with patch.object(
                host,
                "_post",
                side_effect=[
                    {"grant": "a" * 64},
                    {**idle, "sessionId": None},
                    {"sessionId": "one"},
                    idle,
                    running,
                    snapshot_events,
                    wrong_page,
                ],
            ):
                host.call({"type": "read"})
                host.call({"type": "createSession", "agentId": "dcc-assistant"})
                host.call({"type": "read"})
                host.call({"type": "read"})
                self.assertIsNone(
                    host.call(
                        {
                            "type": "progress",
                            "sessionId": "other",
                            "runKey": "run-a",
                        }
                    )
                )
                self.assertIsNone(
                    host.call(
                        {
                            "type": "progress",
                            "sessionId": "one",
                            "runKey": "run-b",
                        }
                    )
                )
                result = host.call(
                    {
                        "type": "progress",
                        "sessionId": "one",
                        "runKey": "run-a",
                    }
                )
        self.assertEqual(
            result,
            {
                "instanceId": identity,
                "sessionId": "one",
                "runKey": "run-a",
                "refresh": True,
            },
        )
        self.assertNotIn("text", result)
        self.assertNotIn("secret", repr(result))
        self.assertIsNone(host._active_run)

    def test_progress_does_not_replay_old_events_on_a_new_run(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        host = DesktopSession(identity, "maya")
        idle = {
            "agent": {"id": "dcc-assistant"},
            "sessions": [{"id": "one", "agent_id": "dcc-assistant"}],
            "sessionId": "one",
            "messages": [],
            "runs": [],
            "after": 11,
        }
        running = {**idle, "runs": [{"runKey": "run-b", "status": "queued"}]}
        page = {
            "sessionId": "one",
            "after": 12,
            "events": [
                {"seq": 10, "type": "prompt.delta", "data": {"runKey": "run-a", "delta": "old"}},
                {"seq": 12, "type": "prompt.delta", "data": {"runKey": "run-b", "delta": "new"}},
            ],
        }
        snapshot_events = {"sessionId": "one", "after": 11, "events": []}
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234):
            with patch.object(
                host,
                "_post",
                side_effect=[
                    {"grant": "a" * 64},
                    {**idle, "sessionId": None},
                    {"sessionId": "one"},
                    idle,
                    running,
                    snapshot_events,
                    page,
                ],
            ) as post:
                host.call({"type": "read"})
                host.call({"type": "createSession", "agentId": "dcc-assistant"})
                host.call({"type": "read"})
                host.call({"type": "read"})
                result = host.call(
                    {
                        "type": "progress",
                        "sessionId": "one",
                        "runKey": "run-b",
                    }
                )
        self.assertEqual(result["text"], "new")
        self.assertNotIn("old", repr(result))
        event_posts = [call for call in post.call_args_list if call[0] and call[0][0] == "events"]
        self.assertEqual(event_posts[-1][0][1]["after"], 11)

    def test_progress_invalidates_after_cancel_endpoint_loss_and_close(self):
        identity = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        host = DesktopSession(identity, "maya")
        idle = {
            "agent": {"id": "dcc-assistant"},
            "sessions": [{"id": "one", "agent_id": "dcc-assistant"}],
            "sessionId": "one",
            "messages": [],
            "runs": [],
            "after": 0,
        }
        running = {**idle, "runs": [{"runKey": "run-a", "status": "running"}]}
        snapshot_events = {"after": 0, "events": []}
        with patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234):
            with patch.object(
                host,
                "_post",
                side_effect=[
                    {"grant": "a" * 64},
                    {**idle, "sessionId": None},
                    {"sessionId": "one"},
                    idle,
                    running,
                    snapshot_events,
                    {},
                    {},
                ],
            ):
                host.call({"type": "read"})
                host.call({"type": "createSession", "agentId": "dcc-assistant"})
                host.call({"type": "read"})
                host.call({"type": "cancel", "sessionId": "one", "runKey": "run-a"})
                self.assertIsNone(
                    host.call(
                        {
                            "type": "progress",
                            "sessionId": "one",
                            "runKey": "run-a",
                        }
                    )
                )
        self.assertIsNone(
            host.call(
                {
                    "type": "progress",
                    "sessionId": "one",
                    "runKey": "run-a",
                }
            )
        )
        with patch.object(host, "_post") as post:
            host._port = 1234
            host._grant = "a" * 64
            host._session_id = "one"
            host._session_current = True
            host._active_run = {"sessionId": "one", "runKey": "run-a", "status": "running"}
            host._event_cursor = 0
            with patch.object(desktop, "desktop_endpoint", side_effect=FileNotFoundError):
                self.assertIsNone(
                    host.call(
                        {
                            "type": "progress",
                            "sessionId": "one",
                            "runKey": "run-a",
                        }
                    )
                )
            self.assertIsNone(host._grant)
            self.assertIsNone(host._active_run)
            post.assert_not_called()
