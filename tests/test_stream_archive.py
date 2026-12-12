"""Exact 0.1.3 streaming Web release support and its rejection boundaries."""

import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import build_kit  # noqa: E402
import build_workspace  # noqa: E402
import stage_web  # noqa: E402

from dcc_assistant_host import bundle  # noqa: E402
from dcc_assistant_host import motion_archive as motion  # noqa: E402

STREAM_SHA256 = "0be873bd9c1d5becd4339439bac81d52848948811716697ebc82cb3dd665c58f"
STREAM_SIZE = 19_050_347
STREAM_MEMBERS = 110
STREAM_EXPANDED = 20_075_293


def fixture_archive(path, assets):
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as package:
        for name, data in assets.items():
            package.writestr(name, data)
    path.write_bytes(blob.getvalue())
    return hashlib.sha256(path.read_bytes()).hexdigest()


class StreamReleaseTests(unittest.TestCase):
    def test_exact_constants_and_default_pin_are_independent(self):
        self.assertEqual(motion.STREAM.version, "0.1.3")
        self.assertEqual(motion.STREAM.sha256, STREAM_SHA256)
        self.assertEqual(motion.STREAM.filename, "dcc-assistant-web-0.1.3.zip")
        self.assertEqual(motion.STREAM_SIZE, STREAM_SIZE)
        self.assertEqual(motion.STREAM_MEMBERS, STREAM_MEMBERS)
        self.assertEqual(motion.STREAM_EXPANDED, STREAM_EXPANDED)
        self.assertNotEqual(motion.STREAM, motion.MOTION)
        self.assertEqual(bundle.PIN.version, "0.1.0")
        self.assertIsNot(bundle.PIN, motion.STREAM)

    def test_only_the_exact_stream_pin_can_use_the_stream_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / motion.STREAM.filename
            assets = {"index.html": b"entry"}
            digest = fixture_archive(path, assets)
            pin = motion.STREAM._replace(sha256=digest)
            with patch.multiple(
                bundle,
                PIN=pin,
                _ASSETS={n: hashlib.sha256(v).hexdigest() for n, v in assets.items()},
            ), patch.multiple(
                motion,
                STREAM=pin,
                STREAM_SIZE=path.stat().st_size,
                STREAM_MEMBERS=1,
                STREAM_EXPANDED=sum(len(v) for v in assets.values()),
            ):
                self.assertEqual(motion.read_stream(path, bundle.PIN), assets)
            for release in (None, motion.STREAM._replace(), motion.MOTION):
                with self.subTest(release=release), self.assertRaises(ValueError):
                    motion.read_stream(path, release)
            with patch.object(bundle, "PIN", motion.STREAM):
                with self.assertRaisesRegex(ValueError, "limit"):
                    motion.read_stream(path, bundle.Release("0.1.3", "0" * 64))

    def test_inventory_and_member_policy_apply_to_stream(self):
        entry = zipfile.ZipInfo("index.html")
        entry.file_size = motion.STREAM_EXPANDED
        with self.assertRaisesRegex(ValueError, "inventory"):
            motion._manifest([entry], motion.STREAM_MEMBERS, motion.STREAM_EXPANDED)
        with self.assertRaisesRegex(ValueError, "member"):
            members = [zipfile.ZipInfo("index.html"), zipfile.ZipInfo("CON.txt")]
            for item in members:
                item.file_size = 0
            motion._manifest(members, 2, 0)

    def test_stream_stage_requires_exact_archive_and_per_file_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / motion.STREAM.filename
            assets = {
                "index.html": b"entry",
                "host.js": b"module",
                "assets/app.js": b"script",
                "LICENSE": b"license",
                "NOTICE": b"notice",
                "legal/THIRD-PARTY-NOTICES.txt": b"attribution",
            }
            digest = fixture_archive(archive, assets)
            pin = motion.STREAM._replace(sha256=digest)
            pins = {name: hashlib.sha256(data).hexdigest() for name, data in assets.items()}
            with patch.multiple(bundle, PIN=pin, _ASSETS=pins), patch.multiple(
                motion,
                STREAM=pin,
                STREAM_SIZE=archive.stat().st_size,
                STREAM_MEMBERS=len(assets),
                STREAM_EXPANDED=sum(len(v) for v in assets.values()),
            ):
                self.assertEqual(motion.read_stream(archive, bundle.PIN), assets)
                with patch.object(bundle, "_ASSETS", {}):
                    with self.assertRaisesRegex(ValueError, "per-file"):
                        motion.read_stream(archive, bundle.PIN)
            with patch.multiple(bundle, PIN=pin, _ASSETS=pins), patch.multiple(
                motion,
                STREAM=pin,
                STREAM_SIZE=archive.stat().st_size,
                STREAM_MEMBERS=len(assets),
                STREAM_EXPANDED=sum(len(v) for v in assets.values()),
            ):
                destination = root / "web"
                stage_web.stage(archive, destination, bundle.PIN)
                self.assertEqual((destination / ".release-sha256").read_text(), digest + "\n")
                self.assertEqual((destination / "index.html").read_bytes(), b"entry")


class RealStreamFixtureTests(unittest.TestCase):
    """The reviewed 0.1.3 ZIP is read-only; no member code is imported or executed."""

    ARCHIVE = Path(os.environ.get("DCC_BUDDY_TEST_STREAM_ARCHIVE", ""))
    WORKSPACE_ARCHIVE = Path(os.environ.get("DCC_BUDDY_TEST_WORKSPACE_ARCHIVE", ""))

    @unittest.skipUnless(WORKSPACE_ARCHIVE.is_file(), "workspace ZIP is not configured")
    def test_workspace_archive_has_independent_pins_and_only_installed_files_are_readable(self):
        archive = self.WORKSPACE_ARCHIVE
        pin = motion.WORKSPACE
        self.assertIs(build_kit.web_release(archive, pin.sha256), pin)
        with self.assertRaises(ValueError):
            build_kit.web_release(archive, motion.STREAM.sha256)
        with self.assertRaises(ValueError):
            motion.read_pinned(archive, pin)
        files, raw, digests = build_kit._web_payload(archive, pin)
        self.assertEqual(len(raw), motion.WORKSPACE_SIZE)
        self.assertEqual(len(files), motion.WORKSPACE_MEMBERS + 1)
        self.assertEqual(len(digests), motion.WORKSPACE_MEMBERS)
        with patch.multiple(bundle, PIN=pin, _ASSETS=digests):
            self.assertEqual(len(motion.read_pinned(archive, bundle.PIN)), len(digests))
            with patch.object(bundle, "_ASSETS", {}), self.assertRaisesRegex(
                ValueError, "per-file"
            ):
                motion.read_pinned(archive, bundle.PIN)

    @unittest.skipUnless(ARCHIVE.is_file(), "reviewed 0.1.3 ZIP is not present")
    def test_exact_archive_generates_pins_and_verifies_every_asset(self):
        archive = self.ARCHIVE
        self.assertEqual(archive.stat().st_size, motion.STREAM_SIZE)
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), motion.STREAM.sha256)
        with zipfile.ZipFile(str(archive)) as package:
            assets = {
                entry.filename: hashlib.sha256(package.read(entry)).hexdigest()
                for entry in package.infolist()
            }
        self.assertEqual(len(assets), motion.STREAM_MEMBERS)
        # In a normal checkout the SDK still pins the legacy archive. The
        # build must authenticate the input before rewriting any SDK pins.
        self.assertNotEqual(bundle.PIN, motion.STREAM)
        payload, raw, generated = build_kit._web_payload(archive, motion.STREAM)
        self.assertEqual(generated, assets)
        self.assertEqual(len(payload), len(assets) + 1)
        self.assertEqual(len(raw), motion.STREAM_SIZE)
        self.assertNotIn(".release-sha256", assets)
        with patch.object(bundle, "PIN", motion.STREAM), patch.object(bundle, "_ASSETS", assets):
            files = motion.read_stream(archive, bundle.PIN)
            self.assertEqual(
                {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}, assets
            )
            with tempfile.TemporaryDirectory() as tmp:
                staged = Path(tmp) / "web"
                stage_web.stage(archive, staged, bundle.PIN)
                payload, raw, pins = build_kit._web_payload(archive, motion.STREAM)
                self.assertEqual(len(payload), motion.STREAM_MEMBERS + 1)
                self.assertEqual(len(raw), motion.STREAM_SIZE)
                rendered = build_kit._kit_bundle(
                    (ROOT / "src/dcc_assistant_host/bundle.py").read_bytes(), motion.STREAM, pins
                )
                self.assertIn("Release('0.1.3'", rendered.decode("utf-8"))
                module = Path(tmp) / "bundle.py"
                module.write_bytes(rendered)
                spec = importlib.util.spec_from_file_location("real_stream_bundle", module)
                runtime = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(runtime)
                self.assertEqual(runtime.PIN, motion.STREAM)
                web = module.parent / "_web"
                for name, data in payload.items():
                    path = web / name[len("python/dcc_assistant_host/_web/") :]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                self.assertEqual(runtime.packaged_entry(), web / "index.html")


class ExactPinBoundaryTests(unittest.TestCase):
    def test_baseline_web_release_rejects_substituted_or_unpinned_013(self):
        self.assertEqual(build_kit.web_release(Path("dcc-assistant-web-0.1.0.zip")), bundle.PIN)
        for digest in (None, "0" * 64):
            with self.subTest(digest=digest), self.assertRaisesRegex(ValueError, "0.1.3"):
                build_kit.web_release(Path("dcc-assistant-web-0.1.3.zip"), digest)
        with patch.object(build_kit.bundle, "PIN", motion.MOTION):
            with self.assertRaises(ValueError):
                build_kit.web_release(Path("dcc-assistant-web-0.1.3.zip"), "0" * 64)

    def test_released_sources_are_locked_together_with_compatible_unreal(self):
        locks = json.loads(build_workspace.LOCK.read_bytes())
        for expected in (motion.STREAM, motion.WORKSPACE, motion.UNIFIED, motion.LINKED):
            web, release, packages = build_workspace._locked_inputs(
                locks, None, expected.version, None
            )
            self.assertEqual(expected, release)
            self.assertEqual(web["sha256"], expected.sha256)
            self.assertRegex(web["revision"], r"^[a-f0-9]{40}$")
            self.assertNotEqual(packages["unreal-assistant"], locks["packages"]["unreal-assistant"])
            with self.assertRaises(ValueError):
                build_workspace._locked_inputs(locks, None, expected.version, "1" * 64)
        with self.assertRaisesRegex(ValueError, "No locked"):
            build_workspace._locked_inputs(locks, None, "0.1.99", None)

    @unittest.skipUnless(
        Path(os.environ.get("DCC_BUDDY_TEST_UNIFIED_ARCHIVE", "")).is_file(),
        "unified ZIP is not configured",
    )
    def test_unified_release_validates_the_exact_zip_and_installation(self):
        self.assert_pinned_release(
            Path(os.environ["DCC_BUDDY_TEST_UNIFIED_ARCHIVE"]),
            motion.UNIFIED,
            motion.UNIFIED_SIZE,
            motion.UNIFIED_MEMBERS,
            motion.UNIFIED_EXPANDED,
        )

    @unittest.skipUnless(
        Path(os.environ.get("DCC_BUDDY_TEST_LINKED_ARCHIVE", "")).is_file(),
        "linked ZIP is not configured",
    )
    def test_linked_release_validates_the_exact_zip_and_installation(self):
        self.assert_pinned_release(
            Path(os.environ["DCC_BUDDY_TEST_LINKED_ARCHIVE"]),
            motion.LINKED,
            motion.LINKED_SIZE,
            motion.LINKED_MEMBERS,
            motion.LINKED_EXPANDED,
        )

    def assert_pinned_release(self, archive, expected, size, members, expanded):
        release = build_kit.web_release(archive, expected.sha256)
        self.assertIs(release, expected)
        with self.assertRaises(ValueError):
            build_kit.web_release(archive, motion.WORKSPACE.sha256)
        files, raw, digests = build_kit._web_payload(archive, release)
        self.assertEqual(len(raw), size)
        self.assertEqual(len(files), members + 1)
        self.assertEqual(len(digests), members)
        with patch.multiple(bundle, PIN=release, _ASSETS=digests):
            checked = motion.read_pinned(archive, bundle.PIN)
            self.assertEqual(sum(map(len, checked.values())), expanded)
            with patch.object(bundle, "_ASSETS", {}), self.assertRaisesRegex(
                ValueError, "per-file"
            ):
                motion.read_pinned(archive, bundle.PIN)
