"""Offline staging tests. The synthetic packages and Git blobs are never imported."""

import base64
import hashlib
import io
import os
import stat
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import stage_core_runtime as core  # noqa: E402

PROJECT = b'[project]\nname = "dcc-mcp-core"\nversion = "0.22.5"\n'
OLD = b"raise AssertionError('wheel code ran')\n"
LICENSE = b"fixture MIT text"
NOTICE = b"fixture notice"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git_fixture(repo, files):
    """Small loose object database, independent of user Git settings and identity."""
    objects = repo / ".git/objects"
    objects.mkdir(parents=True)
    # A regular Git command in this clone would fail. The stager must not load its config.
    (repo / ".git/config").write_bytes(b"[invalid git config\n")

    def store(kind, content):
        raw = kind + b" " + str(len(content)).encode() + b"\0" + content
        oid = hashlib.sha1(raw).hexdigest()
        target = objects / oid[:2] / oid[2:]
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(zlib.compress(raw))
        return oid

    def tree(node):
        entries = bytearray()
        for name, item in sorted(node.items()):
            if isinstance(item, dict):
                mode, oid = b"40000 ", tree(item)
            else:
                mode, oid = b"100644 ", store(b"blob", item)
            entries.extend(mode + name.encode() + b"\0" + bytes.fromhex(oid))
        return store(b"tree", bytes(entries))

    root = {}
    for path, content in files.items():
        node = root
        for part in path.split("/")[:-1]:
            node = node.setdefault(part, {})
        node[path.split("/")[-1]] = content
    raw = ("tree " + tree(root) + "\n\nsynthetic pinned tree\n").encode()
    return store(b"commit", raw), digest(raw)


def fixture_files(tag):
    native = bytearray(128)
    native[:2] = b"MZ"
    struct.pack_into("<I", native, 60, 64)
    native[64:70] = b"PE\0\0\x64\x86"
    native[88:90] = b"\x0b\x02"
    return {
        core.PACKAGE + "__init__.py": OLD,
        core.PACKAGE + "_runtime/__init__.py": OLD,
        core.PACKAGE + "_install_lifecycle_sidecar.py": OLD,
        core.PACKAGE + core.EXPORT: OLD,
        core.PACKAGE + "THIRD_PARTY_LICENSES.txt": b"third party",
        core.PACKAGE + "THIRD_PARTY_NOTICES.txt": b"notices",
        core.NATIVE: bytes(native),
        core.DIST + "METADATA": (
            f"Name: dcc-mcp-core\nVersion: 0.22.5\nRequires-Dist: {core.SERVER}\n"
        ).encode(),
        core.DIST + "WHEEL": f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n".encode(),
        core.DIST + "licenses/LICENSE": LICENSE,
        core.DIST + "licenses/NOTICE": NOTICE,
        core.DIST + "sboms/dcc-mcp-core.cyclonedx.json": b"{}",
    }


def fixture_record(files, record):
    rows = []
    for name, data in sorted(files.items()):
        value = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append(f"{name},sha256={value},{len(data)}\n")
    return ("".join(rows) + record + ",,\n").encode()


class CoreRuntimeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / "local clone"
        self.dest = self.root / "runtime"
        self.sources = {
            name: f"raise AssertionError('source code ran: {name}')\n".encode()
            for name in core.SOURCES
        }
        commit, commit_hash = git_fixture(
            self.repo,
            {
                "pyproject.toml": PROJECT,
                "LICENSE": LICENSE,
                "NOTICE": NOTICE,
                "setup.py": OLD,
                "python/dcc_mcp_core/other.py": OLD,
                **{"python/" + core.PACKAGE + name: data for name, data in self.sources.items()},
            },
        )
        modified = self.repo / "python" / core.PACKAGE / core.EXPORT
        modified.parent.mkdir(parents=True)
        modified.write_bytes(b"dirty working copy")
        self.pins = patch.multiple(
            core,
            COMMIT=commit,
            COMMIT_SHA256=commit_hash,
            PROJECT_SHA256=digest(PROJECT),
            BASE_EXPORT=digest(OLD),
            SOURCES={name: digest(data) for name, data in self.sources.items()},
            WHEELS={},
        )
        self.pins.start()
        self.addCleanup(self.pins.stop)
        self.wheel = self.make_wheel()

    def make_wheel(self, tag=core.CP37, changes=None, bad_record=False, link=None):
        files = fixture_files(tag)
        files.update(changes or {})
        record = core.DIST + "RECORD"
        files[record] = fixture_record(files, record)
        if bad_record:
            files[core.NATIVE] += b"bad digest"
        path = self.root / f"dcc_mcp_core-0.22.5-{tag}.whl"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in files.items():
                entry = zipfile.ZipInfo(name)
                if name == link:
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(entry, data)
        raw = path.read_bytes()
        core.WHEELS[tag] = core.WheelPin(len(raw), digest(raw), digest(files[core.NATIVE]))
        return path

    def stage(self, target="3.7", wheel=None, output=None):
        return core.stage(wheel or self.wheel, self.repo, target, output or self.dest)

    def test_stages_only_pinned_blobs_and_regenerates_private_metadata(self):
        with patch.dict(os.environ, {"GIT_DIR": str(self.root), "GIT_CONFIG_COUNT": "9000"}):
            result = self.stage()
        manifest = core.verify(self.dest, result["manifest_sha256"])
        self.assertEqual(manifest["source"]["commit"], core.COMMIT)
        self.assertEqual(manifest["target"]["tag"], core.CP37)
        self.assertEqual(manifest["wheel"]["sha256"], digest(self.wheel.read_bytes()))
        self.assertEqual(
            manifest["source"]["replaced"], {"python/" + core.PACKAGE + core.EXPORT: digest(OLD)}
        )
        self.assertNotIn(str(self.root), (self.dest / "manifest.json").read_text())
        runtime = self.dest / "python"
        self.assertFalse((runtime / core.DIST).exists())
        dist = runtime / ("dcc_mcp_core-" + result["local_version"] + ".dist-info")
        self.assertIn("Version: 0.22.5+maya.", (dist / "METADATA").read_text())
        self.assertEqual((dist / "licenses/LICENSE").read_bytes(), LICENSE)
        self.assertEqual((dist / "licenses/NOTICE").read_bytes(), NOTICE)
        self.assertEqual(
            (runtime / core.NATIVE).read_bytes(), fixture_files(core.CP37)[core.NATIVE]
        )
        self.assertEqual((runtime / core.PACKAGE / "__init__.py").read_bytes(), OLD)
        for name, data in self.sources.items():
            self.assertEqual((runtime / core.PACKAGE / name).read_bytes(), data)
        self.assertFalse((runtime / core.PACKAGE / "other.py").exists())
        self.assertFalse(list(self.dest.rglob("*.whl")))
        record = (dist / "RECORD").relative_to(runtime).as_posix()
        active = {
            p.relative_to(runtime).as_posix(): p.read_bytes()
            for p in runtime.rglob("*")
            if p.is_file()
        }
        self.assertEqual(active.pop(record), fixture_record(active, record))
        self.assertEqual(
            set(manifest["files"]),
            {
                p.relative_to(self.dest).as_posix()
                for p in self.dest.rglob("*")
                if p.is_file() and p.name != "manifest.json"
            },
        )
        for name, item in manifest["files"].items():
            data = (self.dest / name).read_bytes()
            self.assertEqual(item, {"sha256": digest(data), "size": len(data)})

    def test_official_runtime_keeps_the_original_wheel_without_reading_git(self):
        with patch.object(core, "_read_sources", side_effect=AssertionError("unexpected Git")):
            result = core.stage_official(self.wheel, "3.7", self.dest)
        summary = core.verify(self.dest, result["manifest_sha256"])
        self.assertEqual(summary["format"], "private-core-wheel-v1")
        self.assertEqual(summary["local_version"], core.VERSION)
        self.assertNotIn("source", summary)
        with zipfile.ZipFile(self.wheel) as wheel:
            self.assertEqual(set(summary["files"]), {"python/" + n for n in wheel.namelist()})
            for name in wheel.namelist():
                self.assertEqual((self.dest / "python" / name).read_bytes(), wheel.read(name))
        (self.dest / "python" / core.NATIVE).write_bytes(b"altered")
        with self.assertRaises(ValueError):
            core.verify(self.dest, result["manifest_sha256"])

    def test_missing_maya_checkout_does_not_fall_back_to_an_official_wheel(self):
        with self.assertRaisesRegex(ValueError, "repository"):
            core.stage(self.wheel, None, "3.7", self.dest)
        self.assertFalse(self.dest.exists())

    def test_official_cli_rejects_ambiguous_selection_and_wrong_abi(self):
        arguments = [
            "stage",
            "--target-python",
            "3.11",
            "--wheel",
            str(self.wheel),
            "--output",
            str(self.dest),
        ]
        with redirect_stderr(io.StringIO()):
            for extra in [[], ["--official", "--core-repo", str(self.repo)]]:
                with self.assertRaises(SystemExit):
                    core.main(arguments + extra)
            self.assertEqual(core.main(arguments + ["--official"]), 1)
        self.assertFalse(self.dest.exists())

    def test_abi3_is_reproducible_between_private_roots(self):
        wheel = self.make_wheel(core.ABI3)
        first = self.stage("3.11", wheel)
        second = self.stage("3.11", wheel, self.root / "new")
        self.assertEqual(first["tag"], core.ABI3)
        self.assertEqual(first["manifest_sha256"], second["manifest_sha256"])

    def test_wrong_target_or_wheel_identity_is_rejected_before_git(self):
        for target, wheel in [
            ("3.6", self.wheel),
            ("3.7t", self.wheel),
            ("3.8", self.wheel),
            ("3.7", self.make_wheel(core.ABI3)),
            ("3.11", self.root / "other.whl"),
        ]:
            with self.subTest(target=target, wheel=wheel.name), self.assertRaises(ValueError):
                self.stage(target, wheel)
        self.assertFalse(self.dest.exists())

    def test_untrusted_archive_is_rejected_before_zip_parsing(self):
        self.wheel.write_bytes(b"X" + self.wheel.read_bytes()[1:])
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError("opened untrusted ZIP")):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                self.stage()
        self.assertFalse(self.dest.exists())

    def test_rejects_unsafe_members_even_when_fixture_hash_matches(self):
        for name in (
            "../escape.py",
            "dcc_mcp_core/../../escape.py",
            "dcc_mcp_core/a\\b.py",
            "/root.py",
            "dcc_mcp_core/CON.py",
            "dcc_mcp_core/other.pyd",
            "unrelated/run.py",
            "dcc_mcp_core/__INIT__.py",
            "dcc_mcp_core/bad:ads.py",
            "startup.pth",
            "dcc_mcp_core/__init__.py/more.py",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.stage(wheel=self.make_wheel(changes={name: b"bad"}))
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.stage(wheel=self.make_wheel(link=core.PACKAGE + "__init__.py"))
        self.assertFalse((self.root / "escape.py").exists())
        self.assertFalse(self.dest.exists())

    def test_rejects_ambiguous_metadata_record_native_or_license(self):
        files = fixture_files(core.CP37)
        for name, data in [
            (core.DIST + "WHEEL", b"Root-Is-Purelib: false\nTag: cp38-abi3-win_amd64\n"),
            (core.DIST + "METADATA", files[core.DIST + "METADATA"] + b"Version: 0.22.5\n"),
            (core.DIST + "licenses/LICENSE", b"wrong"),
            (core.NATIVE, b"MZ" + bytes(127)),
            (core.PACKAGE + core.EXPORT, b"wrong baseline"),
            (core.PACKAGE + "_runtime/instance_identity.py", b"unexpected replacement"),
        ]:
            with self.subTest(member=name), self.assertRaises(ValueError):
                self.stage(wheel=self.make_wheel(changes={name: data}))
        with self.assertRaisesRegex(ValueError, "RECORD"):
            self.stage(wheel=self.make_wheel(bad_record=True))
        self.assertFalse(self.dest.exists())

    def test_missing_commit_and_bad_source_pins_fail_before_publication(self):
        cases = [
            {"COMMIT": "a" * 40},
            {"COMMIT_SHA256": "f" * 64},
            {"PROJECT_SHA256": "f" * 64},
            {"SOURCES": {**core.SOURCES, core.EXPORT: "f" * 64}},
        ]
        for changes in cases:
            with self.subTest(changes=changes), patch.multiple(core, **changes):
                with self.assertRaises(ValueError):
                    self.stage()
                self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".core-objects-*")))

    def test_existing_directory_is_never_merged_or_replaced(self):
        self.dest.mkdir()
        marker = self.dest / "user-data"
        marker.write_bytes(b"unchanged")
        with self.assertRaisesRegex(ValueError, "new private"):
            self.stage()
        self.assertEqual(list(self.dest.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"unchanged")
        with self.assertRaises(ValueError):
            self.stage(output=self.dest / ".." / "other")

    def test_failure_rolls_back_only_this_operation(self):
        with patch.object(core, "verify", side_effect=OSError("read-back failure")):
            with self.assertRaisesRegex(OSError, "read-back"):
                self.stage()
        self.assertFalse(self.dest.exists())
        self.assertTrue(self.wheel.is_file())
        self.assertTrue(self.repo.is_dir())

    def test_verification_detects_tampering_and_untracked_entries(self):
        pin = self.stage()["manifest_sha256"]
        with self.assertRaisesRegex(ValueError, "Manifest"):
            core.verify(self.dest, "f" * 64)
        extra = self.dest / "python/sitecustomize.py"
        extra.write_bytes(OLD)
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            core.verify(self.dest, pin)
        extra.unlink()
        native = self.dest / "python" / core.NATIVE
        native.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            core.verify(self.dest, pin)
        native.unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            core.verify(self.dest, pin)

    def test_verify_refuses_hard_links_with_the_right_bytes(self):
        pin = self.stage()["manifest_sha256"]
        native = self.dest / "python" / core.NATIVE
        os.link(native, self.root / "other")
        with self.assertRaisesRegex(ValueError, "plain path"):
            core.verify(self.dest, pin)

    def test_cli_reports_nonzero_refusal_without_traceback(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            code = core.main(
                [
                    "stage",
                    "--core-repo",
                    str(self.repo),
                    "--wheel",
                    str(self.wheel),
                    "--target-python",
                    "3.10",
                    "--output",
                    str(self.dest),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("ABI", errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
