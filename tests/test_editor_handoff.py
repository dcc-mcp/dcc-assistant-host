"""Document authority and session continuity for optional native editor integrations."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dcc_assistant_host import bundle  # noqa: E402
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402


class EditorAssets(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.entry = Path(work.name) / "index.html"
        selected = patch.object(bundle, "packaged_entry", return_value=self.entry)
        selected.start()
        self.addCleanup(selected.stop)

    def test_only_pinned_styles_in_entry_order_and_no_shared_mutable_map(self):
        data = (
            b'<link href="./assets/b.css" rel="stylesheet">'
            b'<link href="assets/a.css" rel="stylesheet"><script src="unused.js"></script>'
        )
        self.entry.write_bytes(data)
        pins = {"index.html": hashlib.sha256(data).hexdigest()}
        for name in ("host.js", "assets/a.css", "assets/b.css", "assets/lazy.css"):
            pins[name] = "ab" * 32
        with patch.object(bundle, "_ASSETS", pins):
            root, hashes, styles = bundle.packaged_assets()
            self.assertEqual(root, self.entry.parent)
            self.assertEqual(styles, ("assets/b.css", "assets/a.css"))
            self.assertEqual(hashes, pins)
            hashes.clear()
            self.assertEqual(len(bundle.packaged_assets()[1]), 5)
            self.entry.write_bytes(b"changed")
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_assets()

    def test_external_or_unpinned_styles_never_become_document_links(self):
        for url in ("https://example.invalid/style.css", "assets/missing.css", "../private.css"):
            data = ('<link rel="stylesheet" href="{}">'.format(url)).encode()
            self.entry.write_bytes(data)
            pins = {"index.html": hashlib.sha256(data).hexdigest(), "host.js": "a" * 64}
            with self.subTest(url=url), patch.object(bundle, "_ASSETS", pins), self.assertRaises(
                bundle.NotReady
            ):
                bundle.packaged_assets()


class DocumentReplacement(unittest.TestCase):
    def setUp(self):
        identity = "96a1aab5-0243-4e52-8000-31f401febe80"
        self.context = SimpleNamespace(instance_id=identity, dcc="blender")
        self.old = Mock(current_url="https://auroraview.localhost/index.html", is_loading=False)
        self.new = Mock(current_url="auroraview://app/__host__.html", is_loading=False)
        self.transport = Mock()
        self.bridge = WebBridge(
            self.old,
            self.old.current_url,
            identity,
            self.transport,
            lambda: self.context,
            "blender",
        )
        self.addCleanup(self.bridge.close)
        self.bridge.install()
        self.nonce = self.bridge._nonce
        self.assertTrue(self.bridge.ready(self.nonce))

    def test_replacing_document_rotates_challenge_and_drops_old_reads(self):
        ticket = self.bridge.submit({"type": "read"}, self.nonce)
        self.assertIsNotNone(ticket)
        self.bridge.replace_document(self.new, self.new.current_url)
        self.assertFalse(self.bridge.document_ready)
        self.assertFalse(self.bridge.ready(self.nonce))
        self.assertIsNone(self.bridge.submit({"type": "read"}, self.nonce))
        nonce = self.bridge._nonce
        self.assertTrue(self.bridge.ready(nonce))
        self.assertEqual(self.bridge.collect(ticket, nonce), {"status": "failed"})
        self.old.loadStarted.connect.call_args.args[0]()
        self.assertTrue(self.bridge.document_ready)
        self.assertIsNotNone(self.bridge.submit({"type": "read"}, nonce))
        self.transport.close.assert_not_called()
        self.assertIn(self.new.current_url, self.bridge.bootstrap_script())

    def test_uncollected_writes_pin_the_existing_document(self):
        ticket = self.bridge.submit({"type": "send", "sessionId": "s", "text": "hello"}, self.nonce)
        self.assertIsNotNone(ticket)
        with self.assertRaisesRegex(RuntimeError, "pending"):
            self.bridge.replace_document(self.new, self.new.current_url)
        self.assertTrue(self.bridge.document_ready)
        self.assertEqual(self.bridge._nonce, self.nonce)

    def test_stale_registration_and_closed_owner_block_transfer(self):
        original = self.context.instance_id
        self.context.instance_id = None
        with self.assertRaises(RuntimeError):
            self.bridge.replace_document(self.new, self.new.current_url)
        self.context.instance_id = original
        self.bridge.close()
        with self.assertRaises(RuntimeError):
            self.bridge.replace_document(self.new, self.new.current_url)
