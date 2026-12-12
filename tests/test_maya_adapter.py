"""Offline Maya module staging with synthetic Core bytes and a local Git object database."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import stage_maya_adapter as adapter  # noqa: E402
from test_core_runtime import digest, fixture_files, fixture_record, git_fixture  # noqa: E402

core = adapter.core
INERT = b"raise AssertionError('staging executed a supplied file')\n"
SOURCES = {
    "LICENSE": b"Maya license\n",
    # The standard entry point is larger than the Core reader's 64 KiB maximum.
    adapter.PLUGIN_SOURCE: INERT + b"#" * 70000,
    adapter.PACKAGE + "__init__.py": INERT,
    adapter.PACKAGE + "sidecar/_supervisor.py": INERT,
    adapter.PACKAGE + "skills/maya-scene/SKILL.md": b"# Test\n",
    adapter.PACKAGE + "skills/maya-scene/groups.yaml": b"test: []\n",
    adapter.PACKAGE + "schemas/test.json": b"{}\n",
}


class MayaAdapterTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / "maya source"
        self.source = self.root / "private core"
        self.dest = self.root / "Maya \u6a21\u5757"
        commit, commit_sha = git_fixture(
            self.repo, {**SOURCES, "maya/userSetup.py": INERT, "setup.py": INERT}
        )
        dirty = self.repo / adapter.PLUGIN_SOURCE
        dirty.parent.mkdir(parents=True)
        dirty.write_bytes(b"uncommitted")
        patches = patch.multiple(
            adapter,
            COMMIT=commit,
            COMMIT_SHA256=commit_sha,
            PLUGIN_SHA256=digest(SOURCES[adapter.PLUGIN_SOURCE]),
            SOURCES_SHA256=digest(core._json(core._inventory(SOURCES))),
        )
        patches.start()
        self.addCleanup(patches.stop)
        self.overlay = {core.PACKAGE + name: INERT for name in core.SOURCES}
        core_pins = patch.multiple(
            core,
            SOURCES={name: digest(INERT) for name in core.SOURCES},
            WHEELS=core.WHEELS.copy(),
        )
        core_pins.start()
        self.addCleanup(core_pins.stop)
        self.pin = self.make_core(self.source, "3.7")

    def make_core(self, root, target):
        tag = core.TARGETS[target]
        wheel = self.root / f"dcc_mcp_core-{core.VERSION}-{tag}.whl"
        files = fixture_files(tag)
        files[core.NATIVE] += tag.encode()
        files[core.DIST + "RECORD"] = fixture_record(files, core.DIST + "RECORD")
        core.WHEELS[tag] = core.WheelPin(1, digest(tag.encode()), digest(files[core.NATIVE]))
        # Reuse the real private manifest, RECORD, publication and verification code.
        with patch.object(core, "_read_wheel", return_value=files), patch.object(
            core, "_read_sources", return_value=self.overlay
        ):
            return core.stage(wheel, self.repo, target, root)["manifest_sha256"]

    def stage(self, output=None):
        return adapter.stage(self.source, self.pin, self.repo, "3.7", output or self.dest)

    def test_python37_layout_is_exclusive_and_source_checkout_is_ignored(self):
        with patch.dict(os.environ, GIT_DIR=str(self.root), GIT_CONFIG_COUNT="3000"):
            result = self.stage()
        pin = result["manifest_sha256"]
        manifest = adapter.verify(self.dest, pin, "3.7", self.pin)
        self.assertEqual(manifest["adapter"]["commit"], adapter.COMMIT)
        self.assertEqual(result["tag"], core.CP37)
        self.assertEqual(result["core_manifest_sha256"], self.pin)
        self.assertEqual(Path(result["plugin"]), self.dest / "plug-ins/dcc_mcp_maya_plugin.py")
        self.assertEqual(Path(result["python_root"]), self.dest / "python37")
        self.assertFalse((self.dest / "python").exists())
        self.assertEqual((self.dest / adapter.LICENSE).read_bytes(), SOURCES["LICENSE"])
        self.assertEqual((self.dest / adapter.PLUGIN).read_bytes(), SOURCES[adapter.PLUGIN_SOURCE])
        self.assertEqual((self.repo / adapter.PLUGIN_SOURCE).read_bytes(), b"uncommitted")
        self.assertEqual(
            (self.dest / adapter.CORE_MANIFEST).read_bytes(),
            (self.source / core.MANIFEST).read_bytes(),
        )
        for name, data in SOURCES.items():
            if name.startswith(adapter.PACKAGE):
                self.assertEqual((self.dest / "python37" / name[4:]).read_bytes(), data)
        original = core.verify(self.source, self.pin)
        for name in original["files"]:
            mapped = "python37/" + name[7:] if name.startswith("python/") else name
            path = self.dest / mapped
            self.assertEqual(path.read_bytes(), (self.source / name).read_bytes())
            self.assertFalse(path.samefile(self.source / name))
        self.assertNotIn(str(self.root), json.dumps(manifest))
        self.assertEqual(result["files"], len(original["files"]) + len(SOURCES) + 1)
        self.assertEqual(list(self.dest.rglob("*.pyd")), [self.dest / "python37" / core.NATIVE])
        for pattern in ("*.exe", "*.dll", "*.whl", "userSetup.py", "*.pyc", "*.mod"):
            self.assertFalse(list(self.dest.rglob(pattern)))

    def test_abi3_reproducible_and_verifiable_without_git_or_original_core(self):
        source = self.root / "other core"
        digest_b = self.make_core(source, "3.10")
        first = adapter.stage(source, digest_b, self.repo, "3.10", self.dest)
        second = adapter.stage(source, digest_b, self.repo, "3.10", self.root / "another")
        self.assertEqual(first["manifest_sha256"], second["manifest_sha256"])
        self.assertEqual(first["tag"], core.ABI3)
        self.assertEqual(Path(first["python_root"]), self.dest / "python")
        self.assertFalse((self.dest / "python37").exists())
        self.assertTrue((self.dest / "python/dcc_mcp_maya/__init__.py").is_file())
        self.assertTrue(
            (self.dest / "python/dcc_mcp_core/deployment/sidecar_registration.py").is_file()
        )
        source.rename(self.root / "offline core")
        self.repo.rename(self.root / "offline repo")
        with patch.object(adapter.subprocess, "run", side_effect=AssertionError("Git ran")):
            adapter.verify(self.dest, first["manifest_sha256"], "3.10", digest_b)
        for target in ("3.7", "3.11"):
            with self.assertRaisesRegex(ValueError, "ABI"):
                adapter.verify(self.dest, first["manifest_sha256"], target)
        with self.assertRaisesRegex(ValueError, "Core manifest"):
            adapter.verify(self.dest, first["manifest_sha256"], "3.10", self.pin)

    def test_wrong_target_bad_pin_and_mutated_core_fail_before_git(self):
        other = self.root / "other"
        other_pin = self.make_core(other, "3.10")
        with patch.object(adapter, "_git_sources", side_effect=AssertionError("read Git")):
            for source, pin, target in (
                (self.source, self.pin, "3.10"),
                (other, other_pin, "3.11"),
                (self.source, self.pin, "3.7t"),
                (other, self.pin, "3.10"),
                (self.source, "0" * 64, "3.7"),
                (self.source, "", "3.7"),
            ):
                with self.subTest(target=target, pin=pin), self.assertRaises(ValueError):
                    adapter.stage(source, pin, self.repo, target, self.dest)
            (self.source / "python" / core.NATIVE).write_bytes(b"wrong binary")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                self.stage()
        self.assertFalse(self.dest.exists())

    def test_self_consistent_wrong_abi_or_missing_overlay_cannot_enter_the_module(self):
        path = self.source / core.MANIFEST
        original = path.read_bytes()
        for field in ("native", "api", "name", "tag", "source", "extra"):
            data = json.loads(original)
            if field == "native":
                data["files"]["python/" + core.NATIVE]["sha256"] = "0" * 64
            elif field == "api":
                data["files"]["python/dcc_mcp_core/deployment/sidecar_registration.py"][
                    "sha256"
                ] = "0" * 64
            elif field == "name":
                data["wheel"]["name"] = "other.whl"
            elif field == "tag":
                data["target"]["tag"] = core.ABI3
            elif field == "source":
                data["source"]["commit"] = "c" * 40
            else:
                data["files"]["python/dcc_mcp_core/extra.pyd"] = {"size": 1, "sha256": "0" * 64}
            raw = core._json(data)
            path.write_bytes(raw)
            with self.subTest(field=field), self.assertRaises(ValueError):
                adapter.stage(self.source, digest(raw), self.repo, "3.7", self.dest)
            self.assertFalse(self.dest.exists())

    def test_modified_commit_source_or_plugin_pin_never_creates_output(self):
        for name, value in (
            ("COMMIT", "0" * 40),
            ("COMMIT_SHA256", "bad"),
            ("SOURCES_SHA256", "bad"),
            ("PLUGIN_SHA256", "bad"),
        ):
            with self.subTest(name=name), patch.object(adapter, name, value), self.assertRaises(
                ValueError
            ):
                self.stage()
            self.assertFalse(self.dest.exists())
            self.assertFalse(list(self.root.glob(".maya-objects-*")))

    def test_private_core_record_must_also_match_after_relocation(self):
        manifest = self.source / core.MANIFEST
        info = json.loads(manifest.read_bytes())
        name = "python/dcc_mcp_core/__init__.py"
        data = b"changed without updating Core RECORD"
        (self.source / name).write_bytes(data)
        info["files"].update(core._inventory({name: data}))
        manifest.write_bytes(core._json(info))
        with self.assertRaisesRegex(ValueError, "RECORD"):
            adapter.stage(self.source, digest(manifest.read_bytes()), self.repo, "3.7", self.dest)
        self.assertFalse(self.dest.exists())

    @unittest.skipUnless(os.name == "nt", "Windows protected roots and NTFS reparse points")
    def test_windows_shared_parent_and_junction_are_refused(self):
        import _winapi

        protected = self.root / "shared"
        protected.mkdir()
        with patch.dict(os.environ, PUBLIC=str(protected)), self.assertRaisesRegex(
            ValueError, "system"
        ):
            self.stage(protected / "module")
        junction = self.root / "junction"
        _winapi.CreateJunction(str(protected), str(junction))
        try:
            with self.assertRaisesRegex(ValueError, "Reparse"):
                self.stage(junction / "module")
        finally:
            junction.rmdir()
        self.assertFalse(list(protected.iterdir()))

    def test_verify_rejects_relabelled_target_or_swapped_binary_with_new_module_pin(self):
        self.stage()
        path = self.dest / core.MANIFEST
        original = path.read_bytes()
        for mode in ("abi", "binary", "plugin", "unknown"):
            manifest = json.loads(original)
            if mode == "abi":
                manifest["target"]["cpython"] = "3.10"
            else:
                name = {
                    "binary": "python37/" + core.NATIVE,
                    "plugin": adapter.PLUGIN,
                    "unknown": "python37/extra.dll",
                }[mode]
                manifest["files"].update(core._inventory({name: b"other"}))
            raw = core._json(manifest)
            path.write_bytes(raw)
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                adapter.verify(self.dest, digest(raw))

    def test_no_existing_destination_or_writes_inside_inputs(self):
        self.dest.mkdir()
        marker = self.dest / "keep"
        for occupied in (False, True):
            if occupied:
                marker.write_bytes(b"mine")
            with self.assertRaisesRegex(ValueError, "new private"):
                self.stage()
        self.assertEqual(marker.read_bytes(), b"mine")
        for output in (self.source / "new", self.repo / "new", self.dest / ".." / "new"):
            with self.subTest(output=output), self.assertRaises(ValueError):
                self.stage(output)
            self.assertFalse(output.exists())
        core.verify(self.source, self.pin)

    def test_rejects_unsafe_git_paths_and_non_source_files(self):
        for path in (
            "../evil.py",
            "/root.py",
            "d\\e.py",
            "a//b.py",
            "bad:stream.py",
            "con.py",
            "x.py/../evil.py",
            "__pycache__/x.py",
            "code.pyc",
            "file.pyd",
            "app.exe",
            "link.dll",
            "setup.pth",
            "folder./test.py",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                adapter._adapter_path(adapter.PACKAGE + path, "python37")
        (self.repo / ".git/objects/info").mkdir()
        (self.repo / ".git/objects/info/alternates").write_text("external")
        with self.assertRaisesRegex(ValueError, "self-contained"):
            self.stage()
        self.assertFalse(self.dest.exists())

    def test_manifest_payload_extra_entry_and_hardlink_changes_fail_verification(self):
        pin = self.stage()["manifest_sha256"]
        with self.assertRaisesRegex(ValueError, "Manifest"):
            adapter.verify(self.dest, "0" * 64)
        for name in (
            core.MANIFEST,
            adapter.CORE_MANIFEST,
            adapter.PLUGIN,
            adapter.LICENSE,
            "python37/dcc_mcp_maya/__init__.py",
            "python37/" + core.NATIVE,
        ):
            path = self.dest / name
            raw = path.read_bytes()
            path.write_bytes(b"!" + raw[1:])
            with self.subTest(name=name), self.assertRaises(ValueError):
                adapter.verify(self.dest, pin)
            path.write_bytes(raw)
        for extra in (self.dest / "python", self.dest / "python37/__pycache__"):
            extra.mkdir()
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                adapter.verify(self.dest, pin)
            extra.rmdir()
        extra = self.dest / "plug-ins/other.py"
        extra.write_bytes(INERT)
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            adapter.verify(self.dest, pin)
        extra.unlink()
        plugin = self.dest / adapter.PLUGIN
        os.link(plugin, self.root / "alias.py")
        with self.assertRaisesRegex(ValueError, "plain path"):
            adapter.verify(self.dest, pin)
        plugin.unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            adapter.verify(self.dest, pin)
        core.verify(self.source, self.pin)

    def test_does_not_follow_symlink_ancestors_or_input_aliases(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(self.source, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        with self.assertRaises(ValueError):
            self.stage(alias / "bad")
        with self.assertRaises(ValueError):
            adapter.stage(alias, self.pin, self.repo, "3.7", self.dest)
        self.assertFalse((self.source / "bad").exists())
        self.assertFalse(self.dest.exists())

    def test_changed_core_during_copy_and_readback_failure_leave_no_module(self):
        original = adapter._git_sources
        path = self.source / "python/dcc_mcp_core/__init__.py"
        initial = path.read_bytes()

        def replace_after_verification(*args):
            path.write_bytes(b"!" + initial[1:])
            return original(*args)

        with patch.object(adapter, "_git_sources", replace_after_verification):
            with self.assertRaisesRegex(ValueError, "inventory mismatch"):
                self.stage()
        self.assertFalse(self.dest.exists())
        path.write_bytes(initial)
        with patch.object(adapter, "verify", side_effect=OSError("failed readback")):
            with self.assertRaisesRegex(OSError, "failed readback"):
                self.stage()
        self.assertFalse(self.dest.exists())
        core.verify(self.source, self.pin)

    def test_cli_reports_pins_and_does_not_reuse_existing_output(self):
        args = [
            "stage",
            "--core-root",
            str(self.source),
            "--core-manifest-sha256",
            self.pin,
            "--target-python",
            "3.7",
            "--maya-repo",
            str(self.repo),
            "--output",
            str(self.dest),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(adapter.main(args), 0)
        receipt = json.loads(out.getvalue())
        self.assertEqual(receipt["core_manifest_sha256"], self.pin)
        check = [
            "verify",
            "--root",
            str(self.dest),
            "--manifest-sha256",
            receipt["manifest_sha256"],
            "--target-python",
            "3.7",
            "--core-manifest-sha256",
            self.pin,
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(adapter.main(check), 0)
        self.assertEqual(json.loads(out.getvalue()), dict(receipt, verified=True))
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(adapter.main(args), 1)
            self.assertEqual(adapter.main(check[:-1] + ["wrong"]), 1)
        self.assertNotIn("Traceback", errors.getvalue())
        self.assertIn("new private", errors.getvalue())
        self.assertIn("SHA-256", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
