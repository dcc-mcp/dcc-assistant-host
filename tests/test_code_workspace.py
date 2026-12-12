"""Desktop contracts for the optional 0.1.4 code workspace selection."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.desktop import DesktopSession  # noqa: E402

IDENTITY = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
WORKSPACE = "142aeb98-1234-4abc-8888-000000000001"


def snapshot(workspace=None, runs=None):
    result = {
        "agent": {"id": "dcc-assistant"},
        "sessions": [{"id": "one", "agent_id": "dcc-assistant"}],
        "sessionId": "one",
        "messages": [],
        "runs": runs or [],
        "after": 0,
        "composer": {
            "attachmentBytes": 4096,
            "imageBytes": 0,
            "skills": [],
        },
    }
    if workspace is not None:
        result["workspace"] = workspace
    return result


class CodeWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.host = DesktopSession(IDENTITY, "maya")
        self.endpoint = patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234)
        self.endpoint.start()
        self.addCleanup(self.endpoint.stop)

    def connect(self, workspace=None):
        selected = (workspace or {}).get("selected")
        with patch.object(
            self.host,
            "_post",
            side_effect=[
                {"grant": "a" * 64},
                {**snapshot(), "sessionId": None},
                {"sessionId": "one"},
                snapshot(workspace),
            ],
        ):
            self.host.call({"type": "read"})
            self.host.call({"type": "createSession", "agentId": "dcc-assistant"})
            self.assertTrue(self.host.call({"type": "read"})["connected"])
        return selected

    def test_only_verified_top_level_workspace_is_projected(self):
        selected = {"id": WORKSPACE, "label": "项目"}
        with patch.object(
            self.host,
            "_post",
            side_effect=[
                {"grant": "a" * 64},
                snapshot({"supported": False, "selected": selected}),
                snapshot({"supported": True, "selected": {"id": WORKSPACE, "label": "../x"}}),
                snapshot({"supported": True, "selected": selected, "secret": "x"}),
            ],
        ):
            self.assertNotIn("workspace", self.host.call({"type": "read"}))
            self.assertNotIn("workspace", self.host.call({"type": "read"}))
            view = self.host.call({"type": "read"})
        self.assertEqual(view["workspace"], {"supported": True, "selected": selected})

    def test_workspace_operations_use_sixty_second_writes_and_reread(self):
        self.connect(
            {
                "supported": True,
                "progressAttempts": True,
                "selected": {"id": WORKSPACE, "label": "项目"},
            }
        )
        updated = snapshot({"supported": True})
        with patch.object(
            self.host,
            "_post",
            side_effect=[
                {},
                snapshot({"supported": True, "selected": {"id": WORKSPACE, "label": "项目"}}),
                {},
                updated,
            ],
        ) as post:
            chosen = self.host.call({"type": "chooseWorkspace", "sessionId": "one"})
            cleared = self.host.call(
                {
                    "type": "clearWorkspace",
                    "sessionId": "one",
                    "workspaceId": WORKSPACE,
                }
            )
        self.assertEqual(post.call_args_list[0][0], ("chooseWorkspace", {"sessionId": "one"}))
        self.assertEqual(post.call_args_list[0][1], {"timeout": 60})
        self.assertEqual(
            post.call_args_list[2][0],
            ("clearWorkspace", {"sessionId": "one", "workspaceId": WORKSPACE}),
        )
        self.assertEqual(post.call_args_list[2][1], {"timeout": 60})
        self.assertEqual(chosen["workspace"]["selected"]["id"], WORKSPACE)
        self.assertEqual(cleared["workspace"], {"supported": True})

    def test_send_attaches_workspace_only_in_coding_mode(self):
        self.connect({"supported": True, "selected": {"id": WORKSPACE, "label": "项目"}})
        self.host._handoff_version = 1
        context = {
            "referenceSessionIds": [],
            "skillIds": [],
            "attachments": [],
            "workspaceId": WORKSPACE,
        }
        with patch.object(self.host, "_post", return_value={}) as post:
            with self.assertRaises(ValueError):
                self.host.call(
                    {"type": "send", "sessionId": "one", "text": "hi", "context": context}
                )
            self.host.call(
                {
                    "type": "send",
                    "sessionId": "one",
                    "text": "hi",
                    "mode": "coding",
                    "context": context,
                }
            )
            handoff = dict(context, handoffTargetId=WORKSPACE)
            with self.assertRaises(ValueError):
                self.host.call(
                    {
                        "type": "send",
                        "sessionId": "one",
                        "text": "hi",
                        "mode": "coding",
                        "context": handoff,
                    }
                )
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args[0][1]["context"]["workspaceId"], WORKSPACE)
        self.assertEqual(post.call_args[0][1]["context"]["referenceSessionIds"], [])

    def test_sending_with_a_stale_workspace_or_session_is_refused(self):
        self.connect({"supported": True, "selected": {"id": WORKSPACE, "label": "项目"}})
        context = {
            "referenceSessionIds": [],
            "skillIds": [],
            "attachments": [],
            "workspaceId": "142aeb98-1234-4abc-8888-000000000002",
        }
        with patch.object(self.host, "_post") as post:
            with self.assertRaises(RuntimeError):
                self.host.call(
                    {
                        "type": "send",
                        "sessionId": "one",
                        "text": "hi",
                        "mode": "coding",
                        "context": context,
                    }
                )
            self.host._session_current = False
            with self.assertRaises(RuntimeError):
                self.host.call(
                    {
                        "type": "send",
                        "sessionId": "one",
                        "text": "hi",
                        "mode": "coding",
                        "context": dict(context, workspaceId=WORKSPACE),
                    }
                )
        post.assert_not_called()

    def test_progress_attempt_does_not_merge_a_previous_attempt(self):
        self.connect({"supported": True, "progressAttempts": True})
        self.host._session_current = True
        self.host._active_run = {
            "sessionId": "one",
            "runKey": "run",
            "status": "running",
            "attempt": 2,
        }
        self.host._run_key = "run"
        self.host._run_attempt = 2
        self.host._event_cursor = 0
        self.host._cursor_trusted = True
        self.assertIsNone(
            self.host.call(
                {
                    "type": "progress",
                    "sessionId": "one",
                    "runKey": "run",
                    "attempt": 1,
                }
            )
        )

    def test_progress_refresh_is_not_matched_to_a_different_attempt(self):
        self.connect({"supported": True, "progressAttempts": True})
        self.host._session_current = True
        self.host._refresh_run = {
            "sessionId": "one",
            "runKey": "run",
            "status": "running",
            "attempt": 2,
        }
        # A stale attempt must not consume the pending refresh.
        self.assertIsNone(
            self.host.call(
                {
                    "type": "progress",
                    "sessionId": "one",
                    "runKey": "run",
                    "attempt": 1,
                }
            )
        )
        self.assertEqual(self.host._refresh_run["attempt"], 2)
        # The matching attempt consumes it and reports a refresh.
        result = self.host.call(
            {
                "type": "progress",
                "sessionId": "one",
                "runKey": "run",
                "attempt": 2,
            }
        )
        self.assertEqual(result["refresh"], True)
        self.assertIsNone(self.host._refresh_run)


class WorkspaceContractTest(unittest.TestCase):
    def test_no_absolute_paths_or_credentials_reach_the_view(self):
        with tempfile.TemporaryDirectory() as directory:
            descriptor = Path(directory) / "run" / "assistant-v1.json"
            descriptor.parent.mkdir()
            descriptor.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "endpoint": "http://127.0.0.1:1234/assistant/v1",
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, CUEMESH_HOME=directory):
                self.assertEqual(desktop.desktop_endpoint(), 1234)


INSPECTION_SKILLS = [
    {"id": "maya-scene-context", "label": "场景层级", "inspection": "structure"},
    {"id": "maya-model-views", "label": "模型多视图", "inspection": "modelViews"},
    {"id": "maya-scene", "label": "普通场景"},
]


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.host = DesktopSession(IDENTITY, "maya")
        self.endpoint = patch("dcc_assistant_host.desktop.desktop_endpoint", return_value=1234)
        self.endpoint.start()
        self.addCleanup(self.endpoint.stop)

    def connect(self):
        empty = snapshot()
        empty["composer"]["skills"] = INSPECTION_SKILLS
        with patch.object(
            self.host,
            "_post",
            side_effect=[
                {"grant": "a" * 64},
                {**empty, "sessionId": None},
                {"sessionId": "one"},
                empty,
            ],
        ):
            self.host.call({"type": "read"})
            self.host.call({"type": "createSession", "agentId": "dcc-assistant"})
            view = self.host.call({"type": "read"})
        self.assertEqual(
            [item["inspection"] for item in view["composer"]["skills"][:2]],
            ["structure", "modelViews"],
        )
        self.assertNotIn("inspection", view["composer"]["skills"][2])

    def send(self, skill_id, inspection, attachments=None, handoff=False):
        context = {
            "referenceSessionIds": [],
            "skillIds": [skill_id],
            "attachments": attachments or [],
            "inspection": inspection,
        }
        if handoff:
            context["handoffTargetId"] = "142aeb98-1234-4abc-8888-000000000009"
        return self.host.call(
            {
                "type": "send",
                "sessionId": "one",
                "text": "inspect",
                "mode": "coding",
                "context": context,
            }
        )

    def test_dag_paths_survive_in_simple_mode_without_a_workspace(self):
        self.connect()
        context = {
            "referenceSessionIds": [],
            "skillIds": ["maya-scene-context"],
            "attachments": [],
            "inspection": {"nodeName": "|Props|char:道具", "attribute": "clearance"},
        }
        with patch.object(self.host, "_post", return_value={}) as post:
            self.host.call(
                {"type": "send", "sessionId": "one", "text": "inspect", "context": context}
            )
            self.assertEqual(post.call_args[0][1]["context"], context)
            for invalid in ("|Props||Cube", "foo:", "|", "|Roof;cmd", "a.b", "root|*"):
                with self.assertRaises(ValueError):
                    self.send("maya-scene-context", {"nodeName": invalid})
            self.assertEqual(post.call_count, 1)

    def test_structure_inspection_is_projected_as_structured_context(self):
        self.connect()
        self.host._handoff_version = 1
        with patch.object(self.host, "_post", return_value={}) as post:
            self.send("maya-scene-context", {"nodeName": "pCube1", "attribute": "translateX"})
            self.send("maya-scene-context", {})
        contexts = [call[0][1]["context"] for call in post.call_args_list]
        self.assertEqual(
            contexts[0]["inspection"], {"nodeName": "pCube1", "attribute": "translateX"}
        )
        self.assertNotIn("inspection", contexts[1])
        self.assertEqual(contexts[1]["skillIds"], ["maya-scene-context"])

    def test_model_views_rejects_an_image_attachment(self):
        self.connect()
        image = {
            "name": "view.png",
            "mimeType": "image/png",
            "encoding": "base64",
            "data": "YWJj",
        }
        with patch.object(self.host, "_post") as post:
            with self.assertRaises(ValueError):
                self.send("maya-model-views", {"nodeName": "pCube1"}, attachments=[image])
            self.send("maya-model-views", {"nodeName": "pCube1"})
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args[0][1]["context"]["inspection"], {"nodeName": "pCube1"})

    def test_inspection_rejects_unsafe_or_unsupported_values(self):
        self.connect()
        invalid = (" pCube1", "pCube1 ", "pCube*", "a/b", "a\\b", "../x", "a;b", "x\n")
        with patch.object(self.host, "_post") as post:
            for value in invalid:
                with self.assertRaises(ValueError):
                    self.send("maya-scene-context", {"nodeName": value})
            with self.assertRaises(ValueError):
                self.send("maya-scene-context", {"nodeName": "x" * 513})
            with self.assertRaises(ValueError):
                self.send("maya-model-views", {"attribute": "translateX"})
            with self.assertRaises((ValueError, RuntimeError)):
                self.send("maya-scene", {"nodeName": "pCube1"})
            with self.assertRaises((ValueError, RuntimeError)):
                self.send("maya-scene-context", {"unknown": "x"})
        post.assert_not_called()

    def test_handoff_and_stale_skills_never_carry_inspection(self):
        self.connect()
        self.host._handoff_version = 1
        with patch.object(
            self.host,
            "_post",
            return_value={
                "status": "delivered",
                "handoffId": "142aeb98-1234-4abc-8888-00000000000a",
                "sha256": "a" * 64,
            },
        ):
            with self.assertRaises(ValueError):
                self.send(
                    "maya-scene-context",
                    {"nodeName": "pCube1"},
                    handoff=True,
                )
        with patch.object(self.host, "_post") as post:
            with self.assertRaises(RuntimeError):
                self.host._session_current = False
                self.send("maya-scene-context", {"nodeName": "pCube1"})
        post.assert_not_called()
