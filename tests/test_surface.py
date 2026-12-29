import sys
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop_ui, launch_protocol, surface  # noqa: E402
from dcc_assistant_host import qt_layout as host  # noqa: E402


class TestLinkedStartup(unittest.TestCase):
    def setUp(self):
        self.parent, self.timer, self.status = Mock(), Mock(), Mock()
        self.parent.isVisible.return_value = True
        self.source = SimpleNamespace(
            instance_id="bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", dcc="maya"
        )
        self.context = Mock(return_value=self.source)
        self.stub(patch.object(launch_protocol, "request_launch", side_effect=AssertionError))
        self.page = self.stub(patch.object(desktop_ui, "LinkedPage"))
        self.session = self.stub(patch.object(surface, "DesktopSession"))
        self.bridge = self.stub(patch.object(surface, "WebBridge"))
        self.bridge.return_value.document_ready = False
        self.views = []

        def mount(entry):
            view = Mock(current_url=surface.assistant_entry_url(), is_loading=False, is_alive=True)
            self.views.append(view)
            return surface.AssistantSurface(view, lambda _: view.timer, self.context)

        self.mount = Mock(side_effect=mount)
        self.panel = surface.LinkedSurface(
            self.parent, lambda _: self.timer, self.context, self.mount, self.status
        )
        self.addCleanup(self.panel.close)
        self.tick = self.timer.timeout.connect.call_args[0][0]

    def stub(self, change):
        result = change.start()
        self.addCleanup(change.stop)
        return result

    def open_page(self):
        result = Future()
        self.page.return_value.submit.return_value = result
        self.panel.host_shown()
        self.tick()
        result.set_result(Path("verified/index.html"))
        self.tick()
        return self.views[-1]

    def test_notifies_layout_once_after_the_first_confirmed_document(self):
        observations = []
        self.panel.on_first_ready(
            lambda: observations.append((self.panel.loading, self.status.call_args[0]))
        )
        with self.assertRaises(RuntimeError):
            self.panel.on_first_ready(Mock())
        view = self.open_page()
        view.timer.timeout.connect.call_args[0][0]()
        self.tick()
        self.assertFalse(observations)
        self.bridge.return_value.document_ready = True
        self.tick()
        self.assertEqual(observations, [(False, (None,))])
        self.panel._document_changed(self.panel._child)
        self.tick()
        self.assertEqual(len(observations), 1)
        with self.assertRaises(RuntimeError):
            self.panel.on_first_ready(Mock())

    def test_layout_callback_cannot_close_the_webview_on_error(self):
        with self.assertRaises(TypeError):
            self.panel.on_first_ready(None)
        self.panel.on_first_ready(Mock(side_effect=RuntimeError("released")))
        view = self.open_page()
        view.timer.timeout.connect.call_args[0][0]()
        self.bridge.return_value.document_ready = True
        with self.assertLogs(surface.__name__, level="WARNING"):
            self.tick()
        self.assertFalse(self.panel.loading)
        self.status.assert_called_with(None)
        view.close.assert_not_called()

    def test_closing_during_startup_row_removal_releases_the_observer(self):
        callback = Mock()
        self.panel.on_first_ready(callback)
        view = self.open_page()
        view.timer.timeout.connect.call_args[0][0]()
        self.bridge.return_value.document_ready = True
        self.status.side_effect = lambda reason: self.panel.close() if reason is None else None
        self.tick()
        callback.assert_not_called()
        self.assertIsNone(self.panel._first_ready)
        view.close.assert_called_once_with()

    def test_only_javascript_confirmation_finishes_startup(self):
        view = self.open_page()
        self.assertTrue(self.panel.loading)
        view.loadFinished.connect.call_args[0][0](True)
        view.timer.timeout.connect.call_args[0][0]()
        self.tick()
        self.assertTrue(self.panel.loading)
        self.status.assert_called_with("connecting")
        self.session.return_value.suppress_auto_launch.assert_called_once_with()
        self.bridge.return_value.document_ready = True
        self.tick()
        self.assertFalse(self.panel.loading)
        self.status.assert_called_with(None)
        self.timer.stop.assert_called()
        view.close.assert_not_called()

    def test_show_event_exception_reported_later_can_retry_with_a_new_view(self):
        view = self.open_page()
        self.bridge.return_value.install.side_effect = RuntimeError("0x8007139F /private/path")
        view.timer.timeout.connect.call_args[0][0]()
        view.close.assert_not_called()
        self.tick()
        self.assertFalse(self.panel.loading)
        self.status.assert_called_with("view_failed", None)
        self.bridge.return_value.close.assert_called_once_with()
        view.close.assert_called_once_with()
        view.deleteLater.assert_called_once_with()
        self.bridge.return_value.install.side_effect = None
        self.panel.retry()
        replacement = self.open_page()
        view.loadFinished.connect.call_args[0][0](False)
        replacement.timer.timeout.connect.call_args[0][0]()
        self.bridge.return_value.document_ready = True
        self.tick()
        self.status.assert_called_with(None)
        self.assertIsNot(view, replacement)
        replacement.close.assert_not_called()

    def test_failed_navigation_and_dead_view_stop_before_binding(self):
        view = self.open_page()
        view.loadFinished.connect.call_args[0][0](False)
        self.tick()
        self.status.assert_called_with("view_failed", None)
        self.panel.retry()
        view = self.open_page()
        view.is_alive = False
        self.tick()
        self.status.assert_called_with("view_failed", None)
        self.bridge.assert_not_called()
        view.deleteLater.assert_called_once_with()

    @patch.object(surface, "monotonic", return_value=0)
    def test_no_navigation_and_unanswered_javascript_have_separate_deadlines(self, now):
        view = self.open_page()
        now.return_value = 11
        self.tick()
        self.status.assert_called_with("view_timeout", None)
        view.deleteLater.assert_called_once_with()
        self.panel.retry()
        replacement = self.open_page()
        replacement.timer.timeout.connect.call_args[0][0]()
        self.tick()
        now.return_value = 27
        self.tick()
        self.status.assert_called_with("connect_timeout", None)
        replacement.deleteLater.assert_called_once_with()
        self.bridge.return_value.close.assert_called_once_with()
        self.bridge.return_value.document_ready = True
        self.tick()
        self.assertFalse(self.panel.loading)
        self.status.assert_called_with("connect_timeout", None)

    def test_cancelling_during_handshake_retires_the_child_exactly_once(self):
        view = self.open_page()
        view.timer.timeout.connect.call_args[0][0]()
        self.panel.cancel()
        self.status.assert_called_with("cancelled", None)
        self.panel.close()
        self.tick()
        self.bridge.return_value.close.assert_called_once_with()
        view.deleteLater.assert_called_once_with()

    def test_cancel_in_native_install_does_not_close_inside_the_callback(self):
        view = self.open_page()
        nested = []

        def install():
            view.timer.timeout.connect.call_args[0][0]()
            self.panel.cancel()
            nested.append(view.close.called)

        self.bridge.return_value.install.side_effect = install
        view.timer.timeout.connect.call_args[0][0]()
        self.assertEqual(nested, [False])
        self.bridge.return_value.install.assert_called_once_with()
        self.bridge.return_value.close.assert_called_once_with()
        view.deleteLater.assert_called_once_with()

    def test_navigation_inside_show_does_not_call_javascript_until_host_shown(self):
        factory = self.mount.side_effect

        def show(entry):
            child = factory(entry)
            view = self.views[-1]
            view.loadFinished.connect.call_args[0][0](True)
            view.timer.timeout.connect.call_args[0][0]()
            self.bridge.assert_not_called()
            self.tick()
            return child

        self.mount.side_effect = show
        view = self.open_page()
        self.mount.assert_called_once()
        view.timer.timeout.connect.call_args[0][0]()
        self.bridge.return_value.install.assert_called_once_with()

    def test_renderer_exit_after_handshake_rearms_recovery_outside_the_signal(self):
        view = self.open_page()
        view.timer.timeout.connect.call_args[0][0]()
        self.bridge.return_value.document_ready = True
        self.tick()
        self.assertFalse(self.panel.loading)
        view.renderProcessTerminated.connect.call_args[0][0](1, 1)
        view.close.assert_not_called()
        self.tick()
        self.status.assert_called_with("view_failed", None)
        view.deleteLater.assert_called_once_with()


class TestSurface(unittest.TestCase):
    def test_navigation_requests_one_fast_tick_then_returns_to_bounded_retries(self):
        view = Mock(current_url=surface.assistant_entry_url(), is_loading=False)
        timer = Mock()
        context = Mock(return_value=SimpleNamespace(instance_id=None))
        panel = surface.AssistantSurface(view, timer, context)
        self.addCleanup(panel.close)
        panel.host_shown()
        timer.return_value.start.assert_called_with(1)
        panel._start_navigation()
        panel._finish_navigation(True)
        context.assert_not_called()
        timer.return_value.start.assert_called_with(1)
        panel._attach()
        context.assert_called_once_with()
        timer.return_value.start.assert_called_with(500)

    def test_document_challenge_uses_the_same_core_url_on_each_platform(self):
        for platform in ("win32", "darwin", "linux"):
            with patch.object(sys, "platform", platform):
                self.assertEqual(
                    surface.assistant_entry_url(), "https://auroraview.localhost/index.html"
                )

    def test_adapter_receives_only_the_verified_entry_and_child_options(self):
        create = Mock()
        parent = object()
        entry = Path("verified/_web/index.html")
        result = surface.create_child_view(create, parent, entry)
        self.assertIs(result, create.return_value)
        create.assert_called_once_with(
            parent=parent,
            frontend=entry,
            embed_mode="child",
            debug=False,
            context_menu=False,
            allow_file_protocol=False,
            allow_new_window=False,
            capture_file_drop=False,
        )

    @patch.object(surface, "WebBridge")
    def test_initial_child_without_navigation_signals_requires_visible_completed_show(self, bridge):
        view = Mock(current_url="", is_loading=False)
        context = Mock(
            return_value=SimpleNamespace(
                instance_id="bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", dcc="maya"
            )
        )
        panel = surface.AssistantSurface(view, Mock(), read_context=context)
        self.addCleanup(panel.close)
        panel._attach()
        panel.host_shown()
        view.isVisible.return_value = False
        panel._attach()
        view.isVisible.return_value = True
        view.is_loading = True
        panel._attach()
        view.is_loading = False
        view.current_url = "https://example.invalid/"
        panel._attach()
        context.assert_not_called()
        view.current_url = ""
        panel._attach()
        bridge.return_value.install.assert_called_once_with()
        panel._start_navigation()
        panel._finish_navigation(False)
        panel.host_shown()
        panel._attach()
        bridge.return_value.bootstrap.assert_not_called()

    @patch.object(surface, "WebBridge")
    def test_waits_for_successful_initial_navigation_before_binding(self, bridge):
        view = Mock(current_url="", is_loading=False)
        clock = Mock()
        context = Mock(
            return_value=SimpleNamespace(
                instance_id="bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", dcc="maya"
            )
        )
        panel = surface.AssistantSurface(view, clock, read_context=context)
        self.addCleanup(panel.close)
        tick = clock.return_value.timeout.connect.call_args[0][0]
        start = view.loadStarted.connect.call_args[0][0]
        finish = view.loadFinished.connect.call_args[0][0]

        tick()
        finish(False)
        tick()
        view.current_url = "https://example.invalid/"
        finish(True)
        tick()
        context.assert_not_called()
        bridge.assert_not_called()

        view.current_url = surface.assistant_entry_url()
        finish(True)
        tick()
        bridge.return_value.install.assert_called_once_with()
        start()
        tick()
        bridge.return_value.bootstrap.assert_not_called()

    @patch.object(surface, "WebBridge")
    def test_verified_document_stops_idle_timer_and_navigation_rearms_it(self, bridge):
        view = Mock(current_url=surface.assistant_entry_url(), is_loading=False)
        timer = Mock()
        source = SimpleNamespace(instance_id="bfc8c80d-9058-4bcf-bbe5-3faf9a31be89", dcc="maya")
        panel = surface.AssistantSurface(view, lambda _: timer, lambda: source)
        self.addCleanup(panel.close)
        panel._finish_navigation(True)
        panel._attach()
        bridge.return_value.document_ready = True
        panel._attach()
        timer.stop.assert_called_once_with()
        bridge.return_value.bootstrap.assert_not_called()
        timer.start.reset_mock()
        panel._start_navigation()
        timer.start.assert_called_once_with(500)
        bridge.return_value.document_ready = False
        panel._attach()
        bridge.return_value.bootstrap.assert_not_called()
        panel._finish_navigation(True)
        panel._attach()
        bridge.return_value.bootstrap.assert_called_once_with()


class TestHost(unittest.TestCase):
    def test_panel_width_tracks_logical_dpi_and_caps_desktop_width(self):
        self.assertEqual(host.panel_sizes(96, 1920), (260, 380))
        self.assertEqual(host.panel_sizes(144, 1440), (390, 480))
        self.assertEqual(host.panel_sizes(192, 1468), (520, 520))
        self.assertEqual(host.panel_sizes(96, 410), (260, 260))

    def test_short_max_dock_becomes_one_on_screen_tool_window(self):
        dock, owner, core = Mock(), Mock(), Mock()
        dock.isFloating.return_value = False
        dock.logicalDpiX.return_value = 192
        dock.width.return_value, dock.height.return_value = 720, 14
        owner.width.return_value, owner.height.return_value = 1980, 1020
        area = owner.screen.return_value.availableGeometry.return_value
        area.width.return_value, area.height.return_value = 1920, 1024
        area.left.return_value, area.top.return_value = -1920, 0
        area.right.return_value, area.bottom.return_value = -1, 1023
        frame = owner.frameGeometry.return_value
        frame.right.return_value, frame.top.return_value = 35, -10
        host.fit_initial_panel(dock, owner, core, resize_height=True)
        dock.setFloating.assert_called_once_with(True)
        dock.resize.assert_called_once_with(720, 928)
        dock.move.assert_called_once_with(-745, 48)
