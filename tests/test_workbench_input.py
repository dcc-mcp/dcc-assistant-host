"""Synthetic workbench grants, frames and receipts. No application, audio or filesystem access."""

import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import bundle, desktop, workbench_input  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402

INSTANCE = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
FRAME = "d0cc63a4-34c8-4395-a209-4cdf88b36533"
RECORDING = "a53a161c-a601-4c94-ab43-bb7db64ebec0"
OTHER = "0f52d129-20e9-4c86-a4cf-f4e270250fc3"
GRANT = "a" * 64
PIN = bundle.Release("fixture", "b" * 64)
HINT = {
    "version": 1,
    "hostPid": os.getpid(),
    "dccType": "maya",
    "instanceId": INSTANCE,
    "webSha256": PIN.sha256,
    "port": 45678,
}
CAPS = {"folder": True, "languages": ["en-US", "zh-CN"]}
ACTIONS = ("capabilities", "pickFolder", "start", "read", "finish", "cancel")


def wire(action, **patches):
    request = {
        "version": 1,
        "port": HINT["port"],
        "webSha256": PIN.sha256,
        "frameId": FRAME,
        "action": action,
    }
    if action in ("start", "read", "finish", "cancel"):
        request["recordingId"] = RECORDING
    if action == "start":
        request["language"] = "zh-CN"
    return {**request, **patches}


def intent(action, **patches):
    return {"type": "workbenchInput", "request": wire(action, **patches)}


def voice(state="listening", **patches):
    return {"recordingId": RECORDING, "state": state, "text": "", "partial": "", **patches}


def bad_requests():
    for action in ACTIONS:
        valid = wire(action)
        for key in valid:
            yield {k: v for k, v in valid.items() if k != key}
        for key in ("command", "sessionId", "grant", "token", "authorization", "path", "url"):
            yield {**valid, key: "private"}
        if action != "start":
            yield dict(valid, language="zh-CN")
        if action in ("capabilities", "pickFolder"):
            yield dict(valid, recordingId=RECORDING)
    for key, values in (
        ("version", (True, 1.0, "1", 2)),
        ("port", (False, 0, -1, 65536, "45678", 45678.0)),
        ("webSha256", (None, 42, "g" * 64, PIN.sha256.upper(), PIN.sha256 + "\n")),
        ("language", (None, [], "zh", "en-us", "ja-JP")),
        ("action", (None, [], "dictation", "pick_folder", "tauri", "start\n")),
    ):
        for value in values:
            yield {**wire("start"), key: value}
    for key in ("frameId", "recordingId"):
        for value in (
            None,
            True,
            FRAME.upper(),
            FRAME + "\n",
            FRAME.replace("-", ""),
            FRAME.replace("-4395", "-1395"),
            FRAME.replace("-a209", "-c209"),
            "00000000-0000-4000-8000-000000000000",
        ):
            yield {**wire("start"), key: value}


class ContractTests(unittest.TestCase):
    def test_only_exact_flat_objects_and_canonical_ids(self):
        for action in ACTIONS:
            request = wire(action)
            self.assertEqual(workbench_input.checked_payload(request), request)
            self.assertIsNot(workbench_input.checked_payload(request), request)
        for port in (1, 65535):
            self.assertEqual(workbench_input.checked_payload(wire("read", port=port))["port"], port)
        for invalid in (None, False, "private", [], *bad_requests()):
            with self.subTest(request=invalid), self.assertRaises(ValueError):
                workbench_input.checked_payload(invalid)

    def test_directory_is_a_single_native_choice_not_a_path_api(self):
        request = wire("pickFolder")
        for path in (None, "C:\\工作目录\\资源", "d:/local/Project A"):
            data = {"directory": path}
            self.assertEqual(workbench_input.receipt(request, data), data)
        invalid = [
            "",
            [],
            False,
            "/tmp",
            "file:///C:/data",
            r"\\server\share",
            r"\\?\C:\data",
            r"\\.\pipe\folder",
            "//?/C:/temp",
            "C:relative",
            "C:/a/../b",
            "C:/a/./b",
            "C:/a/.. /b",
            "C:/a:b",
            "C:/a/b::$DATA",
            "C:/name\x00",
            "C:/name\r",
            "C:/name\x7f",
            "C:/name\u0085",
            "C:/foo.",
            "C:/foo ",
            "C:/foo//bar",
            "C:/nul.txt",
            "C:/COM1",
            "C:/com0",
            "C:/a/LPT9.log",
            "C:/aux/a",
            "C:/CON .txt",
            "C:/ab*",
            "C:/\ud800",
            "C:/" + "🎤" * 2047,
        ]
        for path in invalid:
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                workbench_input.receipt(request, {"directory": path})
        for data in ({}, {"directory": None, "files": []}, {"directory": "C:/work", "token": 1}):
            with self.assertRaises(RuntimeError):
                workbench_input.receipt(request, data)

    def test_receipts_reject_extra_identity_fields_malformed_values_and_long_utf16(self):
        for data in (
            None,
            {},
            {**CAPS, "folder": 1},
            {**CAPS, "url": "private"},
            *({**CAPS, "languages": langs} for langs in ("zh-CN", [[]], ["zh-CN"] * 2, ["en"])),
        ):
            with self.assertRaises(RuntimeError):
                workbench_input.receipt(wire("capabilities"), data)
        for data in (
            voice(recordingId=OTHER),
            voice(sessionId=FRAME),
            voice(instanceId=INSTANCE),
            voice(grant=GRANT),
            voice(state=[]),
            voice(state="unknown"),
            voice(partial=None),
            voice(text="🎤" * 4097),
            voice(partial="\ud800"),
            voice(error="bad"),
            voice("error", error="C:/secret"),
            voice("cancelled", error="bad\n"),
            voice("error", error=None),
            voice("error", error="x" * 65),
            {k: v for k, v in voice().items() if k != "partial"},
        ):
            with self.assertRaises(RuntimeError):
                workbench_input.receipt(wire("read"), data)
        for state in ("error", "cancelled"):
            result = workbench_input.receipt(
                wire("read"), voice(state, text="private", partial="draft", error="no_recognizer")
            )
            self.assertEqual(result, voice(state, error="no_recognizer"))
        with self.assertRaises(RuntimeError):
            workbench_input.receipt(wire("cancel"), voice(text="unconfirmed transcript"))


class NativeInputTests(unittest.TestCase):
    def setUp(self):
        self.host = desktop.DesktopSession(INSTANCE, "maya")
        self.snapshot = {
            "agent": {"id": "lead"},
            "sessions": [],
            "sessionId": None,
            "runs": [],
            "messages": [],
            "workbench": dict(HINT),
        }
        self.calls = []
        self.responses = {
            "capabilities": CAPS,
            "pickFolder": {"directory": "C:/picked"},
            "start": voice("starting"),
            "read": voice(partial="hello"),
            "finish": voice("ended", text="hello"),
            "cancel": voice("cancelled"),
        }
        self.status = 200
        self.after_post = None
        self.endpoint = self.use(
            patch.object(desktop, "desktop_endpoint", return_value=(12345, "a"))
        )
        self.owner = self.use(
            patch.object(desktop, "_workbench_endpoint", return_value=(789, "local", "a"))
        )
        self.listeners = self.use(
            patch.object(desktop, "_desktop_owns_listeners", return_value=True)
        )
        self.use(patch.object(bundle, "PIN", PIN))
        self.use(patch.object(desktop, "_start_packaged_service", side_effect=AssertionError))
        self.use(patch.object(desktop.http.client, "HTTPConnection", side_effect=self.connection))

    def use(self, hook):
        self.addCleanup(hook.stop)
        return hook.start()

    def connection(self, address, port, timeout):
        self.assertEqual((address, port), ("127.0.0.1", 12345))
        connection = Mock()

        def post(method, path, body, headers):
            self.assertEqual((method, path), ("POST", "/assistant/v1"))
            envelope = json.loads(body)
            operation, payload = envelope["operation"], envelope["payload"]
            self.calls.append((operation, payload))
            if operation != "bootstrap":
                self.assertEqual(headers["Authorization"], "Bearer " + GRANT)
            if operation == "workbenchInput":
                self.assertNotIn("sessionId", payload)
                self.assertNotIn(GRANT, str(payload))
                if self.after_post:
                    self.after_post(payload)
                data = self.responses[payload["action"]]
            else:
                data = {
                    "bootstrap": {"grant": GRANT},
                    "getSnapshot": self.snapshot,
                    "open": {},
                    "create": {"sessionId": "session"},
                    "revoke": {},
                }[operation]
            response = connection.getresponse.return_value
            response.status = self.status if operation == "workbenchInput" else 200
            if isinstance(data, Exception):
                raise data
            response.read.return_value = json.dumps(
                {"version": 1, "ok": True, "data": data}
            ).encode()

        connection.request.side_effect = post
        return connection

    def read(self):
        return self.host.call({"type": "read"})

    def send(self, action, **changes):
        return self.host.call(intent(action, **changes))

    def connect(self):
        self.assertEqual(self.read()["workbench"], HINT)
        self.assertEqual(self.send("capabilities"), CAPS)

    def posted(self):
        return [data["action"] for op, data in self.calls if op == "workbenchInput"]

    def bridge(self):
        self.context = SimpleNamespace(instance_id=INSTANCE, dcc="maya")
        bridge = WebBridge(
            Mock(is_loading=False, current_url=""),
            "",
            INSTANCE,
            self.host,
            lambda: self.context,
            "maya",
        )
        self.addCleanup(bridge._worker.shutdown, wait=True)
        self.addCleanup(bridge.close)
        self.assertTrue(bridge.ready(bridge._nonce))
        return bridge

    def test_only_the_advertised_frame_can_start_pick_and_complete_a_recording(self):
        self.connect()
        self.assertEqual(self.send("pickFolder"), {"directory": "C:/picked"})
        self.responses["pickFolder"] = {"directory": None}
        self.assertEqual(self.send("pickFolder"), {"directory": None})
        self.assertEqual(self.send("start"), voice("starting"))
        self.read()
        self.assertEqual(self.send("read"), voice(partial="hello"))
        self.assertEqual(self.send("finish"), voice("ended", text="hello"))
        with self.assertRaises(RuntimeError):
            self.send("read")
        self.assertEqual(
            [p for op, p in self.calls if op == "workbenchInput"],
            [
                wire(action)
                for action in (
                    "capabilities",
                    "pickFolder",
                    "pickFolder",
                    "start",
                    "read",
                    "finish",
                )
            ],
        )
        self.assertIsNone(self.host._session_id)
        self.assertIsNone(self.host._dictation_recording)

    def test_older_worker_without_optional_module_keeps_the_hint_and_existing_routes(self):
        missing = ModuleNotFoundError(
            "optional module missing", name="dcc_assistant_host.workbench_input"
        )
        with patch.object(desktop, "import_module", side_effect=missing):
            self.host = desktop.DesktopSession(INSTANCE, "maya")
            bridge = self.bridge()
        self.assertEqual(self.read()["workbench"], HINT)
        self.assertIsNone(bridge.submit(intent("capabilities"), bridge._nonce))
        self.assertNotIn("      workbenchInput,", bridge.bootstrap_script())
        self.assertIsNone(self.host.workbench_input_generation())
        self.assertEqual(self.posted(), [])

    def test_snapshot_cannot_bind_a_new_bearer_during_the_native_owner_check(self):
        def change(*_):
            self.host._grant = "f" * 64
            return True

        self.listeners.side_effect = change
        self.assertNotIn("workbench", self.read())
        self.assertIsNone(self.host.workbench_input_generation())
        with self.assertRaises(RuntimeError):
            self.send("capabilities")
        self.assertEqual(self.posted(), [])

    def test_cancel_denial_prevents_a_following_session_write_with_an_expired_grant(self):
        self.connect()
        self.send("start")
        self.status = 403
        with self.assertRaises(RuntimeError):
            self.host.call({"type": "createSession", "agentId": "lead"})
        self.assertEqual(self.calls[-1], ("workbenchInput", wire("cancel")))
        self.assertIsNone(self.host._grant)

    def test_no_session_or_pending_or_missing_binding_can_authorize_input(self):
        with self.assertRaises(RuntimeError):
            self.send("capabilities")
        for patching in (
            {"sessionId": "unexpected"},
            {"sessions": [{"id": "s", "agent_id": "lead"}]},
            {"runs": [{"status": "running"}]},
            {"pending": {}},
            {"workbench": None},
        ):
            original = self.snapshot
            self.snapshot = {**original, **patching}
            self.read()
            with self.assertRaises(RuntimeError):
                self.send("capabilities")
            self.snapshot = original
        self.read()
        for action in ACTIONS[1:]:
            with self.assertRaises(RuntimeError):
                self.send(action)
        self.assertEqual(self.posted(), [])

    def test_bound_capabilities_are_private_and_cannot_be_escalated_by_a_returned_value(self):
        self.read()
        self.responses["capabilities"] = {"folder": False, "languages": ["en-US"]}
        value = self.send("capabilities")
        value["folder"] = True
        value["languages"].append("zh-CN")
        for action in ("pickFolder", "start", "read", "cancel"):
            with self.assertRaises(RuntimeError):
                self.send(action)
        self.send("start", language="en-US")
        for action in ("start", "pickFolder", "capabilities"):
            with self.assertRaises(RuntimeError):
                self.send(action)
        for action in ("read", "finish", "cancel"):
            for wrong in (
                {"frameId": OTHER},
                {"recordingId": OTHER},
                {"port": 1},
                {"webSha256": "c" * 64},
            ):
                with self.assertRaises(RuntimeError):
                    self.send(action, **wrong)
        self.assertEqual(self.posted(), ["capabilities", "start"])
        self.assertEqual(self.send("cancel"), voice("cancelled"))
        self.host.close()
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel"])

    def test_every_call_rechecks_both_listeners_before_and_after_the_broker(self):
        self.connect()
        self.listeners.reset_mock()
        self.send("pickFolder")
        self.assertEqual(self.listeners.call_count, 2)
        self.listeners.assert_called_with(12345, 45678, 789)
        self.listeners.return_value = False
        with self.assertRaises(RuntimeError):
            self.send("start")
        self.assertEqual(self.posted(), ["capabilities", "pickFolder"])
        self.listeners.return_value = True
        with self.assertRaises(RuntimeError):
            self.send("start")

    def test_descriptor_or_listener_replacement_during_selection_drops_the_reply(self):
        for target, value in (
            (self.endpoint, (12345, "b")),
            (self.endpoint, (4567, "new")),
            (self.owner, (789, "local", "b")),
            (self.owner, (999, "local", "a")),
            (self.listeners, False),
        ):
            with self.subTest(value=value):
                self.connect()
                before = len(self.calls)
                previous = target.return_value
                self.after_post = lambda _: setattr(target, "return_value", value)
                with self.assertRaises(RuntimeError):
                    self.send("pickFolder")
                self.assertEqual(self.calls[before:], [("workbenchInput", wire("pickFolder"))])
                self.assertIsNone(self.host.workbench_input_generation())
                target.return_value = previous
                self.after_post = None

    def test_no_bearer_transfer_or_replay_after_loss_of_authorization(self):
        self.connect()
        self.send("start")
        self.endpoint.return_value = (12345, "replacement")
        with self.assertRaises(RuntimeError):
            self.send("read")
        self.assertEqual(self.posted(), ["capabilities", "start"])
        self.endpoint.return_value = (12345, "a")
        self.connect()
        self.status = 401
        with self.assertRaises(desktop._DesktopRejected):
            self.send("start")
        self.assertIsNone(self.host._grant)
        self.assertIsNone(self.host.workbench_input_generation())
        self.assertEqual(self.posted(), ["capabilities", "start", "capabilities", "start"])

    def test_close_and_session_transition_release_only_the_original_draft(self):
        self.connect()
        self.send("start")
        self.host.call({"type": "openSession", "sessionId": "ordinary"})
        self.assertEqual(
            self.calls[-2:],
            [("workbenchInput", wire("cancel")), ("open", {"sessionId": "ordinary"})],
        )
        with self.assertRaises(RuntimeError):
            self.send("read")
        self.host.close()
        self.host.close()
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel"])

    def test_close_cancels_even_when_still_finishing_and_survives_a_lost_cancel_reply(self):
        self.connect()
        self.send("start")
        self.responses["finish"] = voice("finishing")
        self.send("finish")
        self.responses["cancel"] = OSError("private")
        self.host.close()
        self.assertEqual(self.calls[-2:], [("workbenchInput", wire("cancel")), ("revoke", {})])
        self.assertIsNone(self.host.workbench_input_generation())

    def test_failed_cancel_preserves_target_for_later_cancel_or_close(self):
        self.connect()
        self.send("start")
        self.responses["cancel"] = OSError("transient")
        with self.assertRaisesRegex(RuntimeError, "^Workbench input failed$"):
            self.send("cancel")
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel"])
        self.assertIsNotNone(self.host.workbench_input_generation())
        self.responses["cancel"] = voice("cancelled")
        self.assertEqual(self.send("cancel"), voice("cancelled"))
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel", "cancel"])
        self.host.close()
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel", "cancel"])

        self.host = desktop.DesktopSession(INSTANCE, "maya")
        self.connect()
        self.send("start")
        self.responses["cancel"] = OSError("transient")
        with self.assertRaisesRegex(RuntimeError, "^Workbench input failed$"):
            self.send("cancel")
        self.host.close()
        self.assertEqual(self.calls[-2:], [("workbenchInput", wire("cancel")), ("revoke", {})])

    def test_ambiguous_start_is_never_retried_and_is_cancelled_once(self):
        for response in (OSError("private"), voice(recordingId=OTHER), voice(text=GRANT)):
            with self.subTest(response=type(response)):
                self.connect()
                self.responses["start"] = response
                with self.assertRaisesRegex(RuntimeError, "^Workbench input failed$"):
                    self.send("start")
                self.assertEqual(self.posted()[-3:], ["capabilities", "start", "cancel"])
                with self.assertRaises(RuntimeError):
                    self.send("read")
                self.assertIsNone(self.host.workbench_input_generation())

    def test_binding_does_not_survive_a_failed_read_a_new_agent_or_returning_to_the_old_agent(self):
        self.connect()
        self.send("start")
        self.snapshot["agent"] = {"id": "other"}
        self.read()
        self.assertEqual(self.posted()[-1], "cancel")
        self.snapshot["agent"] = {"id": "lead"}
        self.read()
        with self.assertRaises(RuntimeError):
            self.send("read")
        self.send("capabilities")
        with patch.object(self.host, "_post", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(RuntimeError):
                self.read()
        self.assertIsNone(self.host.workbench_input_generation())

    def test_document_gate_queues_only_exact_detached_requests(self):
        bridge = self.bridge()
        nonce = bridge._nonce
        self.assertIsNone(bridge.submit(intent("capabilities"), nonce))
        self.connect()
        for request in bad_requests():
            with self.subTest(request=request):
                self.assertIsNone(
                    bridge.submit({"type": "workbenchInput", "request": request}, nonce)
                )
                with self.assertRaises(ValueError):
                    self.host.call({"type": "workbenchInput", "request": request})
        for bad in ({"type": "workbenchInput"}, {**intent("start"), "sessionId": FRAME}):
            self.assertIsNone(bridge.submit(bad, nonce))
            with self.assertRaises(ValueError):
                self.host.call(bad)
        self.assertIsNone(bridge.submit(intent("pickFolder"), "wrong"))
        release = threading.Event()
        self.addCleanup(release.set)
        bridge._worker.submit(release.wait, 3)
        original = intent("pickFolder")
        ticket = bridge.submit(original, nonce)
        original["request"]["path"] = "C:/private"
        release.set()
        bridge._requests[ticket].result(timeout=3)
        self.assertEqual(self.calls[-1], ("workbenchInput", wire("pickFolder")))
        self.assertEqual(
            bridge.collect(ticket, nonce), {"status": "ok", "value": {"directory": "C:/picked"}}
        )
        self.assertEqual(bridge.collect(ticket, nonce), {"status": "failed"})

    def test_queued_requests_and_completed_tickets_cannot_move_to_a_new_grant(self):
        self.connect()
        bridge = self.bridge()
        nonce = bridge._nonce
        done = bridge.submit(intent("pickFolder"), nonce)
        bridge._requests[done].result(timeout=3)
        release = threading.Event()
        self.addCleanup(release.set)
        bridge._worker.submit(release.wait, 3)
        queued = bridge.submit(intent("start"), nonce)
        self.host._grant = "d" * 64
        release.set()
        self.assertIsNotNone(bridge._requests[queued].exception(timeout=3))
        for ticket in (done, queued):
            self.assertEqual(bridge.collect(ticket, nonce), {"status": "failed"})
        self.assertEqual(self.posted(), ["capabilities", "pickFolder"])

    def test_frame_replacement_and_identity_loss_invalidate_an_uncollected_directory(self):
        self.connect()
        bridge = self.bridge()
        for change in ("frame", "registration"):
            ticket = bridge.submit(
                intent("pickFolder", frameId=FRAME if change == "frame" else OTHER), bridge._nonce
            )
            bridge._requests[ticket].result(timeout=3)
            if change == "frame":
                self.send("capabilities", frameId=OTHER)
            else:
                self.context.instance_id = OTHER
            self.assertEqual(bridge.collect(ticket, bridge._nonce), {"status": "failed"})

    def test_document_reset_stops_live_recording_before_a_new_handshake(self):
        self.connect()
        bridge = self.bridge()
        old = bridge._nonce
        ticket = bridge.submit(intent("start"), old)
        bridge._requests[ticket].result(timeout=3)
        bridge._reset()
        bridge._worker.submit(lambda: None).result(timeout=3)
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel"])
        self.assertEqual(bridge.collect(ticket, old), {"status": "failed"})
        self.assertTrue(bridge.ready(bridge._nonce))
        self.assertIsNone(bridge.submit(intent("read"), bridge._nonce))

    def test_registration_loss_while_waiting_cannot_be_undone_by_restoring_the_same_id(self):
        self.connect()
        bridge = self.bridge()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def blocked(payload):
            if payload["action"] == "start":
                entered.set()
                release.wait(3)

        self.after_post = blocked
        ticket = bridge.submit(intent("start"), bridge._nonce)
        self.assertTrue(entered.wait(2))
        self.context.instance_id = OTHER
        self.assertEqual(bridge.collect(ticket, bridge._nonce), {"status": "pending"})
        self.context.instance_id = INSTANCE
        release.set()
        bridge._worker.submit(lambda: None).result(timeout=3)
        self.assertEqual(bridge.collect(ticket, bridge._nonce), {"status": "failed"})
        self.assertEqual(self.posted(), ["capabilities", "start", "cancel"])

    def test_new_frame_retires_an_abandoned_recording_and_cannot_recover_its_text(self):
        self.connect()
        self.send("start")
        bridge = self.bridge()
        pending = bridge.submit(intent("read"), bridge._nonce)
        bridge._requests[pending].result(timeout=3)
        self.assertEqual(self.send("capabilities", frameId=OTHER), CAPS)
        self.assertEqual(self.calls[-2], ("workbenchInput", wire("cancel")))
        self.assertEqual(self.calls[-1], ("workbenchInput", wire("capabilities", frameId=OTHER)))
        self.assertEqual(bridge.collect(pending, bridge._nonce), {"status": "failed"})
        for frame in (FRAME, OTHER):
            with self.assertRaises(RuntimeError):
                self.send("read", frameId=frame)
        with self.assertRaises(RuntimeError):
            self.send("pickFolder")

    def test_cancel_invalidates_unclaimed_text_even_on_the_same_frame(self):
        self.connect()
        self.send("start")
        bridge = self.bridge()
        pending = bridge.submit(intent("read"), bridge._nonce)
        bridge._requests[pending].result(timeout=3)
        self.send("cancel")
        self.assertEqual(bridge.collect(pending, bridge._nonce), {"status": "failed"})
        self.assertEqual(self.send("pickFolder"), {"directory": "C:/picked"})

    @unittest.skipUnless(shutil.which("node"), "requires Node for the synthetic transport")
    def test_reviewed_parent_requires_activation_and_never_retries_a_workbench_action(self):
        script = self.bridge().bootstrap_script()
        operations = script[script.index("  const invoke =") : script.index("    const bundle =")]
        operations = operations.rsplit("  try {", 1)[0]
        mount = script[
            script.index("    const unmount =") : script.index("    window.addEventListener")
        ]
        harness = r"""
const assert = require("node:assert/strict");
(async () => {
  const entry = 'fixture', nonce = 'challenge', root = {};
  const window = {location:{href:entry}};
  window.top = window;
  const navigator = {userActivation:{isActive:true}};
  const frame = {src:'http://127.0.0.1:45678/', tagName:'IFRAME'};
  const document = {activeElement:frame, visibilityState:'visible', hasFocus:()=>true};
  const sleep = () => assert.fail('unexpected retry');
  const submitted = [];
  let accept = true, transport;
  const mountHostAssistant = (_root, _id, methods) => { transport = methods; };
  const api = {call:async (name, args) => {
    assert.equal(args.nonce, nonce);
    if (name === 'assistant.submit') {
      submitted.push(args.intent);
      return accept ? 'ticket' : null;
    }
    assert.equal(name, 'assistant.collect');
    return {status:'ok', value:{directory:null}};
  }};
"""
        checks = r"""
  for (const action of ['pickFolder','start']) {
    const input = cases[action];
    assert.throws(() => transport.dispatch({type:'workbenchInput', request:input}));
    await assert.rejects(transport.workbenchInput({...input, path:'C:/not-selected'}));
    await assert.rejects(transport.workbenchInput({...input, toJSON:() => cases.start}));
    for (const [obj, key, value] of [
      [window,'top',{}], [document,'visibilityState','hidden'], [document,'hasFocus',()=>false],
      [document,'activeElement',null], [navigator.userActivation,'isActive',false],
      [frame,'src','http://127.0.0.1:45679/'], [frame,'src','https://example.invalid/']
    ]) {
      const original = obj[key];
      obj[key] = value;
      await assert.rejects(transport.workbenchInput(input));
      obj[key] = original;
    }
    assert.equal(submitted.length,0);
    assert.deepEqual(await transport.workbenchInput(input), {directory:null});
    assert.deepEqual(submitted.pop(), {type:'workbenchInput', request:input});
  }
  navigator.userActivation.isActive = false;
  accept = false;
  for (const action of ['capabilities','read','finish','cancel']) {
    await assert.rejects(transport.workbenchInput(cases[action]));
    assert.deepEqual(submitted.splice(0), [{type:'workbenchInput', request:cases[action]}]);
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        cases = "const cases = " + json.dumps({action: wire(action) for action in ACTIONS}) + ";"
        subprocess.run(
            [shutil.which("node"), "-"],
            input=(harness + operations + mount + cases + checks).encode("utf-8"),
            timeout=15,
            check=True,
        )
