"""Offline, inert files only. Loading an installed module would fail the tests."""

import hashlib
import importlib.util
import io
import json
import os
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "tools/check_environment.py"
SPEC = importlib.util.spec_from_file_location("buddy_check", str(SCRIPT))
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)
installer = check.installer


def digest(data):
    return hashlib.sha256(data).hexdigest()


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.kit = self.folder / "私人 工作区" / "current"
        self.kit.mkdir(parents=True)
        self.native = self.folder / "extra"
        self.home = self.folder / "isolated"
        self.descriptor = self.home / "run" / "assistant-v1.json"
        self.descriptor.parent.mkdir(parents=True)
        env = patch.dict(os.environ, CUEMESH_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)

    def install(self, standalone=False):
        web = digest(b"reviewed")
        data = {
            installer.ENTRY: b"<html/>",
            installer.MARKER: (web + "\n").encode(),
            "python/maya_assistant/__init__.py": b"raise RuntimeError('never import me')",
            "python/maya_assistant/plug_ins/maya_ai_assistant_plugin.py": b"plugin",
            "python/auroraview_maya/__init__.py": b"raise RuntimeError('never import me')",
            "launch/open_maya.py": b"raise RuntimeError('never launch me')",
        }
        service = None
        if standalone:
            binary = b"not executable"
            service = {"name": "dcc-buddy-service.exe", "sha256": digest(binary)}
            data[installer.SERVICE] = binary
            data[installer.SERVICE_MARKER] = (digest(binary) + "\n").encode()
        for name, content in data.items():
            dest = self.kit / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        manifest = json.dumps(
            {
                "web": {"version": "0.1.6", "sha256": web},
                "service": service,
                "files": {k: digest(v) for k, v in data.items()},
            }
        ).encode()
        (self.kit / "manifest.json").write_bytes(manifest)
        self.pin = digest(manifest)
        receipt = installer._receipt(self.kit.parent, {"current": self.pin})
        (self.kit.parent / installer.RECEIPT).write_bytes(receipt)

    def test_linked_kit_has_no_missing_service_and_checks_exact_host(self):
        self.install()
        result = check.diagnose(self.kit, "maya", "desktop", manifest_sha256=self.pin)
        self.assertNotIn("service", result["checks"])
        self.assertEqual(result["checks"]["entrypoints"], "available")
        self.assertEqual(result["checks"]["auroraViewExtension"], "missing")
        self.assertFalse(result["runtimeVerified"])
        self.assertEqual(result["integrity"], "release")
        other = check.diagnose(self.kit, "blender", "standalone")
        self.assertEqual(other["checks"]["entrypoints"], "missing")
        self.assertEqual(other["checks"]["service"], "missing")
        self.assertEqual(other["integrity"], "local_receipt")

    def test_standalone_idle_and_changed_binary(self):
        self.install(standalone=True)
        result = check.diagnose(self.kit, "maya", "standalone")
        self.assertEqual(result["checks"]["service"], "available")
        self.assertEqual(result["checks"]["brokerDescriptor"], "on_demand")
        (self.kit / installer.SERVICE).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            check.diagnose(self.kit, "maya", "standalone")

    def test_untrusted_kit_or_changed_files_fail_closed_without_disclosing_paths(self):
        self.install()
        with self.assertRaises(ValueError):
            check.diagnose(self.kit, "maya", "desktop", manifest_sha256="a" * 64)
        (self.kit / installer.ENTRY).write_text("changed")
        output = io.StringIO()
        with redirect_stdout(output):
            code = check.main(["--kit", str(self.kit), "--host", "maya"])
        self.assertEqual(code, 1)
        self.assertNotIn(str(self.folder), output.getvalue())
        self.assertEqual(list(json.loads(output.getvalue())), ["error"])

    def test_exact_descriptor_shape_without_network_or_url_disclosure(self):
        self.install()
        url = "http://127.0.0.1:1234/assistant/v1"
        for version, endpoint, expected in [
            (1, url, "available"),
            (True, url, "invalid"),
            (1, url + "?grant=private", "invalid"),
            (1, url.replace("1234", "70000"), "invalid"),
            (1, url.replace("127.0.0.1", "localhost"), "invalid"),
        ]:
            with self.subTest(endpoint=endpoint):
                self.descriptor.write_text(json.dumps({"version": version, "endpoint": endpoint}))
                report = check.diagnose(self.kit, "maya", "desktop")
                self.assertEqual(report["checks"]["brokerDescriptor"], expected)
                self.assertNotIn("127.0.0.1", json.dumps(report))
                self.assertNotIn("private", json.dumps(report))
        self.descriptor.write_bytes(b" " * 4097)
        self.assertEqual(check._desktop_descriptor(), "invalid")

    def test_native_check_distinguishes_adapter_extension_architecture_and_loader(self):
        self.install()
        for name in ("dcc_mcp_maya", "auroraview", "dcc_mcp_core"):
            folder = self.native / name
            folder.mkdir(parents=True)
            (folder / "__init__.py").write_text("raise RuntimeError('unexpected import')")
        (self.native / "auroraview/_core.pyd").write_bytes(
            b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0\x64\x86"
        )
        (self.native / "dcc_mcp_core/_core.pyd").write_bytes(b"MZ")
        result = check.diagnose(self.kit, "maya", "desktop", [self.native])
        self.assertEqual(result["checks"]["dccAdapter"], "available")
        self.assertEqual(result["checks"]["auroraViewExtension"], "win_amd64")
        self.assertEqual(result["checks"]["coreExtension"], "invalid")
        self.assertFalse(result["runtimeVerified"])

    def test_legacy_adapter_is_diagnosed_separately_from_qt_and_shadows_later_roots(self):
        self.install()
        old = self.folder / "first"
        later = self.folder / "later"
        for root in (old, later):
            adapter = root / "auroraview/adapter"
            adapter.mkdir(parents=True)
            (adapter.parent / "__init__.py").write_text("raise RuntimeError('must not import')")
            (adapter / "__init__.py").write_text(
                "from .packages import register_host_package\nfrom .hosts import QtHostAdapterMixin"
            )
        (old / "auroraview/adapter/__init__.py").write_text(
            "# register_host_package\n__all__ = ['QtHostAdapterMixin']\n"
        )
        for name in ("qtpy", "PySide2"):
            (old / name).mkdir()
            (old / name / "__init__.py").write_text("raise RuntimeError('unexpected Qt import')")
        output = io.StringIO()
        with redirect_stdout(output):
            status = check.main(
                [
                    "--kit",
                    str(self.kit),
                    "--host",
                    "maya",
                    "--manifest-sha256",
                    self.pin,
                    "--module-root",
                    str(old),
                    "--module-root",
                    str(later),
                    "--target-python",
                    "3.7",
                    "--require-auroraview",
                    "0.5.24",
                ]
            )
        self.assertEqual(status, 1)
        report = json.loads(output.getvalue())
        self.assertFalse(report["runtimeVerified"])
        values = report["checks"]
        self.assertEqual(values["qtpy"], "available")
        self.assertEqual(values["pysideBindings"], ["PySide2"])
        self.assertEqual(values["auroraViewCompatibility"], "missing_adapter_apis")
        self.assertEqual(
            values["auroraViewMissingApis"], ["QtHostAdapterMixin", "register_host_package"]
        )
        self.assertNotIn(str(self.folder), output.getvalue())
        self.assertEqual(
            check._auroraview([later, old], "maya", "3.7")["auroraViewCompatibility"],
            "unverified_release",
        )

    def test_official_abi_check_needs_an_explicit_target(self):
        folder = self.native / "auroraview/adapter"
        folder.mkdir(parents=True)
        (folder.parent / "__init__.py").write_text("raise RuntimeError('no imports')")
        (folder / "__init__.py").write_text(
            "from .packages import register_host_package\nfrom .hosts import QtHostAdapterMixin"
        )
        for tag, target, expected in (
            (check.av.CP37, "3.7", "compatible"),
            (check.av.CP37, "3.8", "wrong_abi"),
            (check.av.ABI3, "3.7", "wrong_abi"),
            (check.av.ABI3, "3.11", "compatible"),
            (check.av.ABI3, None, "target_required"),
        ):
            with self.subTest(tag=tag, target=target), patch.object(
                check.av, "installed_tag", return_value=tag
            ):
                result = check._auroraview([self.native], "houdini", target)
                self.assertEqual(result["auroraViewCompatibility"], expected)

    def test_untrusted_record_is_rejected_before_following_any_paths(self):
        def read(name, limit):
            self.assertEqual(name, check.av.RECORD)
            return b"../../private,sha256=untrusted,1\n"

        with self.assertRaisesRegex(ValueError, "RECORD"):
            check.av.installed_tag(read)

    def test_earlier_module_file_shadows_later_package_without_importing(self):
        self.install()
        shadow = self.folder / "shadow"
        shadow.mkdir()
        (shadow / "auroraview.py").write_text("raise RuntimeError('must not import')")
        later = self.folder / "later"
        adapter = later / "auroraview/adapter"
        adapter.mkdir(parents=True)
        (adapter.parent / "__init__.py").write_text("raise RuntimeError('must not import')")
        (adapter / "__init__.py").write_text(
            "from .packages import register_host_package\nfrom .hosts import QtHostAdapterMixin"
        )
        with patch.object(check.av, "installed_tag", return_value=check.av.ABI3):
            output = io.StringIO()
            with redirect_stdout(output):
                status = check.main(
                    [
                        "--kit",
                        str(self.kit),
                        "--host",
                        "maya",
                        "--manifest-sha256",
                        self.pin,
                        "--module-root",
                        str(shadow),
                        "--module-root",
                        str(later),
                        "--target-python",
                        "3.11",
                        "--require-auroraview",
                        "0.5.24",
                    ]
                )
        self.assertEqual(status, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report["checks"]["auroraViewCompatibility"], "shadowed")
        self.assertEqual(report["checks"]["auroraViewExtension"], "missing")
