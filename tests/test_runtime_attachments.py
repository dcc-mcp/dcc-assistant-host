"""Exercise runtime attachment quotas without a window, broker or network."""

import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.context import SourceContext  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402

INSTANCE = "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
MIB = 1024 * 1024
LEGACY = {"attachmentBytes": 4096, "imageBytes": MIB, "skills": []}
CAPS = {**LEGACY, "maxAttachments": 12, "maxImages": 12, "totalAttachmentBytes": 12 * MIB}
SNAPSHOT = {
    "agent": {"id": "agent"},
    "sessions": [{"id": "s", "agent_id": "agent"}],
    "sessionId": "s",
    "messages": [],
    "runs": [],
    "composer": CAPS,
}
TEXT = {"name": "说明.txt", "mimeType": "text/plain", "encoding": "text", "data": "图"}


def image(index, size=3):
    return {
        "name": "view-{}.png".format(index),
        "mimeType": "image/png",
        "encoding": "base64",
        "data": base64.b64encode(bytes([index]) * size).decode("ascii"),
    }


def send(files, **fields):
    return {
        "type": "send",
        "sessionId": "s",
        "text": "对比",
        "context": {"referenceSessionIds": [], "skillIds": [], "attachments": files, **fields},
    }


class RuntimeAttachments(unittest.TestCase):
    def setUp(self):
        self.host = desktop.DesktopSession(INSTANCE, "maya")
        endpoint = patch.object(desktop, "desktop_endpoint", return_value=4321)
        self.endpoint = endpoint.start()
        self.addCleanup(endpoint.stop)
        with patch.object(
            self.host,
            "_post",
            side_effect=[{"grant": "a" * 64}, {**SNAPSHOT, "sessionId": None}, {}],
        ):
            self.host.call({"type": "read"})
            self.host.call({"type": "openSession", "sessionId": "s"})

    def read(self, caps=CAPS, **changes):
        snapshot = {**SNAPSHOT, "composer": caps, **changes}
        with patch.object(self.host, "_post", return_value=snapshot):
            return self.host.call({"type": "read"})

    def forward(self, files, **fields):
        intent = send(files, **fields)
        with patch.object(self.host, "_post", return_value={}) as post:
            self.host.call(intent)
        post.assert_called_once()
        action, payload = post.call_args[0]
        self.assertEqual(action, "send")
        self.assertEqual(payload["context"], intent["context"])

    def reject(self, files, **fields):
        with patch.object(self.host, "_post") as post:
            with self.assertRaises((ValueError, RuntimeError)):
                self.host.call(send(files, **fields))
        post.assert_not_called()

    def test_current_snapshot_projects_only_advertised_limits_before_handoff_negotiation(self):
        self.assertEqual(self.read(LEGACY)["composer"], LEGACY)
        smaller = {**CAPS, "maxAttachments": 5, "maxImages": 3, "totalAttachmentBytes": 21}
        self.assertEqual(self.read({**smaller, "private": "hidden"})["composer"], smaller)
        larger = {key: 10**12 for key in CAPS if key != "skills"}
        self.assertEqual(self.read(larger)["composer"], CAPS)
        for field in larger:
            for bad in (0, -1, None, False, True, 1.5, "12", [], {}):
                with self.subTest(field=field, bad=bad):
                    projected = self.read({**CAPS, field: bad})["composer"]
                    self.assertEqual(projected[field], 0)
                    self.assertIs(type(projected[field]), int)

    def test_mixed_turn_counts_decoded_bytes_and_preserves_order(self):
        files = [image(3, 1), TEXT, image(1, 2), image(2, 4)]
        limits = {**CAPS, "maxAttachments": 4, "maxImages": 3, "totalAttachmentBytes": 10}
        self.read(limits)
        self.forward(files)
        for change in (
            {"maxAttachments": 3},
            {"maxImages": 2},
            {"totalAttachmentBytes": 9},
            {"imageBytes": 3},
            {"attachmentBytes": 2},
        ):
            with self.subTest(change=change):
                view = self.read({**limits, **change})
                view["composer"].update(CAPS)
                self.reject(files)

    def test_missing_limits_fall_back_independently_and_zero_disables_only_its_scope(self):
        texts = [{**TEXT, "name": str(i), "data": str(i)} for i in range(9)]
        images = [image(1), image(2)]
        self.read(LEGACY)
        self.forward([image(1)] + texts[:7])
        self.reject(texts)
        self.reject(images)
        self.read({**LEGACY, "maxAttachments": 9})
        self.forward(texts)
        self.reject(images)
        self.read({**LEGACY, "maxImages": 2})
        self.forward(images)
        self.reject(texts)
        for field in (
            "maxImages",
            "imageBytes",
            "attachmentBytes",
            "totalAttachmentBytes",
            "maxAttachments",
        ):
            with self.subTest(field=field):
                self.read({**CAPS, field: 0})
                self.forward([])
                if field in ("imageBytes", "maxImages"):
                    self.forward([TEXT])
                else:
                    self.reject([TEXT])
                if field == "attachmentBytes":
                    self.forward(images)
                else:
                    self.reject([images[0]])

    def test_duplicate_or_invalid_later_file_rejects_the_whole_turn(self):
        self.read()
        first = image(1)
        for invalid in (
            dict(first),
            {**first, "name": "renamed.jpg", "mimeType": "image/jpeg"},
            {**image(2), "data": "YR=="},
            {**image(2), "data": "YWJj="},
            {**image(2), "data": "YQ==\n"},
            {**image(2), "data": "????"},
            {**image(2), "data": "中文"},
            {**image(2), "data": ""},
            {**image(2), "encoding": "text"},
            {**image(2), "mimeType": "image/gif"},
            {**image(2), "name": "..\\private"},
            {**image(2), "path": "private"},
            None,
        ):
            with self.subTest(invalid=invalid):
                self.reject([first, TEXT, invalid])
        # Different clipboard images commonly share the same filename.
        self.forward([first, {**image(2), "name": first["name"]}])
        self.reject([TEXT, dict(TEXT)])

    def test_native_limits_cannot_be_raised_by_the_service(self):
        self.read({key: 10**12 for key in CAPS if key != "skills"})
        self.reject([image(i) for i in range(13)])
        self.reject([image(1), image(2, MIB + 1)])
        self.reject([{**TEXT, "data": "😀" * 1024 + "!"}])
        self.forward([{**TEXT, "data": "😀" * 1024}])

    def test_busy_missing_changed_or_failed_snapshot_revokes_previous_quota(self):
        files = [image(1), image(2)]
        for changes in (
            {"caps": LEGACY},
            {"caps": None},
            {"sessionId": "other"},
            {"runs": [{"runKey": "run", "status": "running"}]},
        ):
            with self.subTest(changes=changes):
                self.read()
                self.read(**changes)
                self.reject(files)
        self.read()
        with patch.object(self.host, "_post", side_effect=RuntimeError), self.assertRaises(
            RuntimeError
        ):
            self.host.call({"type": "read"})
        self.reject(files)
        self.read()
        self.endpoint.return_value = 5678
        self.reject(files)

    def connection(self):
        http = patch.object(desktop.http.client, "HTTPConnection")
        conn = http.start().return_value
        self.addCleanup(http.stop)
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"version":1,"ok":true,"data":{}}'
        return conn

    def test_twelve_original_images_cross_registered_bridge_in_one_ordered_request(self):
        self.read()
        conn = self.connection()
        view = Mock(is_loading=False, current_url="")
        registration = SourceContext(None, "panel", "maya")
        bridge = WebBridge(view, "", INSTANCE, self.host, lambda: registration, "maya")
        self.addCleanup(bridge._worker.shutdown, wait=True)
        self.addCleanup(bridge.close)
        bridge.install()
        nonce = bridge._nonce
        self.assertFalse(bridge.ready(nonce))
        registration = SourceContext(INSTANCE, "panel", "maya")
        self.assertTrue(bridge.ready(nonce))
        files = [image(i, MIB) for i in range(12)]
        ticket = bridge.submit(send(files), nonce)
        self.assertIsNotNone(ticket)
        bridge._requests[ticket].result(timeout=10)
        self.assertEqual(bridge.collect(ticket, nonce)["status"], "ok")
        conn.request.assert_called_once()
        method, path, raw, headers = conn.request.call_args[0]
        self.assertEqual((method, path), ("POST", "/assistant/v1"))
        self.assertGreater(len(raw), 16 * MIB)
        self.assertLess(len(raw), 18 * MIB)
        self.assertEqual(headers["Authorization"], "Bearer " + "a" * 64)
        envelope = json.loads(raw)
        self.assertEqual(envelope["operation"], "send")
        self.assertEqual(
            envelope["instance"], {"dccType": "maya", "instanceId": INSTANCE, "pid": os.getpid()}
        )
        self.assertEqual(envelope["payload"]["context"]["attachments"], files)
        registration = SourceContext(None, "panel", "maya")
        self.assertIsNone(bridge.submit(send([image(1)]), nonce))
        conn.request.assert_called_once()

    def test_native_request_includes_json_envelope_in_byte_limit(self):
        self.read()
        conn = self.connection()
        intent = send([image(1), image(2)])
        self.host.call(intent)
        raw = conn.request.call_args[0][2]
        intent["text"] += "x" * (18 * MIB - len(raw))
        self.host.call(intent)
        self.assertEqual(len(conn.request.call_args[0][2]), 18 * MIB)
        conn.request.reset_mock()
        intent["text"] += "x"
        with self.assertRaises(ValueError):
            self.host.call(intent)
        conn.request.assert_not_called()

    def test_replaced_broker_during_serialization_never_receives_the_previous_grant(self):
        self.read()
        conn = self.connection()
        encode = desktop.encode_composer_request

        def replace_during_encode(envelope):
            body = encode(envelope)
            self.endpoint.return_value = (4321, "replacement")
            return body

        with patch.object(desktop, "encode_composer_request", side_effect=replace_during_encode):
            with self.assertRaises(RuntimeError):
                self.host.call(send([image(1), image(2)]))
        conn.request.assert_not_called()
