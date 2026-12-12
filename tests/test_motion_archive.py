"""Offline rejection boundaries. No real motion payload is stored in the repository."""

import hashlib
import io
import json
import stat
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
import build_motion_candidate  # noqa: E402
import build_workspace  # noqa: E402
import stage_web  # noqa: E402

from dcc_assistant_host import bundle  # noqa: E402
from dcc_assistant_host import motion_archive as motion  # noqa: E402


class SourcePinTests(unittest.TestCase):
    def test_private_sdk_replaces_only_reviewed_declarations(self):
        source = "PIN: Optional[Release] = None\n\nunchanged = 123\n_ASSETS = {}\n"
        changed = build_motion_candidate._pin_candidate(source, {"index.html": "a" * 64})
        self.assertIn(motion.MOTION.sha256, changed)
        self.assertIn("unchanged = 123", changed)
        self.assertIn("a" * 64, changed)
        with self.assertRaises(ValueError):
            build_motion_candidate._pin_candidate("PIN = None", {})

    def test_merged_web_pin_is_separate_from_the_legacy_default(self):
        pin = build_kit.candidate_lock()
        web = pin["web"]
        self.assertEqual(web["repo"], "dcc-mcp/dcc-assistant")
        self.assertEqual(web["revision"], "6cda65821e51718340f15c61282113864c4d2141")
        self.assertEqual(web["tree"], "abdaa74b78c1c473e5a89d559a5b8ff996c83753")
        self.assertEqual(web["filename"], motion.MOTION.filename)
        self.assertEqual(web["version"], motion.MOTION.version)
        self.assertEqual(web["sha256"], motion.MOTION.sha256)
        self.assertEqual(web["size"], motion.SIZE)
        self.assertEqual(web["expanded"], motion.EXPANDED)
        self.assertEqual(web["members"], len(pin["assets"]))
        self.assertEqual(len(pin["assets"]), motion.MEMBERS)
        self.assertEqual(pin["artwork"]["revision"], "93d5f7b55ddb6877c1e3857d3e64252e6b17d667")
        legacy = json.loads(build_workspace.LOCK.read_bytes())
        self.assertEqual(bundle.PIN.sha256, legacy["web"]["sha256"])
        self.assertNotEqual(legacy["web"]["sha256"], web["sha256"])
        self.assertEqual(build_kit._channel(legacy), "integration-preview")
        with patch.object(build_workspace, "LOCK", ROOT / "motion-candidate.lock.json"):
            with self.assertRaisesRegex(ValueError, "Inconsistent"):
                build_workspace.assemble(ROOT / "never.zip")

    def test_motion_builder_rejects_handoff_override(self):
        archive = Path("dcc-assistant-web-0.1.1.zip")
        with patch.object(bundle, "PIN", motion.MOTION):
            with self.assertRaisesRegex(ValueError, "Motion preview"):
                build_kit.web_release(archive, "a" * 64)

    def test_candidate_cannot_inherit_or_forge_a_source_revision(self):
        pin = build_kit.candidate_lock()
        lock = dict(pin, candidate_lock_sha256=build_kit.CANDIDATE_LOCK_SHA256)
        with self.assertRaises(ValueError):
            build_kit._channel(lock)
        with patch.multiple(bundle, PIN=motion.MOTION, _ASSETS=pin["assets"]):
            self.assertEqual(build_kit._channel(lock), "local-motion-candidate")
            for field in ("revision", "tree", "sha256", "size", "package_lock_sha256"):
                changed = dict(lock, web={**pin["web"], field: None})
                with self.subTest(field=field), self.assertRaises(ValueError):
                    build_kit._channel(changed)
            for field in ("schema", "candidate_lock_sha256", "artwork"):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    build_kit._channel({**lock, field: None})
            with patch.object(bundle, "_ASSETS", {}), self.assertRaises(ValueError):
                build_kit._channel(lock)
        with patch.object(build_kit, "read", return_value=b"{}"), self.assertRaises(ValueError):
            build_kit.candidate_lock()


class MotionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / motion.MOTION.filename

    def test_no_unreviewed_size_exception_even_for_an_equal_release_object(self):
        with self.path.open("wb") as out:
            out.truncate(motion.SIZE)
        with patch.object(bundle, "PIN", motion.MOTION):
            for release in (None, motion.MOTION._replace()):
                with self.subTest(release=release), self.assertRaises(ValueError):
                    motion.read_pinned(self.path, release)
            with self.assertRaisesRegex(ValueError, "limit"):
                motion.read_pinned(self.path, bundle.Release("0.1.0", "0" * 64))
            with self.assertRaisesRegex(ValueError, "SHA-256"), patch.object(zipfile, "ZipFile"):
                motion.read_pinned(self.path, bundle.PIN)

    def test_installed_stream_release_rejects_a_motion_archive(self):
        with patch.object(bundle, "PIN", motion.STREAM):
            with self.assertRaisesRegex(ValueError, "filename"):
                motion.read_pinned(self.path, bundle.PIN)
            with self.assertRaisesRegex(ValueError, "limit"):
                motion.read_stream(self.path, motion.MOTION)

    def test_size_and_name_before_zip_open_or_staging(self):
        with self.path.open("wb") as out:
            out.truncate(motion.SIZE + 1)
        dest = self.path.parent / "web"
        with patch.object(bundle, "PIN", motion.MOTION):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                stage_web.stage(self.path, dest, bundle.PIN)
            self.assertFalse(dest.exists())
            self.path.write_bytes(b"short")
            with self.assertRaises(ValueError):
                motion.read_pinned(self.path, bundle.PIN)

    def test_legacy_and_self_computed_pins_cannot_raise_budget(self):
        with self.path.open("wb") as out:
            out.truncate(8 * 1024 * 1024 + 1)
        arbitrary = bundle.Release("0.1.0", hashlib.sha256(self.path.read_bytes()).hexdigest())
        with patch.object(bundle, "PIN", arbitrary), self.assertRaises(ValueError):
            stage_web.stage(self.path, self.path.parent / "web", arbitrary)

    def test_exact_archive_and_all_extracted_hashes_must_match(self):
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as z:
            z.writestr("host.js", b"ok")
        data = blob.getvalue()
        self.path.write_bytes(data)
        review = bundle.Release("0.1.0", hashlib.sha256(data).hexdigest())
        pins = {"host.js": hashlib.sha256(b"ok").hexdigest()}
        with patch.multiple(motion, MOTION=review, MEMBERS=1, SIZE=len(data), EXPANDED=2):
            with patch.multiple(bundle, PIN=review, _ASSETS=pins):
                self.assertEqual(motion.read_pinned(self.path, review), {"host.js": b"ok"})
                for changed in ({}, {"host.js": "0" * 64}, {**pins, "extra": "0" * 64}):
                    with patch.object(bundle, "_ASSETS", changed), self.assertRaisesRegex(
                        ValueError, "per-file"
                    ):
                        motion.read_pinned(self.path, review)

    def test_member_count_expansion_and_windows_names_are_independent_checks(self):
        entry = zipfile.ZipInfo("host.js")
        entry.file_size = 1
        with self.assertRaisesRegex(ValueError, "inventory"):
            motion._manifest([entry], motion.MEMBERS, motion.EXPANDED)
        with patch.object(motion, "MEMBERS", 2):
            for path in ["HOST.JS", "CON.txt", "x:stream", "../x", "a//x", "x.", "x\0.txt"]:
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "member"):
                    invalid = zipfile.ZipInfo(path)
                    invalid.file_size = 0
                    motion._manifest([entry, invalid], 2, 1)
            link = zipfile.ZipInfo("assets/link")
            link.file_size = 0
            link.external_attr = stat.S_IFLNK << 16
            with self.assertRaisesRegex(ValueError, "member"):
                motion._manifest([entry, link], 2, 1)
            link.file_size = 1
            with self.assertRaisesRegex(ValueError, "expanded"):
                motion._manifest([entry, link], 2, motion.EXPANDED)
