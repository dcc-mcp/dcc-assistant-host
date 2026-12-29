"""Synthetic Desktop snapshots, discovery records and Windows TCP owner tables."""

import ctypes
import json
import os
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import bundle, desktop  # noqa: E402

INSTANCE = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
ASSISTANT = 12345
WORKBENCH = 45678
DESKTOP = os.getpid() + 100
PIN = bundle.Release("fixture", "b" * 64)
HINT = {
    "version": 1,
    "port": WORKBENCH,
    "hostPid": os.getpid(),
    "instanceId": INSTANCE,
    "dccType": "maya",
    "webSha256": PIN.sha256,
}
ENDPOINT = {
    "product": "CueMesh",
    "mode": "local",
    "token_required": False,
    "bind": "127.0.0.1:{}".format(WORKBENCH),
    "pid": DESKTOP,
    "owner_pid": DESKTOP,
    "instance_id": "desktop-lifetime",
}
SNAPSHOT = {
    "agent": {"id": "agent"},
    "sessions": [],
    "sessionId": None,
    "messages": [],
    "runs": [],
    "composer": {"attachmentBytes": 4096, "imageBytes": 0, "skills": []},
}


def listener(port, pid=DESKTOP, ip="127.0.0.1", state=2):
    return struct.pack("<I4sIIII", state, socket.inet_aton(ip), socket.htons(port), 0, 0, pid)


def table(*rows):
    return struct.pack("<I", len(rows)) + b"".join(rows)


class WorkbenchBinding(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.run_dir = Path(home.name) / "run"
        self.run_dir.mkdir()
        self.assistant = self.run_dir / "assistant-v1.json"
        self.endpoint = self.run_dir / "cuemesh.endpoint.json"
        self.write_assistant(ASSISTANT)
        self.write_endpoint()
        self.host = desktop.DesktopSession(INSTANCE, "maya")
        self.snapshot = {**SNAPSHOT, "workbench": dict(HINT)}
        self.start(patch.dict(os.environ, CUEMESH_HOME=home.name, DCC_BUDDY_AUTOSTART="0"))
        self.start(patch.object(bundle, "PIN", PIN))
        self.clock = self.start(patch.object(desktop, "monotonic", return_value=100.0))
        self.post = self.start(patch.object(self.host, "_post", side_effect=self.reply))
        self.listeners = self.start(
            patch.object(
                desktop,
                "_windows_listener_table",
                return_value=table(listener(ASSISTANT), listener(WORKBENCH)),
            )
        )

    def start(self, hook):
        self.addCleanup(hook.stop)
        return hook.start()

    def write_assistant(self, port):
        url = "http://127.0.0.1:{}/assistant/v1".format(port)
        self.assistant.write_text(json.dumps({"version": 1, "endpoint": url}), encoding="utf-8")

    def write_endpoint(self, **changes):
        self.endpoint.write_text(json.dumps({**ENDPOINT, **changes}), encoding="utf-8")

    def reply(self, operation, payload, **kwargs):
        if operation == "bootstrap":
            return {"grant": "a" * 64, "workbench": dict(HINT)}
        self.assertEqual(operation, "getSnapshot")
        self.assertEqual(payload, {"sessionId": None})
        return self.snapshot

    def read(self):
        view = self.host.call({"type": "read"})
        self.assertTrue(view["connected"])
        self.assertEqual(view["composer"], SNAPSHOT["composer"])
        return view

    def test_only_the_current_native_snapshot_can_publish_the_six_fields(self):
        self.snapshot.pop("workbench")
        injected = self.host.call({"type": "read", "workbench": HINT})
        self.assertNotIn("workbench", injected)
        self.listeners.assert_not_called()
        self.snapshot["workbench"] = dict(HINT)
        self.write_endpoint(extra="private")
        view = self.read()
        self.assertEqual(view["workbench"], HINT)
        self.assertNotIn("private", repr(view))
        self.listeners.assert_called_once()
        view["workbench"]["port"] = 1
        self.assertEqual(self.read()["workbench"], HINT)
        self.snapshot.pop("workbench")
        self.assertNotIn("workbench", self.read())

    def test_bad_hints_are_hidden_before_any_tcp_check(self):
        invalid = [
            None,
            [],
            "http://localhost",
            *({k: v for k, v in HINT.items() if k != key} for key in HINT),
        ]
        for field, values in (
            ("version", (True, 1.0, "1", 2)),
            ("port", (True, 0, -1, 65536, str(WORKBENCH), float(WORKBENCH), ASSISTANT)),
            ("hostPid", (True, DESKTOP, float(os.getpid()), str(os.getpid()))),
            ("instanceId", (INSTANCE[:8], INSTANCE.upper(), INSTANCE[:-1] + "0", None)),
            ("dccType", ("houdini", "Maya", ["maya"])),
            ("webSha256", ("a" * 64, PIN.sha256.upper(), PIN.sha256 + "\n", None)),
            ("url", ("http://localhost",)),
            ("token", ("private",)),
        ):
            invalid.extend({**HINT, field: value} for value in values)
        for index, hint in enumerate(invalid):
            with self.subTest(index=index):
                self.snapshot["workbench"] = hint
                self.assertNotIn("workbench", self.read())
        self.snapshot["workbench"] = HINT
        for pin in (None, bundle.Release("invalid", "x" * 64)):
            with patch.object(bundle, "PIN", pin):
                self.assertNotIn("workbench", self.read())
        self.listeners.assert_not_called()

    def test_descriptor_must_identify_one_embedded_local_owner(self):
        for field, values in (
            ("mode", ("lan", "external", None)),
            ("product", ("other",)),
            ("token_required", (True, 0, None, "false")),
            ("bind", ("localhost:45678", "127.0.0.1:45679", "0.0.0.0:45678", "127.0.0.1:45678/")),
            ("pid", (None, True, float(DESKTOP), str(DESKTOP), DESKTOP + 1)),
            ("owner_pid", (None, True, float(DESKTOP), str(DESKTOP), DESKTOP + 1)),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.write_endpoint(**{field: value})
                    self.assertNotIn("workbench", self.read())
        for pid in (0, -1, 2**32, True):
            self.write_endpoint(pid=pid, owner_pid=pid)
            self.assertNotIn("workbench", self.read())
        for raw in (b"[]", b"null", b"{", b"\xff", b"[" * 2000, b" " * 4096 + b"{}"):
            self.endpoint.write_bytes(raw)
            self.assertNotIn("workbench", self.read())
        self.endpoint.unlink()
        self.assertNotIn("workbench", self.read())
        self.listeners.assert_not_called()

    def test_both_exact_loopback_listeners_must_belong_to_the_published_pid(self):
        assistant, workbench = listener(ASSISTANT), listener(WORKBENCH)
        other = DESKTOP + 1
        for index, raw in enumerate(
            (
                b"",
                b"\x02\0\0",
                table(assistant, workbench)[:-1],
                table(assistant),
                table(workbench),
                table(assistant, listener(WORKBENCH, other)),
                table(listener(ASSISTANT, other), workbench),
                table(listener(ASSISTANT, other), listener(WORKBENCH, other)),
                table(assistant, listener(WORKBENCH + 1)),
                table(assistant, listener(WORKBENCH, ip="0.0.0.0")),
                table(assistant, listener(WORKBENCH, ip="127.0.0.2")),
                table(assistant, listener(WORKBENCH, state=5)),
                table(assistant, workbench, listener(WORKBENCH, other)),
                table(assistant, workbench, listener(ASSISTANT, other, ip="0.0.0.0")),
            )
        ):
            with self.subTest(index=index):
                self.listeners.return_value = raw
                self.assertNotIn("workbench", self.read())
        self.listeners.side_effect = OSError
        self.assertNotIn("workbench", self.read())
        self.listeners.side_effect = None
        self.listeners.return_value = table(listener(9898, other), workbench, assistant)
        self.assertEqual(self.read()["workbench"], HINT)

    def test_duplicate_descriptor_keys_do_not_override_a_conflict(self):
        raw = '{"token_required":true,' + json.dumps(ENDPOINT)[1:]
        self.endpoint.write_text(raw, encoding="utf-8")
        self.assertNotIn("workbench", self.read())

    def test_only_positive_owner_checks_are_reused_for_a_short_fixed_interval(self):
        self.assertEqual(self.read()["workbench"], HINT)
        self.clock.return_value += 0.25
        self.assertEqual(self.read()["workbench"], HINT)
        self.listeners.assert_called_once()
        self.clock.return_value += 0.26
        self.listeners.return_value = b""
        self.assertNotIn("workbench", self.read())
        self.listeners.return_value = table(listener(ASSISTANT), listener(WORKBENCH))
        self.assertEqual(self.read()["workbench"], HINT)
        self.assertEqual(self.listeners.call_count, 3)

    def test_same_size_republish_with_original_timestamp_and_changed_port_bypass_cache(self):
        self.assertEqual(self.read()["workbench"], HINT)
        previous = self.endpoint.stat()
        self.write_endpoint(instance_id="another-lifetime")
        os.utime(self.endpoint, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.assertEqual(self.endpoint.stat().st_size, previous.st_size)
        self.listeners.return_value = b""
        self.assertNotIn("workbench", self.read())
        self.listeners.return_value = table(listener(ASSISTANT), listener(WORKBENCH))
        self.assertIn("workbench", self.read())
        self.snapshot["workbench"]["port"] += 1
        self.write_endpoint(bind="127.0.0.1:{}".format(WORKBENCH + 1))
        self.assertNotIn("workbench", self.read())

    def test_restart_missing_hint_or_failed_snapshot_forces_a_fresh_owner_check(self):
        self.assertIn("workbench", self.read())
        self.snapshot.pop("workbench")
        self.assertNotIn("workbench", self.read())
        self.snapshot["workbench"] = dict(HINT)
        self.assertIn("workbench", self.read())
        self.assertEqual(self.listeners.call_count, 2)
        self.post.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            self.read()
        self.post.side_effect = self.reply
        self.assertIn("workbench", self.read())
        self.assertEqual(self.listeners.call_count, 3)
        # Same TCP port and synthetic grant, different assistant lifetime.
        self.assistant.write_bytes(self.assistant.read_bytes() + b"\n")
        self.listeners.return_value = b""
        self.assertNotIn("workbench", self.read())
        self.assertEqual(self.listeners.call_count, 4)

    def test_a_descriptor_replaced_during_the_native_lookup_hides_only_the_hint(self):
        def replace():
            self.write_endpoint(token_required=True)
            return table(listener(ASSISTANT), listener(WORKBENCH))

        self.listeners.side_effect = replace
        self.assertNotIn("workbench", self.read())

    def test_broker_replaced_while_waiting_for_snapshot_is_not_trusted(self):
        def replace(operation, payload, **kwargs):
            if operation == "getSnapshot":
                self.write_assistant(ASSISTANT + 1)
            return self.reply(operation, payload, **kwargs)

        self.post.side_effect = replace
        self.assertNotIn("workbench", self.read())

    def test_limit_ports_and_release_rotation_are_checked_against_the_live_binding(self):
        for port in (1, 65535):
            self.snapshot["workbench"]["port"] = port
            self.write_endpoint(bind="127.0.0.1:{}".format(port))
            self.listeners.return_value = table(listener(ASSISTANT), listener(port))
            self.assertEqual(self.read()["workbench"]["port"], port)
        with patch.object(bundle, "PIN", bundle.Release("next", "c" * 64)):
            self.assertNotIn("workbench", self.read())
            self.snapshot["workbench"]["webSha256"] = bundle.PIN.sha256
            self.listeners.return_value = b""
            self.assertNotIn("workbench", self.read())

    def test_default_home_uses_the_same_profile_as_assistant_discovery(self):
        profile = self.run_dir.parent
        default_run = profile / ".dcc-buddy" / "cuemesh" / "run"
        default_run.mkdir(parents=True)
        for path in (self.assistant, self.endpoint):
            (default_run / path.name).write_bytes(path.read_bytes())
        self.write_endpoint(mode="external")
        with patch.dict(os.environ, CUEMESH_HOME="", USERPROFILE=str(profile)):
            self.assertIn("workbench", self.read())
        self.assertNotIn("workbench", self.read())


class WindowsListenerTable(unittest.TestCase):
    def setUp(self):
        def system_directory(buffer, size):
            buffer.value = "system"
            return len(buffer.value)

        platform = patch.object(desktop.sys, "platform", "win32")
        kernel = patch.object(ctypes, "windll", create=True)
        load = patch.object(ctypes, "WinDLL", create=True)
        platform.start()
        self.addCleanup(platform.stop)
        kernel.start().kernel32.GetSystemDirectoryW.side_effect = system_directory
        self.addCleanup(kernel.stop)
        self.query = load.start().return_value.GetExtendedTcpTable
        self.addCleanup(load.stop)

    def test_retries_a_growing_ipv4_listener_table_without_connecting(self):
        rows = table(listener(WORKBENCH), listener(ASSISTANT))

        def query(buffer, size, order, family, kind, reserved):
            self.assertEqual((order, family, kind, reserved), (False, socket.AF_INET, 3, 0))
            length = ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents
            if buffer is None:
                length.value = 4
                return 122
            if length.value < len(rows):
                length.value = len(rows)
                return 122
            ctypes.memmove(buffer, rows, len(rows))
            return 0

        self.query.side_effect = query
        self.assertTrue(desktop._desktop_owns_listeners(ASSISTANT, WORKBENCH, DESKTOP))
        self.assertEqual(self.query.call_count, 3)

    def test_unsupported_platform_unavailable_or_unbounded_tables_never_authorize(self):
        with patch.object(desktop.sys, "platform", "other"):
            self.assertFalse(desktop._desktop_owns_listeners(ASSISTANT, WORKBENCH, DESKTOP))
        self.query.assert_not_called()
        self.query.return_value = 5
        self.assertFalse(desktop._desktop_owns_listeners(ASSISTANT, WORKBENCH, DESKTOP))

        def insufficient(buffer, size, *args):
            ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents.value = 9 * 1024 * 1024
            return 122

        self.query.reset_mock()
        self.query.side_effect = insufficient
        self.assertFalse(desktop._desktop_owns_listeners(ASSISTANT, WORKBENCH, DESKTOP))
        self.query.assert_called_once()
