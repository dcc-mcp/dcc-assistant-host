import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import qt_layout as host  # noqa: E402
from dcc_assistant_host import surface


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
