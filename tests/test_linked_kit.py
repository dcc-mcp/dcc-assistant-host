"""Trusted offline kit -> thin deployment -> native page, using disposable profiles."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import build_kit  # noqa: E402
import make_linked_kit as linked  # noqa: E402
from test_desktop_ui import _Handler, _zip  # noqa: E402
from test_kit import wheel  # noqa: E402

from dcc_assistant_host import installer  # noqa: E402

SDK = installer.SDK
digest = build_kit.digest


class LinkedKitTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.prefix = self.root / "private kit"
        self.current = self.prefix / "current"
        self.full = self.root / "full/DCC-Buddy"
        self.source = self.root / "linked/DCC-Buddy"
        self.output = self.root / "linked.zip"
        self.descriptor = self.root / "run/assistant-v1.json"
        home = dict.fromkeys(
            ("HOME", "USERPROFILE", "LOCALAPPDATA", "CUEMESH_HOME"), str(self.root)
        )
        for change in (
            patch.dict(os.environ, home),
            patch.object(installer, "_is_admin", return_value=False),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.data = _zip(
            [
                ("index.html", b'<link rel="stylesheet" href="./assets/style.css">'),
                ("host.js", b"host"),
                ("assets/style.css", b"style"),
                ("LICENSE", b"web license"),
                ("NOTICE", b"notice"),
                ("legal/THIRD-PARTY-NOTICES.txt", b"component licenses"),
            ]
        )
        self.full_pin = self._build_full()

    def _build_full(self):
        archive = self.root / "dcc-assistant-web-0.1.1.zip"
        archive.write_bytes(self.data)
        host = {
            "maya_assistant/" + name: b"# test module"
            for name in (
                "host.py",
                "bundle.py",
                "context.py",
                "surface.py",
                "diagnostics.py",
                "plug_ins/maya_ai_assistant_plugin.py",
            )
        }
        wheels = [
            wheel(self.root / "sdk.whl", build_kit.SDK),
            wheel(self.root / "maya.whl", "maya-assistant", extra=host),
            wheel(
                self.root / "av.whl",
                "auroraview-maya",
                extra={"auroraview_maya/frontend.py": b"# adapter"},
            ),
            wheel(self.root / "ue.whl", "unreal-assistant"),
        ]
        service = self.root / build_kit.SERVICE
        service.write_bytes(b"inert service")
        (self.root / "LICENSE").write_bytes(b"service license")
        output = self.root / "full.zip"
        info = build_kit.build(
            wheels,
            archive,
            output,
            service,
            digest(service.read_bytes()),
            self.root,
            web_sha256=digest(self.data),
        )
        with zipfile.ZipFile(output) as kit:
            kit.extractall(self.full.parent)
        return info["manifest_sha256"]

    def _derive(self):
        info = linked.build(self.full, self.full_pin, self.output)
        with zipfile.ZipFile(self.output) as kit:
            kit.extractall(self.source.parent)
        self.pin = info["manifest_sha256"]
        return info

    def _serve(self):
        self.status, self.length, self.headers = 200, None, {}
        self.requests = []
        self.received, self.respond = threading.Event(), threading.Event()
        self.respond.set()
        server = HTTPServer(("127.0.0.1", 0), _Handler)
        server.fixture = self
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        address = "http://127.0.0.1:{}/assistant/v1".format(server.server_port)
        self.descriptor.parent.mkdir()
        self.descriptor.write_text(json.dumps({"version": 1, "endpoint": address}))

    def _cli(self, command, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = installer.main([command, "--prefix", str(self.prefix), *args])
        self.assertEqual(status, 0 if ok else 1, err.getvalue() or out.getvalue())
        return json.loads(out.getvalue()) if ok else err.getvalue()

    def _install(self, full=False, ok=True):
        return self._cli(
            "install",
            "--source",
            str(self.full if full else self.source),
            "--manifest-sha256",
            self.full_pin if full else self.pin,
            ok=ok,
        )

    def _python(self, *args):
        return (
            subprocess.run(
                [sys.executable, "-I", "-S", "-B", *map(str, args)],
                capture_output=True,
                timeout=30,
                check=True,
            )
            .stdout.decode()
            .strip()
        )

    def test_derivation_is_reproducible_and_strips_native_content_and_unsupported_hosts(self):
        info = self._derive()
        second = self.root / "second.zip"
        linked.build(self.full, self.full_pin, second, ["maya"])
        self.assertEqual(self.output.read_bytes(), second.read_bytes())
        self.assertEqual(info["source_manifest_sha256"], self.full_pin)
        self.assertEqual(info["sha256"], digest(self.output.read_bytes()))
        self.assertEqual(info["hosts"], ["maya"])
        package = installer.Package(self.source, self.pin)
        package.verify()
        self.assertIsNone(package.meta["service"])
        for name in package.files:
            self.assertNotIn("/_web/", name)
            self.assertNotIn("unreal", name)
            self.assertNotIn("_native", name)
            self.assertFalse(name.endswith((".zip", ".exe", ".html", ".js", ".pyc")))
        self.assertIn("python/maya_assistant/diagnostics.py", package.files)
        self.assertIn(b"LINKED_KIT = True", (self.source / (SDK + "bundle.py")).read_bytes())
        if package.meta["web"]["version"] in ("0.1.8", "0.1.9", "0.1.10", "0.1.11"):
            self.assertIn(SDK + "workbench_input.py", package.files)
        self.assertIn("licenses/dcc-assistant-web/legal/THIRD-PARTY-NOTICES.txt", package.files)
        self.assertEqual(
            (self.source / installer.LINKED_MARKER).read_bytes(),
            (digest(self.data) + "\n").encode("ascii"),
        )
        with self.assertRaises(FileExistsError):
            linked.build(self.full, self.full_pin, self.output)
        installer.Package(self.full, self.full_pin).verify()

    def test_rejects_wrong_source_mismatched_assets_and_repackaging(self):
        for host in ("unreal", "blender", "houdini"):
            with self.assertRaises(ValueError):
                linked.build(self.full, self.full_pin, self.output, [host])
        with self.assertRaises(ValueError):
            linked.build(self.full, "0" * 64, self.output)
        self._derive()
        other = self.root / "bad.zip"
        with self.assertRaises(ValueError):
            linked.build(self.source, self.pin, other)
        name = installer.WEB + "host.js"
        (self.full / name).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            linked.build(self.full, self.full_pin, other)
        manifest = self.full / installer.MANIFEST
        meta = json.loads(manifest.read_bytes())
        meta["files"][name] = digest(b"changed")
        manifest.write_bytes(json.dumps(meta).encode())
        with self.assertRaisesRegex(ValueError, "SDK file pins"):
            linked.build(self.full, digest(manifest.read_bytes()), other)
        self.assertFalse(other.exists())

    def test_linked_channel_and_exact_marker_are_mandatory_even_for_rehashed_manifests(self):
        self._derive()
        manifest = self.source / installer.MANIFEST
        raw = manifest.read_bytes()
        for change in (
            {"channel": "integration-preview"},
            {"hosts": ["unreal"]},
            {"service": {"name": "unexpected"}},
            {"assets_sha256": "0" * 64},
            {"web": {"version": "0.2.0", "sha256": digest(self.data)}},
            {"authorization": "not allowed"},
        ):
            with self.subTest(change=change):
                meta = json.loads(raw)
                meta.update(change)
                manifest.write_bytes(json.dumps(meta).encode())
                self.pin = digest(manifest.read_bytes())
                self._install(ok=False)
        for name in (
            installer.ENTRY,
            installer.LINKED_MARKER,
            "unreal/a.zip",
            "credentials.json",
            SDK + "_native/dcc-buddy-service.exe",
        ):
            meta = json.loads(raw)
            meta["files"][name] = digest(b"unknown")
            manifest.write_bytes(json.dumps(meta).encode())
            with self.assertRaises(ValueError):
                installer.Package(self.source, digest(manifest.read_bytes()))
        self.assertFalse(self.prefix.exists())

    def test_mixed_upgrade_rollback_doctor_and_uninstall_keep_full_verification(self):
        self._derive()
        with patch.object(installer, "_warm_linked", side_effect=AssertionError):
            self.assertEqual(self._install(full=True)["action"], "installed")
        result = self._install()
        self.assertEqual((result["action"], result["desktop_ui"]), ("upgraded", "pending"))
        self.assertFalse((self.current / installer.WEB).exists())
        with patch.object(installer, "_warm_linked", side_effect=AssertionError):
            self.assertEqual(self._cli("doctor")["previous"], self.full_pin)
            self.assertEqual(self._cli("rollback")["current"], self.full_pin)
            entry = self.current / installer.ENTRY
            original = entry.read_bytes()
            entry.write_bytes(b"tampered")
            for command in ("doctor", "rollback", "uninstall"):
                self._cli(command, ok=False)
            entry.write_bytes(original)
            self.assertEqual(self._cli("rollback")["current"], self.pin)
            self.assertEqual(self._cli("doctor")["current"], self.pin)
            marker = self.current / installer.LINKED_MARKER
            data = marker.read_bytes()
            marker.write_bytes(b"tampered")
            self._cli("uninstall", ok=False)
            marker.write_bytes(data)
            self._cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_install_and_repeat_check_use_verified_cache_without_mutating_slots(self):
        self._derive()
        self._serve()
        self.assertEqual(self._install()["desktop_ui"], "ready")
        entry = self._python(self.current / installer.PREWARM)
        self.assertEqual(
            Path(entry).read_bytes(), b'<link rel="stylesheet" href="./assets/style.css">'
        )
        self.assertEqual(self._install()["desktop_ui"], "ready")
        self.assertEqual(len(self.requests), 1)
        Path(entry).write_bytes(b"damaged")
        self.assertEqual(self._install()["desktop_ui"], "ready")
        self.assertEqual(len(self.requests), 2)
        self.descriptor.unlink()
        self.assertEqual(self._install()["desktop_ui"], "ready")
        self.assertFalse((self.current / installer.WEB).exists())
        self.assertEqual(self._cli("doctor")["cache_files"], 0)
        self._cli("uninstall")
        self.assertTrue(Path(entry).is_file())

    def test_cold_open_automatically_recovers_after_desktop_starts(self):
        self._derive()
        self.assertEqual(self._install()["desktop_ui"], "pending")
        self._serve()
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from dcc_assistant_host import bundle, desktop_ui
try:
    bundle.packaged_entry()
except bundle.NotReady as exc:
    assert "reopen" in str(exc)
else:
    raise AssertionError("a cold open must return immediately")
entry = desktop_ui._pending.result(timeout=10)
assert bundle.packaged_assets()[0] == entry.parent
print(entry)
"""
        entry = Path(self._python("-c", code, self.current / "python"))
        self.assertEqual(entry.parent.name, digest(self.data))
        self.assertEqual(len(self.requests), 1)
        self.assertFalse((self.current / installer.WEB).exists())

    def test_qa_compatibility_copy_is_separate_and_the_sdk_still_mounts_the_cache(self):
        self._derive()
        self._serve()
        self.assertEqual(self._install()["desktop_ui"], "ready")
        target = self.root / "QA"
        args = (
            self.current / installer.PREWARM,
            "--qa-root",
            target,
            "--manifest-sha256",
            self.pin,
        )
        with patch.object(installer, "_is_admin", return_value=False):
            import prewarm_desktop_ui

            package = installer.verified_current(self.prefix, self.pin)
            entry = Path(self._python(self.current / installer.PREWARM))
            inventory = installer._web_assets(
                (self.current / (SDK + "bundle.py")).read_bytes(), package.meta["web"]
            )
            prewarm_desktop_ui._qa_copy(installer, package, entry, inventory, target)
        self.assertEqual((target / installer.ENTRY).read_bytes(), entry.read_bytes())
        self.assertTrue((target / installer.MARKER).is_file())
        self.assertFalse((self.current / installer.WEB).exists())
        with self.assertRaises(subprocess.CalledProcessError):
            self._python(*args)
        code = (
            "import sys; sys.path.insert(0,sys.argv[1]); "
            "from dcc_assistant_host.bundle import packaged_entry; print(packaged_entry())"
        )
        self.assertEqual(Path(self._python("-c", code, target / "python")), entry)
        self.assertEqual(self._cli("doctor")["current"], self.pin)

    def test_earlier_full_kit_without_launch_protocol_supplies_it_from_checkout(self):
        legacy = self.full / (SDK + "launch_protocol.py")
        legacy.unlink()
        manifest = self.full / installer.MANIFEST
        meta = json.loads(manifest.read_bytes())
        meta["files"].pop(SDK + "launch_protocol.py")
        manifest.write_bytes(json.dumps(meta).encode("utf-8"))
        self.full_pin = digest(manifest.read_bytes())
        self._derive()
        package = installer.Package(self.source, self.pin)
        package.verify()
        expected = (ROOT / "src/dcc_assistant_host/launch_protocol.py").read_bytes()
        self.assertEqual((self.source / (SDK + "launch_protocol.py")).read_bytes(), expected)
        self.assertEqual(self._install()["desktop_ui"], "pending")
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from dcc_assistant_host import desktop_ui, launch_protocol; "
            "print(launch_protocol.launch_url())"
        )
        self.assertEqual(self._python("-c", code, self.current / "python"), "dcc-buddy://launch")

    @unittest.skipUnless(
        os.environ.get("DCC_BUDDY_TEST_FULL_KIT")
        and os.environ.get("DCC_BUDDY_TEST_FULL_MANIFEST"),
        "verified full kit not configured",
    )
    def test_real_maya_kit_keeps_the_production_host_importable(self):
        self.full = Path(os.environ["DCC_BUDDY_TEST_FULL_KIT"])
        self.full_pin = os.environ["DCC_BUDDY_TEST_FULL_MANIFEST"]
        result = self._derive()
        installer.Package(self.source, self.pin).verify()
        self.assertIn("maya", result["hosts"])
        self.assertEqual(self._install()["desktop_ui"], "pending")
        code = (
            "import sys; sys.path.insert(0,sys.argv[1]); from maya_assistant import host; "
            "from dcc_assistant_host.bundle import PIN; print(PIN.sha256)"
        )
        self.assertEqual(self._python("-c", code, self.current / "python"), result["web"]["sha256"])
