"""Offline AuroraView tests using synthetic Git blobs and inert, unsigned wheel bytes."""

import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import stage_auroraview_runtime as av  # noqa: E402
from test_core_runtime import digest, fixture_record, git_fixture  # noqa: E402

LICENSE = b"Test license\r\n"
NATIVE = b"MZ" + bytes(58) + b"@\0\0\0PE\0\0\x64\x86" + bytes(18) + b"\x0b\x02"
METADATA = b"Name: auroraview\nVersion: 0.5.17\nRequires-Dist: example\n\nDescription\n"


def revision(repo, sources):
    files = {"python/" + path: raw for path, raw in sources.items()}
    files["LICENSE"] = LICENSE.replace(b"\r\n", b"\n")
    return git_fixture(repo, files)


class AuroraViewRuntimeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / "local clone"
        self.dest = self.root / "private runtime"
        self.before = {name: b"raise AssertionError('wheel executed')\n" for name in av.PATCH}
        self.after = {name: f"raise AssertionError('{name}')\n".encode() for name in av.PATCH}
        release, release_sha = revision(self.repo, self.before)
        pr_repo = self.root / "feature"
        commit, commit_sha = revision(pr_repo, self.after)
        for obj in (pr_repo / ".git/objects").glob("*/*"):
            target = self.repo / obj.relative_to(pr_repo)
            target.parent.mkdir(exist_ok=True)
            if not target.exists():
                target.write_bytes(obj.read_bytes())
        dirty = self.repo / "python/auroraview/adapter/__init__.py"
        dirty.parent.mkdir(parents=True)
        dirty.write_bytes(b"dirty checkout")
        self.files = {
            **self.before,
            av.NATIVE: NATIVE,
            "auroraview/__init__.py": b"raise AssertionError('never import me')\n",
            av.DIST + "licenses/LICENSE": LICENSE,
            av.DIST + "METADATA": METADATA,
            av.DIST + "WHEEL": b"Root-Is-Purelib: false\nTag: " + av.shared.CP37.encode() + b"\n",
        }
        names = sorted([*self.files, av.DIST + "RECORD"])
        pins = patch.multiple(
            av,
            RELEASE=release,
            RELEASE_SHA=release_sha,
            PR=commit,
            PR_SHA=commit_sha,
            PATCH={k: digest(v) for k, v in self.after.items()},
            WHEELS={},
            LAYOUT=digest(b"\0".join(n.encode() for n in names)),
        )
        pins.start()
        self.addCleanup(pins.stop)
        self.wheel = self.pack()

    def pack(self, tag=av.shared.CP37, *, broken_record=False, link=False):
        path = self.root / f"auroraview-0.5.17-{tag}.whl"
        files = dict(self.files)
        record = av.DIST + "RECORD"
        files[record] = fixture_record(files, record)
        if broken_record:
            files[av.NATIVE] += b"!"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in files.items():
                member = zipfile.ZipInfo(name)
                if link and name == av.NATIVE:
                    member.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(member, data)
        raw = path.read_bytes()
        av.WHEELS[tag] = av.shared.WheelPin(len(raw), digest(raw), digest(NATIVE))
        return path

    def stage(self):
        return av.stage(self.wheel, self.repo, "3.7", self.dest)

    def test_preserves_native_license_dependencies_and_regenerates_record(self):
        result = self.stage()
        manifest = av.verify(self.dest, result["manifest_sha256"])
        with self.assertRaisesRegex(ValueError, "identity"):
            av.verify(
                self.dest, result["manifest_sha256"], target_python="3.7", require_official=True
            )
        self.assertEqual(manifest["source"]["commit"], av.PR)
        self.assertEqual(manifest["source"]["pull_requests"], [580, 582])
        self.assertEqual(set(manifest["source"]["files"]), {"python/" + name for name in av.PATCH})
        runtime = self.dest / "python"
        self.assertEqual((runtime / av.NATIVE).read_bytes(), NATIVE)
        for path, data in self.after.items():
            self.assertEqual((runtime / path).read_bytes(), data)
            self.assertEqual(
                manifest["source"]["replaced"]["python/" + path], digest(self.before[path])
            )
        dist = runtime / f"auroraview-{av.LOCAL}.dist-info"
        self.assertEqual((dist / "licenses/LICENSE").read_bytes(), LICENSE)
        self.assertFalse((runtime / av.DIST).exists())
        self.assertEqual((self.dest / "upstream/METADATA").read_bytes(), METADATA)
        self.assertEqual(
            (dist / "METADATA").read_bytes(), METADATA.replace(b"0.5.17", av.LOCAL.encode())
        )
        files = {
            p.relative_to(runtime).as_posix(): p.read_bytes()
            for p in runtime.rglob("*")
            if p.is_file()
        }
        record = (dist / "RECORD").relative_to(runtime).as_posix()
        self.assertEqual(files.pop(record), fixture_record(files, record))
        self.assertFalse(list(self.dest.rglob("*.whl")))

    def test_abi3_reproducibility_and_no_overwrite(self):
        tag = av.shared.ABI3
        self.files[av.DIST + "WHEEL"] = f"Root-Is-Purelib: false\nTag: {tag}\n".encode()
        wheel = self.pack(tag)
        first = av.stage(wheel, self.repo, "3.11", self.dest)
        second = av.stage(wheel, self.repo, "3.11", self.root / "second")
        self.assertEqual(first["manifest_sha256"], second["manifest_sha256"])
        with self.assertRaisesRegex(ValueError, "new private"):
            av.stage(wheel, self.repo, "3.11", self.dest)
        av.verify(self.dest, first["manifest_sha256"])

    def test_target_and_digest_checked_before_archive_is_opened(self):
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError("untrusted ZIP")):
            with self.assertRaisesRegex(ValueError, "ABI"):
                av.stage(self.wheel, self.repo, "3.11", self.dest)
            self.wheel.write_bytes(b"!" + self.wheel.read_bytes()[1:])
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.stage()
        self.assertFalse(self.dest.exists())

    def test_rejects_unlisted_paths_links_and_bad_record(self):
        for options in ({"broken_record": True}, {"link": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                av.stage(self.pack(**options), self.repo, "3.7", self.dest)
        self.files["../escape.py"] = b"unexpected"
        with self.assertRaisesRegex(ValueError, "layout"):
            av.stage(self.pack(), self.repo, "3.7", self.dest)
        self.assertFalse(self.dest.exists())
        self.assertFalse((self.root / "escape.py").exists())

    def test_refuses_wrong_baseline_and_changed_pr(self):
        with patch.dict(av.PATCH, {next(iter(self.after)): "a" * 64}):
            with self.assertRaisesRegex(ValueError, "Git SHA-256"):
                self.stage()
        self.files[next(iter(self.before))] = b"unknown release"
        with self.assertRaisesRegex(ValueError, "Git SHA-256"):
            av.stage(self.pack(), self.repo, "3.7", self.dest)
        self.assertFalse(self.dest.exists())

    def test_never_modifies_hardlinked_inputs_or_cached_modules(self):
        other = self.root / "cache"
        os.link(self.wheel, other)
        original = self.wheel.read_bytes()
        with self.assertRaisesRegex(ValueError, "plain path"):
            self.stage()
        self.assertEqual(other.read_bytes(), original)
        other.unlink()
        pin = self.stage()["manifest_sha256"]
        os.link(self.dest / "python" / av.NATIVE, other)
        with self.assertRaisesRegex(ValueError, "plain path"):
            av.verify(self.dest, pin)
        self.assertEqual(other.read_bytes(), NATIVE)

    def test_readback_failure_rolls_back_and_tampering_is_detected(self):
        with patch.object(av, "verify", side_effect=OSError("readback failed")):
            with self.assertRaises(OSError):
                self.stage()
        self.assertFalse(self.dest.exists())
        pin = self.stage()["manifest_sha256"]
        with self.assertRaisesRegex(ValueError, "Manifest"):
            av.verify(self.dest, "0" * 64)
        (self.dest / "python" / av.NATIVE).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            av.verify(self.dest, pin)


class OfficialRuntimeTests(unittest.TestCase):
    """Pin inert fixtures separately from the legacy Git-overlay fixtures."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.dest = self.root / "private 运行库"
        self.api = (
            b"from .packages import register_host_package\n"
            b"from .hosts import QtHostAdapterMixin\n"
            b"raise AssertionError('never import wheel code')\n"
        )
        self.pins = {}
        pins = patch.object(av.official, "WHEELS", self.pins)
        pins.start()
        self.addCleanup(pins.stop)

    def pack(self, tag=av.shared.CP37, *, declared=None, api=None, native=NATIVE):
        release = av.official
        files = {
            av.NATIVE: native,
            "auroraview/__init__.py": b"raise AssertionError('no imports')",
            "auroraview/adapter/__init__.py": self.api if api is None else api,
            release.DIST + "licenses/LICENSE": LICENSE,
            release.DIST + "METADATA": b"Name: auroraview\nVersion: 0.5.24\n",
            release.DIST + "WHEEL": f"Root-Is-Purelib: false\nTag: {declared or tag}\n".encode(),
        }
        files[release.RECORD] = fixture_record(files, release.RECORD)
        path = self.root / f"auroraview-0.5.24-{tag}.whl"
        with zipfile.ZipFile(path, "w") as wheel:
            for name, data in sorted(files.items()):
                wheel.writestr(name, data)
        raw = path.read_bytes()
        layout = digest(b"\0".join(sorted(name.encode() for name in files)))
        override = patch.object(release, "LAYOUT", layout)
        override.start()
        self.addCleanup(override.stop)
        inventory = av.shared._inventory({"python/" + k: v for k, v in files.items()})
        self.pins[tag] = release.Pin(
            1,
            len(raw),
            digest(raw),
            digest(native),
            digest(files[release.RECORD]),
            digest(av.shared._json(inventory)),
        )
        return path

    def test_no_git_no_overlay_and_vendor_bytes_are_preserved(self):
        for target, tag in (
            ("3.7", av.shared.CP37),
            ("3.8", av.shared.ABI3),
            ("3.14", av.shared.ABI3),
        ):
            wheel = self.pack(tag)
            root = self.root / target
            with patch.object(av, "_read_revision", side_effect=AssertionError("Git forbidden")):
                report = av.stage_official(wheel, target, root)
            pin = report["manifest_sha256"]
            manifest = av.verify(root, pin, target_python=target, require_official=True)
            self.assertEqual(manifest["target"]["tag"], tag)
            self.assertEqual(manifest["local_version"], "0.5.24")
            self.assertNotIn("source", manifest)
            with zipfile.ZipFile(wheel) as package:
                for name in package.namelist():
                    self.assertEqual((root / "python" / name).read_bytes(), package.read(name))
            with self.assertRaisesRegex(ValueError, "new private"):
                av.stage_official(wheel, target, root)
            with self.assertRaisesRegex(ValueError, "target mismatch"):
                av.verify(root, pin, target_python="3.11")
            with self.assertRaisesRegex(ValueError, "target is required"):
                av.verify(root, pin, require_official=True)

    def test_wrong_abi_or_same_size_corruption_rejected_before_zip(self):
        wheel = self.pack()
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError("untrusted archive")):
            for target in ("3.6", "3.8", "3.13t", "3.15"):
                with self.subTest(target=target), self.assertRaises(ValueError):
                    av.stage_official(wheel, target, self.dest)
            wheel.write_bytes(b"!" + wheel.read_bytes()[1:])
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                av.stage_official(wheel, "3.7", self.dest)
        self.assertFalse(self.dest.exists())

    def test_wrong_metadata_architecture_or_missing_adapter_is_refused(self):
        for options, reason in (
            ({"declared": av.shared.ABI3}, "native tag"),
            ({"native": NATIVE.replace(b"\x64\x86", b"\x4c\x01")}, "AMD64"),
            ({"api": b"# register_host_package\n__all__ = ['QtHostAdapterMixin']"}, "adapter APIs"),
        ):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, reason):
                av.stage_official(self.pack(**options), "3.7", self.dest)
            self.assertFalse(self.dest.exists())

    def test_changed_file_and_rehashed_manifest_do_not_override_release(self):
        report = av.stage_official(self.pack(), "3.7", self.dest)
        original = report["manifest_sha256"]
        path = self.dest / av.shared.MANIFEST
        manifest = json.loads(path.read_bytes())
        manifest["target"]["tag"] = av.shared.ABI3
        path.write_bytes(av.shared._json(manifest))
        with self.assertRaisesRegex(ValueError, "Manifest SHA"):
            av.verify(self.dest, original)
        with self.assertRaisesRegex(ValueError, "identity"):
            av.verify(self.dest, digest(path.read_bytes()))
        manifest["target"]["tag"] = av.shared.CP37
        name = "python/" + av.NATIVE
        changed = b"!" + NATIVE[1:]
        (self.dest / name).write_bytes(changed)
        manifest["files"][name]["sha256"] = digest(changed)
        path.write_bytes(av.shared._json(manifest))
        with self.assertRaisesRegex(ValueError, "inventory"):
            av.verify(self.dest, digest(path.read_bytes()))


class ReleaseContractTests(unittest.TestCase):
    def test_target_table_and_release_commit_match_the_sdk_lock(self):
        lock = json.loads((ROOT / "integration-lock.json").read_bytes())
        core = lock["native"]["auroraview-core"]
        self.assertEqual((av.official.TAG, av.official.COMMIT), (core["tag"], core["revision"]))
        self.assertEqual(av.shared.TARGETS, av.official.TARGETS)
        self.assertEqual(set(av.official.WHEELS), {av.shared.CP37, av.shared.ABI3})

    @unittest.skipUnless(os.environ.get("DCC_BUDDY_TEST_AV_WHEEL_DIR"), "no official wheelhouse")
    def test_official_windows_wheels(self):
        root = Path(os.environ["DCC_BUDDY_TEST_AV_WHEEL_DIR"])
        for version, tag in (("3.7", av.shared.CP37), ("3.8", av.shared.ABI3)):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                wheel = root / f"auroraview-0.5.24-{tag}.whl"
                dest = Path(tmp).resolve() / "verified"
                report = av.stage_official(wheel, version, dest)
                self.assertEqual(report["files"], 140)
                av.verify(
                    dest, report["manifest_sha256"], target_python=version, require_official=True
                )
                self.assertEqual(
                    av.official.installed_tag(
                        lambda name, size: av.shared._read(dest / "python" / name, size)
                    ),
                    tag,
                )


if __name__ == "__main__":
    unittest.main()
