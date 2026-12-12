"""Exercise the document gate without loading Maya or a native WebView."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host.web_bridge import WebBridge  # noqa: E402


class TestDocumentGate(unittest.TestCase):
    def test_empty_native_url_requires_the_challenge_and_rejects_old_documents(self):
        context = Mock()
        context.return_value = SimpleNamespace(
            dcc="maya", instance_id="bfc8c80d-9058-4bcf-bbe5-3faf9a31be89"
        )
        view = Mock(current_url="", is_loading=False)
        transport = Mock()
        url = "https://auroraview.localhost/index.html"
        bridge = WebBridge(
            view, url, "bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", transport, context, "maya"
        )
        self.addCleanup(bridge.close)
        bridge.install()

        nonce = bridge._nonce
        script = view.eval_js.call_args[0][0]
        self.assertLess(script.index("window.location.href"), script.index(nonce))
        self.assertIsNone(bridge.submit({"type": "read"}, nonce))
        self.assertFalse(bridge.ready("0" * 64))
        self.assertTrue(bridge.ready(nonce))

        bridge._reset()
        self.assertFalse(bridge.ready(nonce))
        view.current_url = "https://elsewhere.invalid/index.html"
        view.eval_js.reset_mock()
        bridge.bootstrap()
        view.eval_js.assert_not_called()
        self.assertFalse(bridge.ready(bridge._nonce))
        transport.call.assert_not_called()
