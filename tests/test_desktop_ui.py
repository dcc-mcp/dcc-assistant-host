"""Exercise native prewarming without a DCC, a real Desktop or a user's cache."""

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import CancelledError
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import build_kit  # noqa: E402

from dcc_assistant_host import (  # noqa: E402
    bundle,
    desktop,
    desktop_ui,
    launch_protocol,
    motion_archive,
    qt_assistant_panel,
    surface,
)
from dcc_assistant_host.context import SourceContext  # noqa: E402


def _zip(items):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as output:
        for name, value in items:
            output.writestr(name, value)
    return data.getvalue()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        fixture = self.server.fixture
        fixture.requests.append((self.path, self.headers))
        fixture.received.set()
        fixture.respond.wait(10)
        data = fixture.data
        self.send_response(fixture.status)
        self.send_header("Content-Type", "application/zip")
        if fixture.length is not False:
            self.send_header("Content-Length", str(fixture.length or len(data)))
        for name, value in fixture.headers.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass  # A refused response need not be consumed.

    def log_message(self, *args):
        pass


class DesktopUITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.sdk = self.home / "kit" / "python"
        self.package = self.sdk / "dcc_assistant_host"
        self.package.mkdir(parents=True)
        self.descriptor = self.home / "run" / "assistant-v1.json"
        self.descriptor.parent.mkdir()
        homes = ("HOME", "USERPROFILE", "LOCALAPPDATA", "CUEMESH_HOME")
        env = dict.fromkeys(homes, str(self.home))
        env.update(HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="")
        env.update(DCC_BUDDY_AUTOSTART="0", DCC_BUDDY_LAUNCH_DESKTOP="1")
        self._patch(patch.dict(os.environ, env))
        self.launch = self._patch(
            patch.object(launch_protocol, "request_launch", return_value=True)
        )
        self._patch(patch.object(bundle, "__file__", str(self.package / "bundle.py")))
        self.files = {
            "index.html": b'<link rel="stylesheet" href="./assets/style.css">',
            "host.js": b"host",
            "assets/style.css": b"css",
        }
        self.data = _zip(self.files.items())
        self.pins = {k: hashlib.sha256(v).hexdigest() for k, v in self.files.items()}
        self.pin = bundle.Release("test", hashlib.sha256(self.data).hexdigest())
        self._patch(patch.multiple(bundle, PIN=self.pin, _ASSETS=self.pins))
        self.headers = {}
        self.requests = []
        self.status = 200
        self.length = None
        self.received = threading.Event()
        self.respond = threading.Event()
        self.respond.set()
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.fixture = self
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_desktop)
        endpoint = "http://127.0.0.1:{}/assistant/v1".format(self.server.server_port)
        self.descriptor.write_text(json.dumps({"version": 1, "endpoint": endpoint}))

    def _patch(self, change):
        value = change.start()
        self.addCleanup(change.stop)
        return value

    def stop_desktop(self):
        self.respond.set()
        if self.thread.is_alive():
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
        if self.descriptor.exists():
            self.descriptor.unlink()

    def warm(self):
        return desktop_ui.prewarm().result(timeout=20)

    def link(self):
        self._patch(patch.object(bundle, "LINKED_KIT", True, create=True))
        marker = self.package / "linked-ui.sha256"
        marker.write_bytes((self.pin.sha256 + "\n").encode("ascii"))
        return marker

    def test_linked_panel_wakes_once_off_thread_then_fetches_when_desktop_appears(self):
        self.link()
        descriptor = self.descriptor.read_bytes()
        self.descriptor.unlink()
        instance = "f264bca6-f71e-4742-b9d3-8b96c5357bb7"
        threads = []

        def record_launch(*args):
            threads.append(threading.current_thread())
            return True

        self.launch.side_effect = record_launch
        page = desktop_ui.LinkedPage(SourceContext(instance, "maya-panel", "maya"))
        self.assertIsNone(page.submit().result(timeout=5))
        self.assertEqual(page.stage, "starting")
        self.assertIsNone(page.submit().result(timeout=5))
        self.assertEqual(page.stage, "waiting")
        self.launch.assert_called_once_with("maya", instance, os.getpid())
        self.assertIs(type(self.launch.call_args[0][2]), int)
        self.assertIsNot(threads[0], threading.current_thread())
        self.descriptor.write_bytes(descriptor)
        entry = page.submit().result(timeout=5)
        self.assertEqual(entry, bundle.packaged_entry())
        self.assertEqual(len(self.requests), 1)

    def test_download_and_verification_status_follow_the_real_transfer(self):
        self.link()
        page = desktop_ui.LinkedPage(None)
        self.respond.clear()
        downloading = threading.Event()
        progress = page._progress

        def observe(stage):
            progress(stage)
            if stage == "downloading":
                downloading.set()

        page._progress = observe
        result = page.submit()
        try:
            self.assertTrue(self.received.wait(5))
            self.assertTrue(downloading.wait(5))
            self.assertEqual(page.stage, "downloading")
            self.assertFalse(result.done())
        finally:
            self.respond.set()
        self.assertEqual(result.result(timeout=5), desktop_ui.cached_entry())
        self.assertEqual(page.stage, "verifying")
        self.launch.assert_not_called()

    def test_no_wake_for_prewarm_sync_lookup_or_disabled_activation(self):
        self.link()
        self.descriptor.unlink()
        with self.assertRaises(bundle.NotReady):
            self.warm()
        with self.assertRaises(bundle.NotReady):
            bundle.packaged_entry()
        with self.assertRaises(bundle.NotReady):
            desktop_ui._pending.result(timeout=5)
        for flag, value in (("DCC_BUDDY_AUTOSTART", "1"), ("DCC_BUDDY_LAUNCH_DESKTOP", "0")):
            with patch.dict(os.environ, {flag: value}):
                page = desktop_ui.LinkedPage(None)
                self.assertIsNone(page.submit().result(timeout=5))
                self.assertTrue(page.start_manually)
        self.launch.assert_not_called()

    def test_refused_listener_without_registration_requests_only_a_bare_launch(self):
        self.link()
        page = desktop_ui.LinkedPage(SourceContext(None, "maya-panel", "maya"))
        self.launch.return_value = False
        with patch("http.client.HTTPConnection.request", side_effect=ConnectionRefusedError):
            self.assertIsNone(page.submit().result(timeout=5))
            self.assertTrue(page.start_manually)
        self.launch.assert_called_once_with()
        self.assertEqual(page.submit().result(timeout=5), bundle.packaged_entry())
        self.assertEqual(len(self.requests), 1)

    def test_non_v4_identity_cannot_be_sent_as_a_launch_hint(self):
        self.link()
        self.descriptor.unlink()
        source = SourceContext("f264bca6-f71e-1742-b9d3-8b96c5357bb7", "maya-panel", "maya")
        self.assertIsNone(desktop_ui.LinkedPage(source).submit().result(timeout=5))
        self.launch.assert_called_once_with()

    def test_panel_rejects_missing_or_invalid_marker_even_with_an_offline_desktop(self):
        self.descriptor.unlink()
        page = desktop_ui.LinkedPage(None)
        with self.assertRaises(bundle.NotReady):
            page.submit().result(timeout=5)
        marker = self.link()
        marker.write_bytes(b"0" * 64 + b"\n")
        with self.assertRaises(bundle.NotReady):
            page.submit().result(timeout=5)
        self.link()
        os.link(str(marker), str(self.home / "other"))
        with self.assertRaises(bundle.NotReady):
            page.submit().result(timeout=5)
        self.launch.assert_not_called()

    def test_malformed_descriptor_rejection_and_bad_digest_are_terminal_without_launch(self):
        self.link()
        page = desktop_ui.LinkedPage(None)
        descriptor = self.descriptor.read_bytes()
        self.descriptor.write_bytes(b"{}")
        with self.assertRaises(bundle.NotReady):
            page.submit().result(timeout=5)
        self.descriptor.write_bytes(descriptor)
        self.data = b"private response"
        for status in (403, 404, 200):
            self.status = status
            with self.assertRaises(bundle.NotReady) as caught:
                page.submit().result(timeout=5)
            self.assertNotIn("private response", str(caught.exception))
        self.assertEqual(len(self.requests), 3)
        self.launch.assert_not_called()

    def test_losing_descriptor_after_get_never_launches_or_publishes(self):
        self.link()
        self.respond.clear()
        request = desktop_ui.LinkedPage(None).submit()
        try:
            self.assertTrue(self.received.wait(5))
            self.descriptor.unlink()
        finally:
            self.respond.set()
        with self.assertRaises(bundle.NotReady):
            request.result(timeout=5)
        with self.assertRaises(bundle.NotReady):
            desktop_ui.cached_entry()
        self.launch.assert_not_called()

    def test_marker_is_rechecked_before_activation_and_before_returning_an_entry(self):
        marker = self.link()

        def invalidated(**kwargs):
            marker.write_bytes(b"invalid")
            raise FileNotFoundError

        with patch.object(desktop, "desktop_endpoint", side_effect=invalidated):
            with self.assertRaises(bundle.NotReady):
                desktop_ui.LinkedPage(None).submit().result(timeout=5)
        self.link()
        self.respond.clear()
        request = desktop_ui.LinkedPage(None).submit()
        try:
            self.assertTrue(self.received.wait(5))
            marker.unlink()
        finally:
            self.respond.set()
        with self.assertRaises(bundle.NotReady):
            request.result(timeout=5)
        self.launch.assert_not_called()

    def test_cancellation_during_a_read_stops_consuming_the_archive(self):
        self.link()
        page = desktop_ui.LinkedPage(None)
        response = Mock(status=200)
        response.getheader.side_effect = lambda _, default=None: default

        def first_chunk(size):
            page.cancel()
            return b"x" if response.read1.call_count == 1 else b""

        response.read1.side_effect = first_chunk
        with patch("http.client.HTTPConnection") as http:
            http.return_value.getresponse.return_value.__enter__.return_value = response
            with self.assertRaises(CancelledError):
                page.submit().result(timeout=5)
            http.return_value.close.assert_called_once_with()
        response.read1.assert_called_once()
        self.launch.assert_not_called()

    def test_hot_linked_panel_returns_while_the_one_offline_wake_is_pending(self):
        self.link()
        entry = self.warm()
        self.stop_desktop()
        wake, release = threading.Event(), threading.Event()

        def start():
            wake.set()
            return release.wait(5)

        self.launch.side_effect = start
        page = desktop_ui.LinkedPage(None)
        try:
            self.assertEqual(page.submit().result(timeout=5), entry)
            self.assertTrue(wake.wait(2))
            self.assertEqual(page.submit().result(timeout=2), entry)
        finally:
            release.set()
        self.launch.assert_called_once_with()
        (entry.parent / "unexpected").write_bytes(b"other")
        with patch.object(desktop, "desktop_endpoint", side_effect=AssertionError):
            with self.assertRaises(bundle.NotReady):
                desktop_ui.LinkedPage(None).submit().result(timeout=5)
        self.launch.assert_called_once_with()

    def test_hot_online_check_is_one_shot_even_if_desktop_exits(self):
        self.link()
        entry = self.warm()
        page = desktop_ui.LinkedPage(None)
        with patch("socket.create_connection") as probe:
            self.assertEqual(page.submit().result(timeout=5), entry)
            desktop_ui._activation.submit(lambda: None).result(timeout=5)
            probe.assert_called_once_with(("127.0.0.1", self.server.server_port), timeout=3)
            self.stop_desktop()
            self.assertEqual(page.submit().result(timeout=5), entry)
            desktop_ui._activation.submit(lambda: None).result(timeout=5)
        self.assertEqual(len(self.requests), 1)
        self.launch.assert_not_called()

    def test_cancel_during_hot_probe_cannot_wake_desktop(self):
        self.link()
        entry = self.warm()
        page = desktop_ui.LinkedPage(None)
        probing, release = threading.Event(), threading.Event()

        def refused(*args, **kwargs):
            probing.set()
            release.wait(5)
            raise ConnectionRefusedError

        with patch("socket.create_connection", side_effect=refused):
            try:
                self.assertEqual(page.submit().result(timeout=5), entry)
                self.assertTrue(probing.wait(2))
                page.cancel()
            finally:
                release.set()
            desktop_ui._activation.submit(lambda: None).result(timeout=5)
        self.launch.assert_not_called()

    def test_cache_lookup_queues_delivery_without_disk_io_or_mounting_on_the_worker(self):
        self.link()
        entry = self.warm()
        posted, threads = threading.Event(), []
        marker = desktop_ui._linked_marker

        def lookup():
            threads.append(threading.current_thread())
            return marker()

        def queue(timer, signal, connection):
            posted.set()

        with patch.object(desktop_ui, "_linked_marker", side_effect=lookup):
            panel, tick, create, shared = self._open_qt_panel()
            core = sys.modules["qtpy"].QtCore
            core.QMetaObject.invokeMethod.side_effect = queue
            self.respond.clear()
            gate = desktop_ui._worker.submit(self.respond.wait, 5)
            try:
                panel.assistant.host_shown()
                core.QTimer.return_value.start.assert_called_with(0)
                tick()
                create.assert_not_called()
            finally:
                self.respond.set()
                gate.result(timeout=5)
            self.assertTrue(posted.wait(5))
            create.assert_not_called()
            tick()
            self.assertEqual(create.call_args[1]["frontend"], entry)
            self.assertTrue(panel.assistant.loading)
            shared.return_value.startup_state = "ready"
            tick()
            self.assertFalse(panel.assistant.loading)
            desktop_ui._activation.submit(lambda: None).result(timeout=5)
        self.assertTrue(threads)
        self.assertNotIn(threading.current_thread(), threads)
        self.launch.assert_not_called()

    def test_full_kit_keeps_synchronous_route_without_a_marker_stat(self):
        with patch.object(desktop_ui, "_linked_marker", side_effect=AssertionError):
            self.assertIsNone(qt_assistant_panel.linked_panel(None, None, None, None, None))
            with patch.object(bundle, "LINKED_KIT", True, create=True):
                self.assertTrue(desktop_ui.is_linked())
            with patch.object(bundle, "LINKED_KIT", "true", create=True):
                self.assertFalse(desktop_ui.is_linked())

    def test_compact_feedback_survives_show_and_hides_only_after_confirmation(self):
        self.link()
        panel, tick, create, shared = self._open_qt_panel()
        widgets = sys.modules["qtpy"].QtWidgets
        bar = widgets.QLabel.return_value
        shared.return_value.startup_state = "connecting"
        with patch.object(qt_assistant_panel, "monotonic", return_value=10) as now:
            panel.assistant.host_shown()
            tick()
            desktop_ui._worker.submit(lambda: None).result(timeout=5)
            tick()
            create.assert_called_once()
            tick()
            widgets.QLabel.assert_called_once()
            bar.setWordWrap.assert_called_once_with(True)
            bar.setText.assert_called_once_with("Opening chat…")
            now.return_value = 10.2
            tick()
            bar.setText.assert_called_with("Connecting to this scene…")
            bar.deleteLater.assert_not_called()
            shared.return_value.startup_state = "ready"
            tick()
            bar.deleteLater.assert_called_once_with()

    def test_compact_messages_are_plain_and_localized_without_fake_progress(self):
        for language, cancel, retry in (
            ("cn", "取消", "重试"),
            ("en", "Cancel", "Retry"),
            ("ja-JP", "キャンセル", "再試行"),
        ):
            with self.subTest(language=language):
                qt = SimpleNamespace(QtCore=Mock(), QtWidgets=Mock())
                with patch.dict(sys.modules, qtpy=qt), patch.object(
                    desktop_ui, "is_linked", return_value=True
                ):
                    panel = qt_assistant_panel.linked_panel(
                        Mock(), Mock(), Mock(), Mock(), Mock(), language=language
                    )
                    panel.host_shown()
                    qt.QtWidgets.QPushButton.return_value.setText.assert_called_with(cancel)
                    panel.cancel()
                    qt.QtWidgets.QPushButton.return_value.setText.assert_called_with(retry)
                    panel.close()
        for messages in qt_assistant_panel._MESSAGES.values():
            self.assertEqual(len(messages), 3)
            for message in messages:
                self.assertTrue(message.strip())
                self.assertFalse(set("<>%\n") & set(message))

    def test_cancelled_transfer_cannot_publish_or_cancel_an_independent_prewarm(self):
        self.link()
        page = desktop_ui.LinkedPage(None)
        self.respond.clear()
        attempt = page.submit()
        try:
            self.assertTrue(self.received.wait(5))
            prewarm = desktop_ui.prewarm()
            page.cancel()
        finally:
            self.respond.set()
        with self.assertRaises(CancelledError):
            attempt.result(timeout=5)
        self.assertEqual(prewarm.result(timeout=5), desktop_ui.cached_entry())
        self.assertEqual(len(self.requests), 2)
        self.launch.assert_not_called()

    def _open_qt_panel(self):
        class Widget:
            def __init__(self, parent):
                self.destroyed = Mock()

            def isVisible(self):
                return True

            def showEvent(self, event):
                pass

        widgets = Mock(QWidget=Widget)
        core, create, read = Mock(), Mock(), Mock(return_value=SourceContext(None, "panel", "maya"))
        core.QLocale.system.return_value.name.return_value = "en_US"
        self._patch(patch.dict(sys.modules, qtpy=SimpleNamespace(QtCore=core, QtWidgets=widgets)))
        shared = self._patch(patch.object(surface, "AssistantSurface"))
        panel = qt_assistant_panel.create_panel(create, read)
        self.addCleanup(panel.dispose)
        read.assert_not_called()
        create.assert_not_called()
        return panel, core.QTimer.return_value.timeout.connect.call_args[0][0], create, shared

    def test_qt_open_returns_before_download_and_mounts_in_the_same_panel(self):
        self.link()
        self.respond.clear()
        panel, tick, create, shared = self._open_qt_panel()
        panel.showEvent(None)
        try:
            tick()
            self.assertTrue(self.received.wait(5))
            tick()
            create.assert_not_called()
        finally:
            self.respond.set()
        desktop_ui._worker.submit(lambda: None).result(timeout=5)
        tick()
        tick()
        create.assert_called_once()
        self.assertIs(create.call_args[1]["parent"], panel)
        self.assertEqual(create.call_args[1]["frontend"], desktop_ui.cached_entry())
        self.launch.assert_not_called()
        shared.return_value.host_shown.assert_called_once_with()
        panel.dispose()
        shared.return_value.close.assert_called_once_with()

    def test_visible_panel_recovers_from_missing_desktop_without_reopening(self):
        self.link()
        descriptor = self.descriptor.read_bytes()
        self.descriptor.unlink()
        panel, tick, create, shared = self._open_qt_panel()
        tick()
        self.launch.assert_not_called()
        panel.assistant.host_shown()
        tick()
        desktop_ui._worker.submit(lambda: None).result(timeout=5)
        tick()
        self.launch.assert_called_once_with()
        create.assert_not_called()
        self.descriptor.write_bytes(descriptor)
        tick()
        desktop_ui._worker.submit(lambda: None).result(timeout=5)
        tick()
        create.assert_called_once()
        self.assertEqual(create.call_args[1]["frontend"], desktop_ui.cached_entry())
        self.assertEqual(len(self.requests), 1)
        shared.return_value.host_shown.assert_called_once_with()
        self.launch.assert_called_once_with()

    def test_busy_publisher_yields_to_the_panel_without_starting_desktop(self):
        self.link()
        self.descriptor.unlink()
        page = desktop_ui.LinkedPage(None)
        cache = desktop_ui._cache_directory(create=True)
        with desktop_ui._publisher(cache / (self.pin.sha256 + ".lock")):
            try:
                self.assertIsNone(page.submit().result(timeout=2))
            finally:
                page.cancel()
        self.launch.assert_not_called()

    def test_thin_host_never_fetches_on_open_and_works_after_desktop_exits(self):
        with patch.object(desktop, "desktop_endpoint", side_effect=AssertionError):
            with self.assertRaisesRegex(bundle.NotReady, "prewarm"):
                bundle.packaged_entry()
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_assets()
        self.assertEqual(list(self.package.iterdir()), [])
        entry = self.warm()
        self.assertEqual(len(self.requests), 1)
        path, headers = self.requests[0]
        self.assertEqual(path, "/assistant/v1/ui/{}/bundle.zip".format(self.pin.sha256))
        self.assertEqual(headers["Host"], "127.0.0.1:{}".format(self.server.server_port))
        for name in ("Authorization", "Cookie", "Origin", "Referer", "Proxy-Authorization"):
            self.assertNotIn(name, headers)
        self.stop_desktop()
        with patch.object(desktop, "desktop_endpoint", side_effect=AssertionError):
            self.assertEqual(self.warm(), entry)
            self.assertEqual(bundle.packaged_entry(), entry)
            root, assets, styles = bundle.packaged_assets(prefer_desktop=True)
            self.assertEqual(
                (root, assets, styles), (entry.parent, self.pins, ("assets/style.css",))
            )
        self.assertEqual(entry.parent.name, self.pin.sha256)
        self.assertEqual(list(self.package.iterdir()), [])
        self.assertEqual(surface.assistant_entry_url(), "https://auroraview.localhost/index.html")

    def test_full_kit_stays_offline_unless_selected_and_never_masks_damage_by_default(self):
        web = self.package / "_web"
        (web / "assets").mkdir(parents=True)
        for name, data in self.files.items():
            (web / name).write_bytes(data)
        (web / ".release-sha256").write_text(self.pin.sha256 + "\n")
        with patch.object(desktop_ui, "cached_entry", side_effect=AssertionError):
            self.assertEqual(bundle.packaged_entry(), web / "index.html")
        self.assertEqual(bundle.packaged_entry(prefer_desktop=True), web / "index.html")
        self.assertFalse(self.requests)
        entry = self.warm()
        self.assertEqual(bundle.packaged_assets()[0], web)
        self.assertEqual(bundle.packaged_assets(prefer_desktop=True)[0], entry.parent)
        (web / "host.js").write_bytes(b"damaged")
        with self.assertRaises(bundle.NotReady):
            bundle.packaged_entry()
        self.assertEqual(bundle.packaged_entry(prefer_desktop=True), entry)

    def test_coalesces_workers_and_refuses_descriptor_replacement_on_same_port(self):
        self.respond.clear()
        first = desktop_ui.prewarm()
        try:
            self.assertTrue(self.received.wait(5))
            self.assertFalse(first.done())
            self.assertIs(desktop_ui.prewarm(), first)
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_entry()
            self.descriptor.write_bytes(self.descriptor.read_bytes() + b" ")
        finally:
            self.respond.set()
        with self.assertRaisesRegex(bundle.NotReady, "retry"):
            first.result(timeout=10)
        self.assertEqual(len(self.requests), 1)
        with self.assertRaises(bundle.NotReady):
            bundle.packaged_entry()
        self.assertEqual(self.warm(), bundle.packaged_entry())

    def test_old_desktop_redirect_truncation_oversize_and_wrong_digest(self):
        data = self.data
        for status, headers, length, body in (
            (404, {}, None, b"old Desktop"),
            (302, {"Location": "/unexpected"}, None, data),
            (206, {}, None, data),
            (200, {"Content-Range": "bytes 0-10/11"}, None, data),
            (200, {"Transfer-Encoding": "chunked"}, None, data),
            (200, {"Content-Encoding": "gzip"}, None, data),
            (200, {}, len(data) + 1, data),
            (200, {}, desktop_ui._MAX_BYTES + 1, data),
            (200, {}, None, data[:-1] + bytes([data[-1] ^ 1])),
        ):
            with self.subTest(status=status, length=length, headers=headers):
                self.status, self.headers, self.length, self.data = status, headers, length, body
                before = len(self.requests)
                with self.assertRaises(bundle.NotReady):
                    self.warm()
                self.assertEqual(len(self.requests), before + 1)
                with self.assertRaises(bundle.NotReady):
                    bundle.packaged_entry()
        self.assertFalse(list(self.home.rglob(self.pin.sha256)))

    def test_response_without_a_length_is_still_bounded_before_zip_parsing(self):
        self.length = False
        with patch.object(desktop_ui, "_MAX_BYTES", len(self.data) - 1):
            with patch.object(zipfile, "ZipFile", side_effect=AssertionError):
                with self.assertRaises(bundle.NotReady):
                    self.warm()
        self.assertEqual(self.warm(), bundle.packaged_entry())

    def test_different_pin_cannot_use_an_old_cache_or_accept_its_service_reply(self):
        entry = self.warm()
        other = bundle.Release("older", "a" * 64)
        with patch.object(bundle, "PIN", other):
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_entry()
            with self.assertRaises(bundle.NotReady):
                self.warm()
            self.assertIn(other.sha256, self.requests[-1][0])
        self.assertEqual(bundle.packaged_entry(), entry)
        with patch.object(bundle, "PIN", None), self.assertRaises(bundle.NotReady):
            self.warm()
        self.assertEqual(len(self.requests), 2)

    def test_rejects_foreign_endpoint_without_connecting(self):
        for address in (
            "http://localhost:4567/assistant/v1",
            "http://127.0.0.1:4567/assistant/v1?url=http://example.invalid",
            "http://127.0.0.1:4567/elsewhere",
            "http://127.0.0.1:4567@example.invalid/assistant/v1",
        ):
            self.descriptor.write_text(json.dumps({"version": 1, "endpoint": address}))
            with patch("http.client.HTTPConnection", side_effect=AssertionError):
                with self.assertRaises(bundle.NotReady):
                    self.warm()
        self.assertFalse(self.requests)

    def test_unavailable_or_malformed_descriptor_is_recoverable_and_never_starts_desktop(self):
        descriptor = self.descriptor.read_bytes()
        self.descriptor.unlink()
        with patch.object(desktop, "_start_packaged_service", side_effect=AssertionError):
            with self.assertRaisesRegex(bundle.NotReady, "retry"):
                self.warm()
            for raw in (b"[]", b"{", b"null", b"x" * 4097):
                self.descriptor.write_bytes(raw)
                with self.assertRaisesRegex(bundle.NotReady, "retry"):
                    self.warm()
            self.assertFalse(self.requests)
            self.descriptor.write_bytes(descriptor)
            self.assertEqual(self.warm(), bundle.packaged_entry())

    def test_never_writes_below_a_managed_installation_or_the_sdk(self):
        receipt = self.home / ".dcc-buddy.json"
        receipt.write_bytes(b"untouched")
        with self.assertRaises(bundle.NotReady):
            self.warm()
        self.assertEqual(receipt.read_bytes(), b"untouched")
        receipt.unlink()
        with patch.dict(os.environ, HOME=str(self.sdk), LOCALAPPDATA=str(self.sdk)):
            with self.assertRaises(bundle.NotReady):
                self.warm()
        self.assertFalse(self.requests)
        self.assertEqual(list(self.sdk.iterdir()), [self.package])

    def test_redirected_cache_and_nested_directory_are_rejected(self):
        outside = self.home / "outside"
        outside.mkdir()
        cache = desktop_ui._cache_directory(create=True)
        cache.rmdir()

        def redirect(link, target):
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)
            try:
                with self.assertRaises(bundle.NotReady):
                    self.warm()
                with self.assertRaises(bundle.NotReady):
                    bundle.packaged_entry()
            finally:
                if os.name == "nt":
                    os.rmdir(str(link))
                else:
                    link.unlink()

        redirect(cache, outside)
        self.assertFalse(self.requests)
        self.assertFalse(list(outside.iterdir()))
        entry = self.warm()
        assets = entry.parent / "assets"
        assets.rename(outside / "assets")
        redirect(assets, outside / "assets")
        self.assertEqual((outside / "assets/style.css").read_bytes(), b"css")
        self.assertEqual(len(self.requests), 1)

    def test_even_authenticated_zips_must_match_every_regular_file(self):
        link = zipfile.ZipInfo("host.js")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        reparse = zipfile.ZipInfo("host.js")
        reparse.external_attr = stat.FILE_ATTRIBUTE_REPARSE_POINT
        files = list(self.files.items())
        for entries in (
            files[:-1],
            files + [("other", b"")],
            files + [("../escape", b"")],
            files + [("HOST.js", b"")],
            [files[0], (link, b"host"), files[2]],
            [files[0], (reparse, b"host"), files[2]],
            [files[0], ("host.js", b"wrong"), files[2]],
        ):
            self.data = _zip(entries)
            pin = self.pin._replace(sha256=hashlib.sha256(self.data).hexdigest())
            with patch.object(bundle, "PIN", pin), patch.object(
                desktop_ui, "_write_release", side_effect=AssertionError
            ), self.assertRaises(bundle.NotReady):
                self.warm()
            self.assertFalse(list(self.home.rglob(pin.sha256)))
            self.assertFalse(list(self.home.rglob(".staging-*")))
        self.assertFalse(list(self.home.rglob("escape")))

    def test_corruption_is_rechecked_and_repaired_only_by_background_prewarm(self):
        entry = self.warm()
        for name in ("host.js", ".release-sha256", "assets/style.css"):
            item = entry.parent / name
            item.write_bytes(b"x" * item.stat().st_size)
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_assets()
            self.assertEqual(self.warm(), entry)
            self.assertEqual(bundle.packaged_entry(), entry)
        self.assertEqual(len(self.requests), 4)

    def test_failed_publication_never_exposes_a_partial_tree(self):
        with patch.object(Path, "rename", side_effect=PermissionError("busy")):
            with self.assertRaises(bundle.NotReady):
                self.warm()
        self.assertFalse(list(self.home.rglob(".staging-*")))
        with self.assertRaises(bundle.NotReady):
            bundle.packaged_entry()
        self.assertEqual(self.warm(), bundle.packaged_entry())

    def test_unknown_paths_and_hard_links_are_never_served_or_removed(self):
        entry = self.warm()
        extra = entry.parent / "unexpected"
        extra.mkdir()
        with self.assertRaisesRegex(bundle.NotReady, "unexpected files"):
            bundle.packaged_entry()
        with self.assertRaisesRegex(bundle.NotReady, "unexpected files"):
            self.warm()
        extra.rmdir()
        host = entry.parent / "host.js"
        outside = self.home / "original"
        os.link(str(host), str(outside))
        with self.assertRaises(bundle.NotReady):
            bundle.packaged_entry()
        with self.assertRaises(bundle.NotReady):
            self.warm()
        self.assertEqual(outside.read_bytes(), b"host")
        self.assertEqual(len(self.requests), 1)

    def _install_thin_fixture(self):
        for source in (ROOT / "src/dcc_assistant_host").glob("*.py"):
            if source.name == "bundle.py":
                rendered = build_kit._kit_bundle(source.read_bytes(), bundle.PIN, bundle._ASSETS)
                (self.package / source.name).write_bytes(rendered)
            else:
                shutil.copyfile(str(source), str(self.package / source.name))

    def _cli(self):
        return subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                str(ROOT / "tools/prewarm_desktop_ui.py"),
                "--sdk-root",
                str(self.sdk),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(os.environ, DCC_BUDDY_LAUNCH_DESKTOP="0"),
        )

    def test_cli_serializes_cold_native_processes(self):
        self._install_thin_fixture()
        self.respond.clear()
        clients = [self._cli() for _ in range(3)]
        try:
            self.assertTrue(self.received.wait(10))
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_entry()
        finally:
            self.respond.set()
            outputs = [p.communicate(timeout=20) for p in clients]
        for process, (stdout, stderr) in zip(clients, outputs):
            self.assertEqual(process.returncode, 0, stderr)
            self.assertIn(self.pin.sha256.encode("ascii"), stdout)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.warm(), bundle.packaged_entry())
        self.assertFalse((self.package / "__pycache__").exists())
        self.assertFalse((self.package / "_web").exists())

    def test_cli_reports_an_old_desktop_without_printing_its_response(self):
        self._install_thin_fixture()
        self.status = 404
        self.data = b"sensitive response"
        process = self._cli()
        stdout, stderr = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 1)
        self.assertFalse(stdout)
        self.assertIn(b"retry", stderr)
        self.assertNotIn(self.data, stderr)
        self.assertNotIn(b"Traceback", stderr)

    @unittest.skipUnless(
        os.environ.get("DCC_BUDDY_TEST_LINKED_ARCHIVE"), "linked ZIP is not configured"
    )
    def test_real_linked_kit_download_and_offline_mount(self):
        archive = Path(os.environ["DCC_BUDDY_TEST_LINKED_ARCHIVE"])
        pin = motion_archive.LINKED
        _, self.data, digests = build_kit._web_payload(archive, pin)
        self.assertEqual(len(self.data), motion_archive.LINKED_SIZE)
        self.assertEqual(len(digests), motion_archive.LINKED_MEMBERS)
        with patch.multiple(bundle, PIN=pin, _ASSETS=digests):
            self._install_thin_fixture()
            process = self._cli()
            _, errors = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, errors)
            self.assertEqual(len(self.requests), 1)
            self.stop_desktop()
            root, files, styles = bundle.packaged_assets()
            self.assertEqual(files, digests)
            self.assertTrue(styles)
            self.assertEqual(
                sum((root / n).stat().st_size for n in files), motion_archive.LINKED_EXPANDED
            )
            self.assertEqual(self.warm(), root / "index.html")
            (root / "host.js").write_bytes(b"corruption")
            with self.assertRaises(bundle.NotReady):
                self.warm()
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_assets()
