"""Activation never touches the registry, a real Desktop or the Windows chooser here."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402
from dcc_assistant_host import launch_protocol as launch  # noqa: E402

ID = "3afabc19-ac34-418b-8b24-d57b211d3caf"
ROUTE = "dcc-buddy://launch?dcc=maya&instanceId=" + ID + "&dccPid=18436"


class LaunchProtocolTests(unittest.TestCase):
    def setUp(self):
        self.enter(patch.dict(os.environ, DCC_BUDDY_AUTOSTART="0", DCC_BUDDY_LAUNCH_DESKTOP="1"))
        self.enter(patch.object(launch, "_last_launch", None))
        self.enter(patch.object(os, "getpid", return_value=18436))
        self.open = self.enter(patch.object(os, "startfile", create=True))
        self.check = self.enter(patch.object(launch, "_registered", return_value=True))
        self.desktop = desktop.DesktopSession(ID, "maya")

    def enter(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def test_url_contains_only_bound_identity_or_nothing(self):
        self.assertEqual(launch.launch_url(), "dcc-buddy://launch")
        for app in ("maya", "3dsmax", "houdini", "blender", "unreal"):
            self.assertEqual(launch.launch_url(app, ID.upper(), 18436), ROUTE.replace("maya", app))
        for args in [
            ("maya", None, 18436),
            (None, ID, 18436),
            ("maya", ID, None),
            ("maya", "not-an-id", 18436),
            ("maya", ID.replace("-418b", "-118b"), 18436),
            ("maya", ID.replace("-8b24", "-db24"), 18436),
            ("unknown", ID, 18436),
            ("maya", ID, True),
            ("maya", ID, "1"),
            ("maya", ID, 0),
            ("maya", ID, 2**32),
        ]:
            with self.assertRaises(ValueError):
                launch.launch_url(*args)

    def test_no_program_other_platform_and_disabled_modes_never_open_the_chooser(self):
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(launch.request_launch())
        with patch.object(sys, "platform", "win32"):
            with patch.dict(os.environ, DCC_BUDDY_AUTOSTART="1"):
                self.assertFalse(launch.request_launch())
            with patch.dict(os.environ, DCC_BUDDY_LAUNCH_DESKTOP="0"):
                self.assertFalse(launch.request_launch())
            self.assertFalse(launch.request_launch("maya", ID, 999))
            self.check.return_value = False
            self.assertFalse(launch.request_launch())
            self.check.side_effect = FileNotFoundError
            self.assertFalse(launch.request_launch())
        self.open.assert_not_called()

    def test_one_shell_call_for_concurrent_panel_open_and_cache_warmup(self):
        with patch.object(sys, "platform", "win32"), patch.object(
            launch, "monotonic", return_value=1
        ) as clock:
            self.assertTrue(launch.request_launch("maya", ID, 18436))
            self.assertTrue(launch.request_launch())
            self.open.assert_called_once_with(ROUTE)
            clock.return_value = 6.1
            self.assertTrue(launch.request_launch())
            self.assertEqual(self.open.call_args_list[-1], call("dcc-buddy://launch"))

    def test_first_offline_read_discovers_new_owner_without_waiting_for_next_poll(self):
        for missing in (FileNotFoundError(), ConnectionRefusedError()):
            host = desktop.DesktopSession(ID, "maya")
            with patch.object(sys, "platform", "win32"), patch.object(
                launch, "_last_launch", None
            ), patch.object(
                desktop, "desktop_endpoint", side_effect=[missing, (222, "v2"), (222, "v2")]
            ), patch.object(host, "_post", return_value={"grant": "a" * 64}) as post, patch.object(
                host, "_snapshot", return_value="connected"
            ):
                self.assertEqual(host.call({"type": "read"}), "connected")
                post.assert_called_once_with("bootstrap", {}, timeout=60)
            # Explicit Desktop exit while a panel survives must not restart it.
            with patch.object(desktop, "desktop_endpoint", side_effect=FileNotFoundError):
                with self.assertRaises(FileNotFoundError):
                    host.call({"type": "read"})
            self.open.assert_called_once_with(ROUTE)
            self.open.reset_mock()

    def test_old_port_is_skipped_and_gateway_startup_retries_only_a_rejected_bootstrap(self):
        host = self.desktop
        with patch.object(desktop, "request_launch", return_value=True) as wake, patch.object(
            desktop,
            "desktop_endpoint",
            side_effect=[(7, "old"), (7, "old"), (7, "new"), (7, "new"), (7, "new"), (7, "new")],
        ), patch.object(
            host,
            "_post",
            side_effect=[
                ConnectionRefusedError(),
                desktop._DesktopRejected(503),
                {"grant": "a" * 64},
            ],
        ) as post, patch.object(host, "_snapshot", return_value="recovered"), patch.object(
            host._closing, "wait", return_value=False
        ):
            self.assertEqual(host.call({"type": "read"}), "recovered")
            self.assertEqual([x[0][0] for x in post.call_args_list], ["bootstrap"] * 3)
            wake.assert_called_once_with("maya", ID, 18436)

    def test_missing_protocol_is_attempted_once_per_open_and_no_write_is_replayed(self):
        with patch.object(desktop, "request_launch", return_value=False) as wake, patch.object(
            desktop, "desktop_endpoint", side_effect=FileNotFoundError
        ):
            with self.assertRaises(RuntimeError):
                self.desktop.call({"type": "send", "text": "pending"})
            wake.assert_not_called()
            for _ in range(3):
                with self.assertRaises(FileNotFoundError):
                    self.desktop.call({"type": "read"})
            wake.assert_called_once_with("maya", ID, 18436)

    def test_close_cancels_the_descriptor_wait(self):
        with patch.object(desktop, "request_launch", return_value=True), patch.object(
            desktop, "desktop_endpoint", side_effect=FileNotFoundError
        ) as endpoint, patch.object(self.desktop._closing, "wait", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Waiting"):
                self.desktop.call({"type": "read"})
            self.assertEqual(endpoint.call_count, 1)

    def test_linked_surface_waits_for_its_first_owner_but_never_wakes_a_second_time(self):
        host = self.desktop
        host.suppress_auto_launch()
        with patch.object(desktop, "request_launch") as wake, patch.object(
            desktop, "desktop_endpoint", side_effect=FileNotFoundError
        ), patch.object(host, "_read_after_launch", return_value="ready") as wait:
            self.assertEqual(host.call({"type": "read"}), "ready")
            with self.assertRaises(FileNotFoundError):
                host.call({"type": "read"})
            wait.assert_called_once()
            wake.assert_not_called()
            self.assertFalse(host._closing.is_set())

    def test_invalid_descriptor_denial_and_timeout_are_not_absent_owner_signals(self):
        with patch.object(desktop, "request_launch") as wake:
            for error in (
                ValueError(),
                PermissionError(),
                TimeoutError(),
                desktop._DesktopRejected(401),
            ):
                with patch.object(desktop, "desktop_endpoint", side_effect=error):
                    with self.assertRaises(type(error)):
                        self.desktop.call({"type": "read"})
            wake.assert_not_called()


class RegistrationTests(unittest.TestCase):
    def test_only_desktop_command_with_exact_quoted_argument_is_accepted(self):
        command = r'"C:\Program Files\DCC Buddy\dcc-mcp-desktop.exe" --protocol "%1"'
        fake = SimpleNamespace(
            HKEY_CLASSES_ROOT=1, REG_SZ=1, OpenKey=MagicMock(), QueryValueEx=MagicMock()
        )
        with patch.dict(sys.modules, winreg=fake), patch.object(Path, "is_file", return_value=True):
            for value in (
                command,
                command + " --extra",
                command.replace("dcc-mcp-desktop", "other"),
                command.replace('"%1"', "%1"),
                command.replace("C:", r"\\server"),
            ):
                fake.QueryValueEx.side_effect = [("", 1), (value, 1), FileNotFoundError()]
                self.assertEqual(launch._registered(), value == command)
            fake.QueryValueEx.side_effect = [("", 1), (command, 1), ("delegate", 1)]
            self.assertFalse(launch._registered())
            fake.QueryValueEx.side_effect = [("", 1), (command, 1), FileNotFoundError()]
            with patch.object(Path, "is_file", return_value=False):
                self.assertFalse(launch._registered())


if __name__ == "__main__":
    unittest.main()
