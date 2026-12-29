"""Synthetic standard-library tests for build_distribution.py."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "distribution_builder", str(ROOT / "tools/build_distribution.py")
)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
ENTRY = ROOT / "tools/distribution_entry.py"
INSTALLER = ROOT / "src/dcc_assistant_host/installer.py"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zip_bytes(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo("DCC-Buddy/" + name, (2000, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, files[name], zipfile.ZIP_DEFLATED)
    return output.getvalue()


def make_input(folder, version, kind="desktop"):
    installer = INSTALLER.read_bytes()
    web = sha(("web-" + version).encode())
    files = {
        "installer.py": installer,
        "README.md": ("synthetic " + version).encode(),
        "python/dcc_assistant_host/_web/index.html": b"<html>synthetic</html>",
        "python/dcc_assistant_host/_web/host.js": b"synthetic-host",
        "python/dcc_assistant_host/_web/.release-sha256": (web + "\n").encode("ascii"),
    }
    service = None
    if kind == "standalone":
        service_data = ("synthetic-service-" + version).encode()
        service_path = "python/dcc_assistant_host/_native/dcc-buddy-service.exe"
        files[service_path] = service_data
        files["python/dcc_assistant_host/_native/.service-sha256"] = (
            sha(service_data) + "\n"
        ).encode("ascii")
        service = {"name": "dcc-buddy-service.exe", "sha256": sha(service_data)}
    channel = "dcc-buddy/linked-ui/v1" if kind == "linked" else "integration-preview"
    manifest = {
        "channel": channel,
        "version": version,
        "hosts": ["maya"],
        "web": {"version": version, "sha256": web},
        "service": service,
        "files": {name: sha(data) for name, data in files.items()},
    }
    if kind == "linked":
        manifest["source_manifest_sha256"] = "a" * 64
        manifest["assets_sha256"] = "b" * 64
    manifest_data = json.dumps(manifest, sort_keys=True, indent=2).encode("utf-8")
    files["manifest.json"] = manifest_data
    inner = zip_bytes(files)
    archive = folder / ("DCC-Buddy-" + version + ".zip")
    receipt = folder / ("linked.json" if kind == "linked" else "receipt.json")
    archive.write_bytes(inner)
    receipt.write_text(
        json.dumps(
            {
                "archive": archive.name,
                "sha256": sha(inner),
                "manifest_sha256": sha(manifest_data),
                "installer_sha256": sha(installer),
                "files": len(files) - 1,
                "hosts": ["maya"],
                "web": manifest["web"],
                **({"service": service} if kind == "standalone" else {}),
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return archive, receipt


def run_zip(path, command, prefix=None, env=None):
    args = [sys.executable, "-I", "-S", "-B", str(path), command]
    if prefix is not None:
        args += ["--prefix", str(prefix)]
    merged = dict(os.environ)
    merged.update(env or {})
    return subprocess.run(
        args,
        cwd=path.parent,
        env=merged,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="distribution-")
        self.root = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)

    def build(self, version="0.1.11", kind="desktop", name=None):
        archive, receipt = make_input(self.root, version, kind)
        output = self.root / (name or ("distribution-" + kind + "-" + version + ".zip"))
        result = builder.build(archive, receipt, output, ENTRY)
        self.assertEqual(result["distribution"], kind)
        self.assertTrue(output.is_file())
        return output, receipt

    def test_three_manifest_channels_and_reproducible_output(self):
        for kind in ("desktop", "standalone", "linked"):
            first, receipt = self.build(kind=kind)
            second = self.root / ("again-" + kind + ".zip")
            builder.build(
                Path(receipt).with_name(json.loads(receipt.read_text())["archive"]),
                receipt,
                second,
                ENTRY,
            )
            self.assertEqual(first.read_bytes(), second.read_bytes())
            checked = run_zip(first, "verify")
            self.assertEqual(checked.returncode, 0, checked.stderr.decode())
            payload = json.loads(checked.stdout)
            self.assertTrue(payload["verified"])
            self.assertEqual(payload["distribution"], kind)
            self.assertIn("web_sha256", payload)

    def test_lifecycle_uses_existing_installer_without_writing_before_verify(self):
        first, _ = self.build("0.1.11", "desktop", "one.zip")
        second, _ = self.build("0.1.12", "desktop", "two.zip")
        prefix = self.root / "private prefix"
        env = {"LOCALAPPDATA": str(self.root), "TEMP": str(self.root), "TMP": str(self.root)}
        result = run_zip(first, "install", prefix, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertTrue(prefix.is_dir())
        self.assertEqual(json.loads(result.stdout)["action"], "installed")
        self.assertEqual(run_zip(first, "doctor", prefix, env).returncode, 0)
        result = run_zip(second, "install", prefix, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout)["action"], "upgraded")
        self.assertEqual(
            json.loads(run_zip(second, "rollback", prefix, env).stdout)["action"], "rolled_back"
        )
        self.assertEqual(
            json.loads(run_zip(first, "doctor", prefix, env).stdout)["action"], "healthy"
        )
        result = run_zip(first, "uninstall", prefix, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertFalse(prefix.exists())

    def test_tampered_inner_archive_refuses_without_prefix(self):
        package, _ = self.build()
        tampered = self.root / "tampered.zip"
        with zipfile.ZipFile(package) as source, zipfile.ZipFile(tampered, "w") as output:
            for info in source.infolist():
                data = source.read(info)
                if info.filename.endswith(".zip"):
                    inner = io.BytesIO(data)
                    changed_inner = io.BytesIO()
                    with zipfile.ZipFile(inner) as source_inner, zipfile.ZipFile(
                        changed_inner, "w"
                    ) as output_inner:
                        for inner_info in source_inner.infolist():
                            inner_data = source_inner.read(inner_info)
                            if inner_info.filename.endswith("README.md"):
                                inner_data += b"tampered"
                            output_inner.writestr(inner_info, inner_data)
                    data = changed_inner.getvalue()
                output.writestr(info, data)
        prefix = self.root / "should-not-exist"
        result = run_zip(tampered, "install", prefix, {"LOCALAPPDATA": str(self.root)})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(prefix.exists())

    def test_build_rejects_unsafe_inner_name(self):
        archive, receipt = make_input(self.root, "0.1.11")
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(bad, "w") as output:
            for info in source.infolist():
                name = (
                    "DCC-Buddy/../escape" if info.filename.endswith("README.md") else info.filename
                )
                output.writestr(name, source.read(info))
        with self.assertRaises(ValueError):
            builder.build(bad, receipt, self.root / "bad-output.zip", ENTRY)

    def test_implementation_is_standard_library_only(self):
        for path in (ROOT / "tools/build_distribution.py", ROOT / "tools/distribution_entry.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [item.name.split(".")[0] for item in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module.split(".")[0]] if node.module else []
                else:
                    continue
                self.assertTrue(
                    set(names).issubset(
                        {
                            "__future__",
                            "argparse",
                            "ast",
                            "contextlib",
                            "hashlib",
                            "importlib",
                            "io",
                            "json",
                            "os",
                            "pathlib",
                            "re",
                            "stat",
                            "sys",
                            "tempfile",
                            "unicodedata",
                            "zipfile",
                        }
                    ),
                    (path, names),
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
