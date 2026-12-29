"""Portable composer contracts using synthetic Desktop replies and no network."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import call, patch
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host.context import UnconfirmedHandoff  # noqa: E402


def uid(n):
    # Two Maya processes may have identical display names and UUID prefixes.
    return "142aeb98-1234-4abc-8888-{:012d}".format(n)


LOCAL = {"dccType": "maya", "instanceId": uid(1), "pid": os.getpid()}
PEER = {"dccType": "maya", "instanceId": uid(2), "pid": os.getpid() + 1}
TARGET = {**PEER, "id": uid(20), "label": "Maya", "detail": "Scene.ma"}
RECEIPT = {
    "id": uid(50),
    "label": "Maya",
    "detail": "Scene.ma",
    "sha256": "b" * 64,
    "clientId": LOCAL["instanceId"],
    "contextId": "current",
    "recordId": uid(50),
    "kind": "handoff",
}
INCOMING = {
    **RECEIPT,
    "id": uid(40),
    "recordId": uid(40),
    "clientId": PEER["instanceId"],
    "contextId": "source-session-2024",
    "source": PEER,
    "target": LOCAL,
    "note": "",
}
DELIVERY = {"status": "delivered", "handoffId": RECEIPT["id"], "sha256": RECEIPT["sha256"]}
CAPS = {
    "attachmentBytes": 4096,
    "imageBytes": 1024 * 1024,
    "skills": [{"id": "maya-scene", "label": "Maya scene"}],
    "targets": [TARGET],
    "handoffs": [INCOMING],
    "lastHandoff": RECEIPT,
}
SNAPSHOT = {
    "agent": {"id": "agent"},
    "sessions": [
        {"id": "current", "agent_id": "agent"},
        {"id": TARGET["id"], "agent_id": "agent"},
        {"id": "foreign", "agent_id": "other"},
    ],
    "sessionId": "current",
    "messages": [],
    "runs": [],
    "composer": CAPS,
}
TEXT = {"name": "本地.md", "mimeType": "text/plain", "encoding": "text", "data": "本地文本"}
IMAGE = {"name": "image.png", "mimeType": "image/png", "encoding": "base64", "data": "YWJj"}
BLANK = {"attachments": [], "skillIds": [], "referenceSessionIds": []}
OUT = {**BLANK, "handoffTargetId": TARGET["id"]}
IN = {**BLANK, "handoffId": INCOMING["id"]}


class TestHandoff(unittest.TestCase):
    def test_duplicates_outside_the_display_limit_cannot_become_targets_or_receipts(self):
        for duplicate in (TARGET, {**TARGET, "id": uid(30)}):
            rows = [TARGET] + [None] * 6 + [duplicate]
            self.assertEqual(desktop._choices(rows, 7, desktop._target, LOCAL), [])
        rows = [INCOMING] + [None] * 15 + [INCOMING]
        self.assertEqual(desktop._choices(rows, 16, desktop._incoming, LOCAL), [])
        self.assertIsNone(desktop._target({**TARGET, "dccType": "other"}, LOCAL))
        self.assertEqual(desktop._choices([TARGET] + [None] * 1024, 7, desktop._target, LOCAL), [])

    def setUp(self):
        endpoint = patch.object(desktop, "desktop_endpoint", return_value=1234)
        self.endpoint = endpoint.start()
        self.addCleanup(endpoint.stop)
        post = patch.object(desktop.DesktopSession, "_post")
        self.post = post.start()
        self.addCleanup(post.stop)

    def connect(self, **features):
        self.host = desktop.DesktopSession(LOCAL["instanceId"], "maya")
        self.post.reset_mock()
        self.post.side_effect = [
            {"grant": "a" * 64, **features},
            {**SNAPSHOT, "sessionId": None},
            {"sessionId": "current"},
            SNAPSHOT,
        ]
        self.host.call({"type": "read"})
        self.host.call({"type": "createSession", "agentId": "agent"})
        view = self.host.call({"type": "read"})
        self.post.side_effect = None
        self.post.return_value = {}
        return view

    def refresh(self, **changes):
        self.post.return_value = {**SNAPSHOT, "composer": {**CAPS, **changes}}
        return self.host.call({"type": "read"})["composer"]

    def send(self, context, text="检查"):
        self.host.call({"type": "send", "sessionId": "current", "text": text, "context": context})
        operation, payload = self.post.call_args[0]
        self.assertEqual(operation, "send")
        self.assertEqual(UUID(payload["requestId"]).version, 4)
        self.assertEqual(
            payload,
            dict(
                sessionId="current",
                requestId=payload["requestId"],
                text=text,
                context=context,
            ),
        )
        return payload["requestId"]

    def reject(self, context, text="检查"):
        self.post.reset_mock()
        with self.assertRaises((ValueError, RuntimeError)):
            self.send(context, text)
        self.post.assert_not_called()

    def test_negotiated_snapshot_and_single_explicit_send(self):
        view = self.connect(handoffVersion=1)
        self.assertEqual(view["composer"], CAPS)
        self.assertEqual(
            self.post.call_args_list,
            [
                call("bootstrap", {}, timeout=60),
                call("getSnapshot", {"sessionId": None, "handoffVersion": 1}),
                call("create", {"agentId": "agent"}),
                call("getSnapshot", {"sessionId": "current", "handoffVersion": 1}),
            ],
        )
        self.post.return_value = DELIVERY
        exact = "中" * 680 + "😀😀"
        # Ordinary prompt text is forwarded verbatim, including surrounding
        # whitespace. The 2048-byte cap applies only to outgoing handoff notes.
        self.send(OUT, exact)
        self.assertEqual(self.post.call_count, 5)
        for text in ("", "  ", "bad\0note", exact + "x", " " + exact + " ", "\ud800"):
            self.reject(OUT, text)
        self.post.return_value = {"status": "queued", "runKey": "local"}
        context = {**IN, "skillIds": ["maya-scene"], "attachments": [TEXT]}
        self.assertNotEqual(self.send(context, "本地" * 1000), self.send(context))

    def test_missing_and_unknown_versions_keep_legacy_composer_only(self):
        for feature in ({}, *({"handoffVersion": v} for v in (True, "1", 1.0, 2, None))):
            with self.subTest(feature=feature):
                view = self.connect(**feature)
                self.assertEqual(self.post.call_args[0], ("getSnapshot", {"sessionId": "current"}))
                self.assertEqual(set(view["composer"]), {"attachmentBytes", "imageBytes", "skills"})
                self.reject(IN)
                self.reject(OUT)
                self.send(
                    {
                        "referenceSessionIds": [TARGET["id"]],
                        "skillIds": ["maya-scene"],
                        "attachments": [TEXT, IMAGE],
                    }
                )

    def test_legacy_notes_are_redacted_and_only_public_locator_fields_survive(self):
        self.connect(handoffVersion=1)
        legacy = {k: RECEIPT[k] for k in ("id", "sha256", "label", "detail")}
        row = {**legacy, "note": "private old note", "source": PEER, "target": LOCAL}
        caps = self.refresh(
            handoffs=[{**row, "scene": {}, "grant": "private"}],
            lastHandoff=legacy,
            targets=[{**TARGET, "url": "private"}],
        )
        self.assertEqual(caps["handoffs"], [{**row, "note": ""}])
        self.assertEqual(caps["lastHandoff"], legacy)
        self.assertEqual(caps["targets"], [TARGET])
        self.send({**IN, "handoffId": legacy["id"]})
        self.assertEqual(row["note"], "private old note")

    def test_wrong_provenance_does_not_make_a_selectable_receipt(self):
        self.connect(handoffVersion=1)
        for change in (
            {"id": uid(999)},
            {"recordId": uid(999)},
            {"clientId": uid(999)},
            {"contextId": 1},
            {"contextId": None},
            {"kind": "message"},
            {"sha256": "z" * 64},
            {"sha256": 10**63},
            {"label": " "},
            {"detail": None},
        ):
            with self.subTest(change=change):
                caps = self.refresh(
                    handoffs=[{**INCOMING, **change}], lastHandoff={**RECEIPT, **change}
                )
                self.assertEqual(caps["handoffs"], [])
                self.assertNotIn("lastHandoff", caps)
                self.reject(IN)
        caps = self.refresh(lastHandoff={**RECEIPT, "contextId": "other"})
        self.assertNotIn("lastHandoff", caps)
        self.assertEqual(caps["handoffs"], [INCOMING])

    def test_unbound_ambiguous_and_misdirected_rows_are_filtered(self):
        self.connect(handoffVersion=1)
        for change in (
            {"pid": 0},
            {"pid": True},
            {"pid": 1.5},
            {"pid": LOCAL["pid"]},
            {"instanceId": uid(1)},
            {"instanceId": "142aeb98"},
            {"dccType": ""},
        ):
            caps = self.refresh(
                targets=[{**TARGET, **change}],
                handoffs=[{**INCOMING, "source": {**PEER, **change}}],
            )
            self.assertEqual((caps["targets"], caps["handoffs"]), ([], []))
        for change in (
            {"target": PEER},
            {"target": {**LOCAL, "pid": PEER["pid"]}},
            {"target": {**LOCAL, "dccType": "unreal"}},
            {"note": "界" * 683},
            {"note": None},
            {"source": None},
        ):
            self.assertEqual(self.refresh(handoffs=[{**INCOMING, **change}])["handoffs"], [])
        caps = self.refresh(
            targets=[None, TARGET, {**TARGET, "id": uid(20).upper()}],
            handoffs=[INCOMING, {**INCOMING, "sha256": "c" * 64}],
        )
        self.assertEqual((caps["targets"], caps["handoffs"]), ([], []))
        self.reject(IN)
        self.reject(OUT)
        caps = self.refresh(targets=[TARGET, {**TARGET, "id": uid(200)}], handoffs=False)
        self.assertEqual(caps["targets"], [])
        self.assertNotIn("handoffs", caps)

    def test_only_visible_handles_can_be_selected_and_view_mutation_grants_nothing(self):
        self.connect(handoffVersion=1)
        targets = [{**TARGET, "id": uid(i), "instanceId": uid(100 + i)} for i in range(20, 28)]
        incoming = [{**INCOMING, "id": uid(i), "recordId": uid(i)} for i in range(40, 57)]
        caps = self.refresh(targets=targets, handoffs=incoming)
        self.assertEqual(caps["targets"], targets[:7])
        self.assertEqual(caps["handoffs"], incoming[:16])
        caps["targets"].append(targets[-1])
        caps["handoffs"].append(incoming[-1])
        self.reject({**OUT, "handoffTargetId": uid(27)})
        self.reject({**IN, "handoffId": uid(56)})
        self.refresh(targets=[], handoffs=[])
        self.reject(IN)
        self.reject(OUT)
        self.send({**BLANK, "referenceSessionIds": [TARGET["id"]]})

    def test_invalid_turns_do_not_fall_back_to_plain_text(self):
        self.connect(handoffVersion=1)
        for context in (
            None,
            [],
            False,
            {},
            {"references": [{"id": "ref"}]},
            {"handoffId": uid(40)},
            {**IN, **OUT},
            {**IN, "recordId": uid(40)},
            {**OUT, "source": PEER},
            {**IN, "handoffId": None},
            {**IN, "handoffId": uid(20)},
            {**OUT, "handoffTargetId": PEER["instanceId"]},
            {**OUT, "handoffTargetId": uid(20)[:8]},
            {**OUT, "handoffTargetId": uid(20).upper()},
            {**OUT, "handoffTargetId": "0" * 32},
            {**OUT, "skillIds": ["maya-scene"]},
            {**OUT, "attachments": [TEXT]},
            {**OUT, "referenceSessionIds": [uid(20)]},
            {**IN, "referenceSessionIds": [uid(20)]},
            {**IN, "attachments": [IMAGE]},
            {**IN, "skillIds": ["foreign"]},
            {**IN, "skillIds": ["maya-scene"] * 2},
            {**BLANK, "referenceSessionIds": ["foreign"]},
            {**BLANK, "referenceSessionIds": ["current"]},
            {**BLANK, "referenceSessionIds": [uid(20)] * 2},
            {**BLANK, "referenceSessionIds": [{}]},
            {**BLANK, "attachments": {}},
            {**BLANK, "skillIds": "maya-scene"},
            {**BLANK, "attachments": [IMAGE, IMAGE]},
        ):
            with self.subTest(context=context):
                self.reject(context)
        # A reply to a received handoff is ordinary prompt text: no 16 KiB
        # ordinary-send limit and no trimming. Only NUL and blank text are
        # rejected locally; the broker enforces its own advertised bounds.
        self.send(IN, "😀" * 4097)
        self.send(IN, "  indented reply\n  ")

    def test_multi_image_quota_does_not_override_handoff_or_model_view_exclusions(self):
        self.connect(handoffVersion=1)
        self.refresh(
            maxAttachments=12,
            maxImages=12,
            totalAttachmentBytes=12 * 1024 * 1024,
            skills=[
                {"id": "views", "inspection": "modelViews"},
                {"id": "structure", "inspection": "structure"},
            ],
        )
        images = [IMAGE, {**IMAGE, "name": "second.webp", "mimeType": "image/webp", "data": "ZA=="}]
        self.reject({**OUT, "attachments": [TEXT]})
        self.reject({**OUT, "attachments": images})
        self.reject({**IN, "attachments": [TEXT] + images})
        self.send({**IN, "attachments": [TEXT]})
        inspection = {"nodeName": "mesh"}
        views = {**BLANK, "skillIds": ["views"], "attachments": [TEXT] + images}
        self.reject(views)
        self.reject({**views, "inspection": inspection})
        self.send({**views, "attachments": [TEXT]})
        self.send({**views, "skillIds": ["structure"], "inspection": inspection})

    def test_utf8_files_respect_advertised_and_broker_byte_limits(self):
        self.connect(handoffVersion=1)
        exact = {**TEXT, "name": "中" * 85, "data": "😀" * 1024}
        self.send({**IN, "attachments": [exact] * 8})
        self.reject({**IN, "attachments": [TEXT] * 9})
        for change in (
            {"data": exact["data"] + "!"},
            {"data": ""},
            {"data": "a\0b"},
            {"data": "\ud800"},
            {"name": "路径/文件"},
            {"name": "..\\private"},
            {"name": "\x7f"},
            {"name": "\x80"},
            {"name": exact["name"] + "a"},
            {"name": ""},
            {"path": "private"},
            {"encoding": "base64"},
            {"mimeType": "image/png"},
            {"mimeType": "application/json"},
        ):
            with self.subTest(keys=list(change)):
                self.reject({**IN, "attachments": [{**TEXT, **change}]})
        self.refresh(attachmentBytes=11, imageBytes=2)
        self.reject({**IN, "attachments": [TEXT]})
        self.reject({**BLANK, "attachments": [IMAGE]})
        self.reject({**BLANK, "attachments": [{**IMAGE, "data": "????"}]})
        self.send({**IN, "attachments": [{**TEXT, "data": "中文"}]})
        self.refresh(attachmentBytes=True)
        self.reject({**BLANK, "attachments": [TEXT]})

    def test_delivery_needs_a_typed_receipt_and_does_not_auto_retry(self):
        self.connect(handoffVersion=1)
        for reply in (
            None,
            {},
            {"status": "queued"},
            {**DELIVERY, "status": "running"},
            {**DELIVERY, "sha256": 10**63},
            {**DELIVERY, "sha256": "a" * 63},
            {**DELIVERY, "handoffId": uid(50).upper()},
            {**DELIVERY, "handoffId": None},
            {**DELIVERY, "handoffId": str(UUID(int=0))},
        ):
            with self.subTest(reply=reply):
                self.post.reset_mock()
                self.post.return_value = reply
                with self.assertRaises(UnconfirmedHandoff):
                    self.send(OUT)
                self.post.assert_called_once()

    def test_read_failure_busy_snapshot_or_changed_conversation_invalidate_choices(self):
        self.connect(handoffVersion=1)
        self.post.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.host.call({"type": "read"})
        self.post.side_effect = None
        self.reject(IN)
        self.post.side_effect = [
            {**SNAPSHOT, "runs": [{"status": "running", "runKey": "run"}]},
            {"events": [], "after": 0},
        ]
        self.assertFalse(self.host.call({"type": "read"})["canSend"])
        self.post.side_effect = None
        self.reject(OUT)
        self.refresh()
        self.host.call({"type": "openSession", "sessionId": "current"})
        self.reject(IN)
        self.post.return_value = {**SNAPSHOT, "sessionId": "other"}
        self.assertFalse(self.host.call({"type": "read"})["canSend"])
        self.reject(IN)
        self.post.return_value = {**SNAPSHOT, "composer": None}
        self.assertNotIn("composer", self.host.call({"type": "read"}))
        self.reject(IN)
        self.host.call({"type": "send", "sessionId": "current", "text": "ordinary"})
        self.assertNotIn("context", self.post.call_args[0][1])

    def test_changed_endpoint_or_revoked_grant_drops_negotiation(self):
        self.connect(handoffVersion=1)
        self.post.side_effect = desktop._DesktopRejected(401)
        with self.assertRaises(desktop._DesktopRejected):
            self.send(OUT)
        self.post.side_effect = None
        self.reject(IN)
        self.assertIsNone(self.host._handoff_version)
        self.connect(handoffVersion=1)
        self.endpoint.return_value = 5678
        self.reject(OUT)
        self.assertIsNone(self.host._handoff_version)
        self.connect(handoffVersion=1)
        self.host.close()
        self.reject(OUT)
        self.assertIsNone(self.host._handoff_version)
