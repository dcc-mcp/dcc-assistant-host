"""Test offline wheel input validation and both deployment variants."""

import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_kit as build  # noqa: E402


def wheel(path, name, version="0.1.0", extra=None, tamper=False):
    module = build.PACKAGES[name]
    prefix = module + "-" + version + ".dist-info/"
    metadata = f"Name: {name}\nVersion: {version}\n"
    if name in build.HOSTS:
        metadata += "Requires-Dist: dcc-assistant-host == 0.1.0\n"
    members = {
        module + "/__init__.py": b"__version__ = '0.1.0'\n",
        prefix + "METADATA": metadata.encode(),
        prefix + "WHEEL": b"Root-Is-Purelib: true\n",
        prefix + "licenses/LICENSE": b"test-license",
    }
    if name == build.SDK:
        for source in (ROOT / "src" / module).glob("*.py"):
            members[module + "/" + source.name] = source.read_bytes()
    members.update(extra or {})
    record = "".join(
        "{},{},{}\n".format(k, build._record_hash(v), len(v)) for k, v in members.items()
    )
    members[prefix + "RECORD"] = (record + prefix + "RECORD,,\n").encode()
    if tamper:
        members[module + "/__init__.py"] = b"changed"
    with zipfile.ZipFile(path, "w") as archive:
        for key, data in members.items():
            archive.writestr(key, data)
    return path


class KitTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.sdk = wheel(self.folder / "sdk.whl", build.SDK)
        self.host = wheel(self.folder / "host.whl", "maya-assistant")
        self.archive = self.folder / "dcc-assistant-web-0.1.0.zip"
        assets = {"index.html": b"test entry", "host.js": b"test module"}
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as pack:
            for filename, data in assets.items():
                pack.writestr(filename, data)
        self.archive.write_bytes(stream.getvalue())
        pin = build.bundle.Release("0.1.0", hashlib.sha256(self.archive.read_bytes()).hexdigest())
        overrides = patch.multiple(
            build.bundle, PIN=pin, _ASSETS={k: build.digest(v) for k, v in assets.items()}
        )
        overrides.start()
        self.addCleanup(overrides.stop)

    def test_desktop_kit_is_deterministic_and_contains_only_selected_hosts(self):
        first, second = self.folder / "a.zip", self.folder / "b.zip"
        result = build.build([self.sdk, self.host], self.archive, first)
        build.build([self.host, self.sdk], self.archive, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(result["hosts"], ["maya"])
        with zipfile.ZipFile(first) as pack:
            manifest = pack.read("DCC-Buddy/manifest.json")
            self.assertEqual(result["manifest_sha256"], build.digest(manifest))
            config = json.loads(manifest)
            self.assertIsNone(config["service"])
            self.assertIn("launch/open_maya.py", config["files"])
            self.assertNotIn("launch/open_unreal.py", config["files"])
            self.assertNotIn(build.NATIVE + build.SERVICE, config["files"])
            for key, value in config["files"].items():
                self.assertEqual(build.digest(pack.read("DCC-Buddy/" + key)), value)
        with self.assertRaises(FileExistsError):
            build.build([self.sdk, self.host], self.archive, first)

    def test_standalone_service_and_unreal_archive_are_pinned(self):
        host = wheel(self.folder / "unreal.whl", "unreal-assistant")
        service = self.folder / build.SERVICE
        service.write_bytes(b"non-executable fixture")
        (self.folder / "LICENSE").write_bytes(b"test")
        output = self.folder / "out.zip"
        args = ([self.sdk, host], self.archive, output, service)
        with self.assertRaisesRegex(ValueError, "service digest"):
            build.build(*args, "0" * 64, self.folder)
        self.assertFalse(output.exists())
        expected = build.digest(service.read_bytes())
        build.build(*args, expected, self.folder)
        with zipfile.ZipFile(output) as pack:
            self.assertEqual(
                pack.read("DCC-Buddy/unreal/" + self.archive.name), self.archive.read_bytes()
            )
            marker = pack.read("DCC-Buddy/" + build.NATIVE + ".service-sha256")
            self.assertEqual(marker.decode().strip(), expected)

    def test_invalid_or_substituted_wheels_are_rejected(self):
        path = self.folder / "bad.whl"
        for name in (
            "../escape.py",
            "maya_assistant/link.pyd",
            "sitecustomize.py",
            "maya_assistant/CON.py",
            "maya_assistant/relative:stream.py",
            "maya_assistant/__INIT__.py",
        ):
            with self.subTest(path=name), self.assertRaises(ValueError):
                build._wheel(wheel(path, "maya-assistant", extra={name: b"x"}).read_bytes())
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            build._wheel(wheel(path, "maya-assistant", tamper=True).read_bytes())
        with self.assertRaisesRegex(ValueError, "version"):
            build._wheel(wheel(path, "maya-assistant", version="0.2.0").read_bytes())
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            build.build([self.sdk, self.sdk, self.host], self.archive, self.folder / "bad.zip")
