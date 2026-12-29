"""Test offline wheel input validation and both deployment variants."""

import hashlib
import importlib.util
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
            for tool in ("check_environment.py", "auroraview_release.py"):
                self.assertEqual(
                    pack.read("DCC-Buddy/launch/" + tool), (ROOT / "tools" / tool).read_bytes()
                )
            self.assertNotIn("launch/open_unreal.py", config["files"])
            self.assertNotIn(build.NATIVE + build.SERVICE, config["files"])
            for key, value in config["files"].items():
                self.assertEqual(build.digest(pack.read("DCC-Buddy/" + key)), value)
        with self.assertRaises(FileExistsError):
            build.build([self.sdk, self.host], self.archive, first)

    def test_kit_readme_repoints_guide_links_and_checkout_keeps_them(self):
        kit = self.folder / "readme.zip"
        build.build([self.sdk, self.host], self.archive, kit)
        with zipfile.ZipFile(kit) as pack:
            readme = pack.read("DCC-Buddy/README.md").decode("utf-8")
            self.assertIn("](docs/core-runtime.md#stage-the-private-maya-adapter)", readme)
            self.assertIn("](docs/core-runtime.md)", readme)
            self.assertIn("](docs/auroraview-runtime.md)", readme)
            self.assertIn("](docs/installer.md)", readme)
            self.assertNotIn("](core-runtime.md#", readme)
            self.assertNotIn("](auroraview-runtime.md)", readme)
            self.assertIn("DCC-Buddy/docs/core-runtime.md", pack.namelist())
            self.assertIn("DCC-Buddy/docs/auroraview-runtime.md", pack.namelist())
        checkout = (build.ROOT / "docs/quickstart.md").read_text(encoding="utf-8")
        self.assertIn("](core-runtime.md#stage-the-private-maya-adapter)", checkout)
        self.assertIn("](auroraview-runtime.md)", checkout)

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


class ExplicitWebReleaseTests(unittest.TestCase):
    """Exercise the alternate release without patching the SDK's default pins."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name).resolve()
        self.wheels = [
            wheel(self.folder / "sdk.whl", build.SDK),
            wheel(self.folder / "host.whl", "unreal-assistant"),
        ]
        self.archive = self.folder / "dcc-assistant-web-0.1.1.zip"
        self.output = self.folder / "kit.zip"
        self.assets = {
            "index.html": b"test",
            "host.js": b"test module",
            "assets/app.js": b"test script",
            "LICENSE": b"test license",
            "NOTICE": b"test notice",
            "legal/THIRD-PARTY-NOTICES.txt": b"test attribution",
        }
        self.sha = self.write_archive()

    def write_archive(self):
        with zipfile.ZipFile(self.archive, "w") as archive:
            for name, data in self.assets.items():
                archive.writestr(name, data)
        return build.digest(self.archive.read_bytes())

    def test_exact_archive_and_explicit_digest_are_required(self):
        default = build.bundle.PIN
        for archive, sha in (
            (self.archive, None),
            (self.archive, ""),
            (self.archive, "z" * 64),
            (self.archive, "0" * 64),
            (self.archive, default.sha256),
            (self.folder / default.filename, self.sha),
            (self.folder / "dcc-assistant-web-0.1.2.zip", self.sha),
        ):
            with self.subTest(archive=archive.name, sha=sha), self.assertRaises(ValueError):
                build.build(self.wheels, archive, self.output, web_sha256=sha)
            self.assertFalse(self.output.exists())
        del self.assets["host.js"]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            build.build(self.wheels, self.archive, self.output, web_sha256=self.write_archive())
        self.assertFalse(self.output.exists())

    def test_candidate_has_its_own_static_runtime_pins_and_verified_unreal_copy(self):
        default = build.bundle.PIN
        source = ROOT / "src/dcc_assistant_host/bundle.py"
        before = source.read_bytes()
        result = build.build(self.wheels, self.archive, self.output, web_sha256=self.sha.upper())
        self.assertEqual(result["web"], {"version": "0.1.1", "sha256": self.sha})
        with zipfile.ZipFile(self.output) as pack:
            pack.extractall(self.folder)
        root = self.folder / "DCC-Buddy"
        manifest = (root / "manifest.json").read_bytes()
        self.assertEqual(build.digest(manifest), result["manifest_sha256"])
        self.assertEqual(json.loads(manifest)["web"], result["web"])
        self.assertEqual(
            (root / "unreal" / self.archive.name).read_bytes(), self.archive.read_bytes()
        )
        module = root / "python/dcc_assistant_host/bundle.py"
        self.assertEqual(
            json.loads(manifest)["files"]["python/dcc_assistant_host/bundle.py"],
            build.digest(module.read_bytes()),
        )
        spec = importlib.util.spec_from_file_location("kit_fixture_bundle", module)
        runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime)
        self.assertEqual(runtime.PIN._asdict(), result["web"])
        web = module.parent / "_web"
        self.assertEqual(runtime.packaged_entry(), web / "index.html")
        for path in ("host.js", "assets/app.js", ".release-sha256"):
            item = web / path
            original = item.read_bytes()
            item.write_bytes(b"modified")
            with self.assertRaises(runtime.NotReady):
                runtime.packaged_entry()
            item.write_bytes(original)
        self.assertEqual(source.read_bytes(), before)
        self.assertIs(build.bundle.PIN, default)
        self.assertEqual(default.version, "0.1.0")
        self.assertEqual(build.web_release(self.folder / default.filename), default)

    def test_replacement_after_staging_cannot_repin_the_kit(self):
        stage = build.stage_web.stage
        for change in ("staged", "archive"):

            def replace(archive, staged, pin):
                stage(archive, staged, pin)
                target = staged / "host.js" if change == "staged" else archive
                target.write_bytes(b"changed")

            with self.subTest(change=change), patch.object(build.stage_web, "stage", replace):
                with self.assertRaisesRegex(ValueError, "per-file|changed during staging"):
                    build.build(self.wheels, self.archive, self.output, web_sha256=self.sha)
                self.assertFalse(self.output.exists())
