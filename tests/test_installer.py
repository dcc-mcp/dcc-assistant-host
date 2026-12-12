"""Black-box CLI and failure tests using disposable, inert DCC Buddy packages."""

import hashlib
import importlib.util
import io
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "src/dcc_assistant_host/installer.py"
SPEC = importlib.util.spec_from_file_location("standalone_installer", str(SCRIPT))
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)

CORE = "python/dcc_assistant_host/"
SERVICE = CORE + "_native/dcc-buddy-service.exe"
SERVICE_MARKER = CORE + "_native/.service-sha256"
ENTRY = CORE + "_web/index.html"
MARKER = CORE + "_web/.release-sha256"
MODULE = "python/maya_assistant/__init__.py"
RECEIPT = ".dcc-buddy.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(folder):
    return {
        item.relative_to(folder).as_posix(): item.read_bytes() if item.is_file() else None
        for item in folder.rglob("*")
    }


class TestInstaller(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows directory permissions")
    def test_private_directories_grant_the_installer_user_even_when_owner_is_a_group(self):
        import ctypes
        import re
        from ctypes import wintypes as win

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        security = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel.LocalFree.argtypes = [win.LPVOID]
        kernel.LocalFree.restype = win.LPVOID
        user = installer._windows_user_sid(kernel, security)
        get = security.GetFileSecurityW
        get.argtypes = [win.LPCWSTR, win.DWORD, win.LPVOID, win.DWORD, ctypes.POINTER(win.DWORD)]
        convert = security.ConvertSecurityDescriptorToStringSecurityDescriptorW
        convert.argtypes = [
            win.LPVOID,
            win.DWORD,
            win.DWORD,
            ctypes.POINTER(win.LPWSTR),
            win.LPVOID,
        ]
        sid_to_string = security.ConvertStringSidToSidW
        sid_to_string.argtypes = [win.LPCWSTR, ctypes.POINTER(win.LPVOID)]
        sid_to_text = security.ConvertSidToStringSidW
        sid_to_text.argtypes = [win.LPVOID, ctypes.POINTER(win.LPWSTR)]

        def numeric_sid(token):
            sid = win.LPVOID()
            self.assertTrue(sid_to_string(token, ctypes.byref(sid)))
            try:
                text = win.LPWSTR()
                self.assertTrue(sid_to_text(sid, ctypes.byref(text)))
                try:
                    return text.value
                finally:
                    kernel.LocalFree(text)
            finally:
                kernel.LocalFree(sid)

        def canonical(acl):
            # Windows renders well-known SIDs as SDDL aliases (e.g. LA for the
            # local Administrator). Normalize every ACE trustee to its numeric
            # SID so the assertion holds on both elevated and ordinary shells.
            return re.sub(
                r";([A-Za-z]{2,})\)",
                lambda match: ";" + numeric_sid(match.group(1)) + ")",
                acl,
            )

        def dacl(path):
            size = win.DWORD()
            get(str(path), 4, None, 0, ctypes.byref(size))
            self.assertGreater(size.value, 0)
            buf = ctypes.create_string_buffer(size.value)
            self.assertTrue(get(str(path), 4, buf, size, ctypes.byref(size)))
            out = win.LPWSTR()
            self.assertTrue(convert(buf, 1, 4, ctypes.byref(out), None))
            try:
                return canonical(out.value)
            finally:
                kernel.LocalFree(out)

        self.install(self.pin)
        for folder in (
            self.prefix,
            self.current,
            self.current / CORE,
            (self.current / ENTRY).parent,
        ):
            acl = dacl(folder)
            self.assertTrue(acl.startswith("D:P"), acl)
            self.assertIn("(A;OICI;FA;;;{})".format(user), acl)
            self.assertEqual(acl.count("(A;"), 3)
            self.assertIn("(A;OICI;FA;;;S-1-5-18)", acl)
            self.assertIn("(A;OICI;FA;;;S-1-5-32-544)", acl)
        self.assertIn(user, dacl(self.current / ENTRY))
        previous = dacl(self.current)
        with self.assertRaises(FileExistsError):
            installer._mkdir_private(self.current)
        self.assertEqual(dacl(self.current), previous)

    @unittest.skipUnless(os.name == "nt", "Windows directory permissions")
    def test_private_directory_requires_persistent_acls_before_creation(self):
        import ctypes

        real_windll = ctypes.WinDLL
        real_kernel = real_windll("kernel32", use_last_error=True)

        class NoAclWinDLL:
            """A WinDLL factory whose kernel32 reports no persistent ACLs."""

            def __new__(cls, name, *args, **kwargs):
                if name.lower().startswith("kernel32"):
                    return _NoAclKernel()
                return real_windll(name, *args, **kwargs)

        class _NoAclKernel:
            def __getattr__(self, name):
                return getattr(real_kernel, name)

            @staticmethod
            def GetVolumeInformationW(*_args):
                # argtypes are not applied to a Python callable, so the output
                # argument is still the raw byref object from the caller.
                flags_out = _args[5]
                target = getattr(flags_out, "_obj", flags_out)
                target.value = 0x00000003
                return 1

        target = self.root / "no-acl-volume" / "private"
        with patch.object(installer.ctypes, "WinDLL", NoAclWinDLL):
            with self.assertRaisesRegex(ValueError, "persistent ACLs"):
                installer._mkdir_private(target)
        self.assertFalse(target.parent.exists())
        self.assertFalse(target.exists())

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.prefix = self.root / "Private DCC Buddy"
        self.current = self.prefix / "current"
        self.previous = self.prefix / "previous"
        self.source = self.root / "DCC-Buddy"
        self.manifest = self.source / "manifest.json"
        self.pin = self.build("1")

    def build(self, version, *, standalone=True):
        web = {"version": "0.1.0", "sha256": digest(b"zip")}
        payload = {
            ENTRY: b"<html>DCC Buddy</html>",
            MARKER: (web["sha256"] + "\n").encode(),
            CORE + "__init__.py": b"raise RuntimeError('never import host code')",
            MODULE: b"raise RuntimeError('never import adapters')",
            "README.md": version.encode(),
        }
        service = None
        if standalone:
            payload[SERVICE] = b"inert-service-" + version.encode()
            service = {"name": Path(SERVICE).name, "sha256": digest(payload[SERVICE])}
            payload[SERVICE_MARKER] = (service["sha256"] + "\n").encode("ascii")
        else:
            for name in (SERVICE, SERVICE_MARKER):
                path = self.source / name
                if path.exists():
                    path.unlink()
            native = self.source / CORE / "_native"
            if native.exists():
                native.rmdir()
        for name, data in payload.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.data = {
            "channel": "local-preview",
            "future": {"build": version},
            "service": service,
            "web": web,
            "files": {name: digest(data) for name, data in payload.items()},
        }
        return self.write_manifest()

    def write_manifest(self, raw=None):
        data = json.dumps(self.data, indent=2, ensure_ascii=False).encode() if raw is None else raw
        self.manifest.write_bytes(data)
        return digest(data)

    def cli(self, command, *options, ok=True, prefix=None):
        out, err = io.StringIO(), io.StringIO()
        # The test runner may be elevated. Do not expose an override in the CLI.
        with patch.object(installer, "_is_admin", return_value=False), redirect_stdout(
            out
        ), redirect_stderr(err):
            code = installer.main([command, "--prefix", str(prefix or self.prefix), *options])
        if not ok:
            self.assertEqual(code, 1, out.getvalue())
            self.assertEqual(out.getvalue(), "")
            self.assertIn("DCC Buddy", err.getvalue())
            return err.getvalue()
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(err.getvalue(), "")
        return json.loads(out.getvalue())

    def install(self, pin=None, **options):
        return self.cli(
            "install", "--source", str(self.source), "--manifest-sha256", pin or self.pin, **options
        )

    def test_desktop_only_install_and_switch_both_ways(self):
        desktop = self.build("1", standalone=False)
        self.assertEqual(self.install(desktop)["action"], "installed")
        self.assertEqual(self.install(desktop)["action"], "unchanged")
        self.assertFalse((self.current / CORE / "_native").exists())
        self.assertEqual(self.cli("doctor")["current"], desktop)
        standalone = self.build("2")
        self.assertEqual(self.install(standalone)["previous"], desktop)
        self.assertTrue((self.current / SERVICE_MARKER).is_file())
        self.assertEqual(self.cli("rollback")["current"], desktop)
        self.assertFalse((self.current / CORE / "_native").exists())
        self.assertTrue((self.previous / SERVICE).is_file())
        self.assertEqual(self.cli("rollback")["current"], standalone)
        newer = self.build("3", standalone=False)
        self.assertEqual(self.install(newer)["current"], newer)
        self.assertFalse((self.current / CORE / "_native").exists())
        self.assertEqual(self.cli("doctor")["previous"], standalone)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_desktop_only_forbids_native_payload_and_empty_native_directory(self):
        self.data["service"] = None
        self.install(self.write_manifest(), ok=False)
        pin = self.build("1", standalone=False)
        native = self.source / CORE / "_native"
        native.mkdir()
        self.install(pin, ok=False)
        for filename in ("extra.bin", ".service-sha256", "dcc-buddy-service.exe"):
            with self.subTest(filename=filename):
                file = native / filename
                file.write_bytes(b"undeclared service")
                path = file.relative_to(self.source).as_posix()
                self.data["files"][path] = digest(file.read_bytes())
                self.install(self.write_manifest(), ok=False)
                del self.data["files"][path]
                file.unlink()
        self.assertFalse(self.prefix.exists())

    def test_standalone_marker_bytes_must_match_even_if_their_file_digest_is_recomputed(self):
        pin = self.data["service"]["sha256"].encode("ascii")
        for raw in (pin, pin + b"\r\n", pin.upper() + b"\n", b"0" * 64 + b"\n", pin + b"\n\n"):
            with self.subTest(raw=raw):
                (self.source / SERVICE_MARKER).write_bytes(raw)
                self.data["files"][SERVICE_MARKER] = digest(raw)
                self.install(self.write_manifest(), ok=False)
                self.assertFalse(self.prefix.exists())
        self.build("1")
        (self.source / SERVICE_MARKER).unlink()
        del self.data["files"][SERVICE_MARKER]
        self.install(self.write_manifest(), ok=False)
        self.build("1")
        del self.data["service"]
        self.install(self.write_manifest(), ok=False)
        self.assertFalse(self.prefix.exists())

    def test_installed_service_marker_change_blocks_rollback_and_uninstall(self):
        self.install()
        self.install(self.build("2", standalone=False))
        (self.previous / SERVICE_MARKER).write_bytes(b"0" * 64 + b"\n")
        before = snapshot(self.prefix)
        for command in ("doctor", "rollback", "uninstall"):
            self.cli(command, ok=False)
        self.assertEqual(snapshot(self.prefix), before)

    def test_full_kit_includes_the_standalone_installer_and_utf8_package_data(self):
        files = {
            "installer.py": SCRIPT.read_bytes(),
            "python/qt_assistant_panel.py": b"raise RuntimeError('do not run')",
            CORE + "assets/\u9762\u677f \u2605.json": b"{}",
            "unreal/dcc-assistant-web-0.1.0.zip": b"zip",
            "launch/DCC Buddy (offline).cmd": b"inert launcher",
            "licenses/Caf\u00e9 + Co/NOTICE.txt": b"fixture",
        }
        for name, data in files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self.data["files"][name] = digest(data)
        pin = self.write_manifest()
        self.assertEqual(self.install(pin)["current"], pin)
        self.assertEqual(snapshot(self.source), snapshot(self.current))
        self.cli("doctor", "--manifest-sha256", pin)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_install_repeat_read_only_doctor_and_uninstall(self):
        self.assertEqual(self.install(self.pin.upper())["current"], self.pin)
        self.assertEqual(snapshot(self.current), snapshot(self.source))
        before = snapshot(self.prefix)
        active = (self.current / SERVICE).stat()
        self.assertEqual(self.install()["action"], "unchanged")
        self.assertEqual((self.current / SERVICE).stat().st_ino, active.st_ino)
        self.assertIsNone(self.cli("doctor")["previous"])
        self.cli("rollback", ok=False)
        self.assertEqual(snapshot(self.prefix), before)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())
        self.assertTrue(self.manifest.is_file())
        self.cli("doctor", ok=False)
        self.assertFalse(self.prefix.exists())

    def test_switch_web_releases_with_independent_pins(self):
        old = self.build("old", standalone=False)
        self.install(old)
        web = {"version": "0.1.1", "sha256": digest(b"new zip")}
        self.data["web"] = web
        for name, data in {
            MARKER: (web["sha256"] + "\n").encode("ascii"),
            ENTRY: b"<html>new entry</html>",
            "unreal/dcc-assistant-web-0.1.1.zip": b"new zip",
        }.items():
            path = self.source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
            self.data["files"][name] = digest(data)
        new = self.write_manifest()
        self.assertEqual(self.install(new)["previous"], old)
        self.assertEqual(self.install(new)["action"], "unchanged")
        self.cli("doctor", "--manifest-sha256", new)
        self.cli("doctor", "--manifest-sha256", old, ok=False)
        self.cli("rollback")
        self.cli("doctor", "--manifest-sha256", old)
        self.cli("rollback")
        self.cli("doctor", "--manifest-sha256", new)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_upgrade_keeps_one_previous_and_rollback_swaps_offline(self):
        self.install()
        second = self.build("2")
        self.install(second)
        third = self.build("3")
        self.install(third)
        self.install(third)
        self.assertEqual(self.cli("doctor")["previous"], second)
        self.source.rename(self.root / "offline")
        self.assertEqual(self.cli("rollback")["current"], second)
        self.assertEqual((self.current / "README.md").read_bytes(), b"2")
        self.assertEqual((self.previous / "README.md").read_bytes(), b"3")
        self.assertEqual(self.cli("rollback")["current"], third)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_doctor_can_check_an_independent_pin(self):
        self.install()
        self.cli("doctor", "--manifest-sha256", self.pin)
        self.cli("doctor", "--manifest-sha256", "0" * 64, ok=False)
        self.cli("doctor", "--manifest-sha256", "", ok=False)

    @unittest.skipUnless(os.name == "nt", "Windows volume serial representation")
    def test_receipt_uses_the_same_volume_identity_as_python_37(self):
        self.install()
        raw = (self.prefix / RECEIPT).read_bytes()
        receipt = json.loads(raw)
        info = self.prefix.stat()
        self.assertEqual(receipt["directory"], [info.st_dev & 0xFFFFFFFF, info.st_ino])
        old = self.root / "old"
        self.prefix.rename(old)
        shutil.copytree(str(old), str(self.prefix))
        self.cli("uninstall", ok=False)
        self.assertEqual(snapshot(old), snapshot(self.prefix))

    def test_bad_upgrade_leaves_no_stage_and_preserves_active_files(self):
        self.install()
        before = snapshot(self.prefix)
        second = self.build("2")
        (self.source / "README.md").write_bytes(b"wrong digest")
        self.install(second, ok=False)
        self.assertEqual(snapshot(self.prefix), before)

    def test_busy_or_interrupted_work_is_never_adopted_or_deleted(self):
        self.install()
        work = self.prefix / ".dcc-buddy-transaction"
        work.mkdir()
        (work / "important").write_bytes(b"unknown data")
        before = snapshot(self.prefix)
        self.install(self.build("2"), ok=False)
        for command in ("doctor", "rollback", "uninstall"):
            self.cli(command, ok=False)
        self.assertEqual(snapshot(self.prefix), before)

    def test_edit_during_staging_is_detected_before_the_switch(self):
        self.install()
        pin = self.build("2")
        original = Path.open
        victim = self.current / MODULE

        def edit_during_copy(path, mode="r", *args, **kwargs):
            if mode == "xb" and path.name == "README.md":
                victim.write_bytes(b"user edit")
            return original(path, mode, *args, **kwargs)

        with patch.object(Path, "open", edit_during_copy):
            self.install(pin, ok=False)
        self.assertEqual(victim.read_bytes(), b"user edit")
        self.assertFalse(self.previous.exists())

    @unittest.skipUnless(os.name == "nt", "Windows file sharing semantics")
    def test_locked_or_read_only_files_block_destructive_changes_before_rename(self):
        self.install()
        self.install(self.build("2"))
        third = self.build("3")
        victim = self.previous / MODULE
        before = snapshot(self.prefix)
        with victim.open("rb"):
            self.install(third, ok=False)
            self.assertEqual(snapshot(self.prefix), before)
            self.cli("uninstall", ok=False)
            self.assertEqual(snapshot(self.prefix), before)
        victim.chmod(0o400)
        try:
            self.cli("uninstall", ok=False)
            self.assertEqual(snapshot(self.prefix), before)
        finally:
            victim.chmod(0o600)

    def test_source_authenticity_and_complete_inventory_even_on_repeat(self):
        self.install()
        before = snapshot(self.prefix)
        self.install("0" * 64, ok=False)
        self.install("invalid", ok=False)
        self.manifest.write_bytes(self.manifest.read_bytes() + b"\n")
        self.install(ok=False)
        self.write_manifest()
        for entry in ("extra.py", "python/EXTRA", "__pycache__/hidden.pyc"):
            target = self.source / entry
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(b"unlisted")
            self.install(ok=False)
            target.unlink()
            if target.parent.name == "__pycache__":
                target.parent.rmdir()
        (self.source / SERVICE).write_bytes(b"changed")
        self.install(ok=False)
        (self.source / SERVICE).unlink()
        self.install(ok=False)
        self.assertEqual(snapshot(self.prefix), before)

    def test_invalid_manifest_never_claims_prefix_even_when_pinned(self):
        for data in (
            b"{",
            b"[]",
            b'{"files":[]}',
            b"\xff",
            b'{"files":{},' + self.manifest.read_bytes()[1:],
            b'{"extra":{"k":1,"k":2},' + self.manifest.read_bytes()[1:],
            b'{"extra":NaN,' + self.manifest.read_bytes()[1:],
        ):
            with self.subTest(data=data[:30]):
                self.install(self.write_manifest(data), ok=False)
                self.assertFalse(self.prefix.exists())
        for key in (SERVICE, ENTRY):
            self.build("1")
            del self.data["files"][key]
            (self.source / key).unlink()
            self.install(self.write_manifest(), ok=False)
        self.build("1")
        self.data["service"]["sha256"] = "0" * 64
        self.install(self.write_manifest(), ok=False)
        self.build("1")
        self.data["web"]["sha256"] = "0" * 64
        self.install(self.write_manifest(), ok=False)
        self.build("1")
        self.data["files"][ENTRY] = 42
        self.install(self.write_manifest(), ok=False)
        self.assertFalse(self.prefix.exists())

    def test_manifest_rejects_nonportable_names_before_file_access(self):
        for name in (
            "../outside",
            "/outside",
            r"..\outside",
            r"\\server\share\file",
            "C:/outside",
            "D:outside",
            "a/./b",
            "a//b",
            "stream:ads",
            "a/..",
            "file.",
            "a /b",
            "hidden/.service-sha256",
            CORE + "_native/.Service-Sha256",
            CORE + "_native/.service-sha256/nested",
            CORE + "_web/.service-sha256",
            CORE + "_native/.other",
            "launch/start*.cmd",
            "licenses/\u202efile.txt",
            "launch/file?.txt",
            "NUL.txt",
            "com1.py",
            "Lpt9",
            "file\x00.py",
            "manifest.json",
            "MANIFEST.JSON",
            "Python/file.py",
            "python",
            "README.md/foo",
            "README.MD",
            "python/__pycache__/file.cpython-37.pyc",
        ):
            with self.subTest(name=name):
                self.data["files"][name] = digest(b"x")
                error = self.install(self.write_manifest(), ok=False)
                self.assertIn("path", error.lower())
                del self.data["files"][name]
                self.assertFalse(self.prefix.exists())

    def test_no_adoption_overlap_or_relocation(self):
        self.prefix.mkdir()
        self.install(ok=False)
        (self.prefix / "mine").write_bytes(b"keep me")
        before = snapshot(self.prefix)
        for cmd in ("doctor", "rollback", "uninstall"):
            self.cli(cmd, ok=False)
        self.install(ok=False)
        self.assertEqual(snapshot(self.prefix), before)
        self.install(prefix=self.source / "nested", ok=False)
        self.install(prefix=self.source, ok=False)
        self.install(prefix=self.source / ".." / "other", ok=False)
        self.assertFalse((self.root / "other").exists())
        self.assertFalse((self.source / "nested").exists())
        owned = self.root / "owned"
        self.install(prefix=owned)
        moved = self.root / "moved"
        owned.rename(moved)
        self.cli("uninstall", prefix=moved, ok=False)
        self.assertTrue((moved / "current" / MODULE).is_file())

    def test_new_prefix_cannot_be_nested_inside_an_installation(self):
        self.install()
        before = snapshot(self.prefix)
        for parent in (self.prefix, self.current / "python"):
            with self.subTest(parent=parent):
                self.install(prefix=parent / "nested", ok=False)
                self.assertEqual(snapshot(self.prefix), before)

    @unittest.skipUnless(os.name == "nt", "Windows shared directory locations")
    def test_shared_windows_locations_are_refused(self):
        shared = self.root / "Public"
        shared.mkdir()
        with patch.dict(os.environ, PUBLIC=str(shared)):
            self.install(prefix=shared / "global", ok=False)
        self.assertEqual(list(shared.iterdir()), [])

    def test_changes_in_either_slot_block_all_operations(self):
        self.install()
        second = self.build("2")
        self.install(second)
        for path in (
            self.current / MODULE,
            self.previous / ENTRY,
            self.current / "extra.txt",
            self.prefix / "note.txt",
            self.prefix / RECEIPT,
        ):
            with self.subTest(path=path):
                original = path.read_bytes() if path.is_file() else None
                path.write_bytes(b"user changes")
                before = snapshot(self.prefix)
                for cmd in ("doctor", "rollback", "uninstall"):
                    self.cli(cmd, ok=False)
                self.install(second, ok=False)
                self.assertEqual(snapshot(self.prefix), before)
                if original is None:
                    path.unlink()
                else:
                    path.write_bytes(original)
        (self.previous / MODULE).unlink()
        self.cli("uninstall", ok=False)
        self.assertTrue((self.current / MODULE).exists())

    def test_rewritten_payload_and_matching_manifest_cannot_repin_installation(self):
        self.install()
        (self.current / MODULE).write_bytes(b"tampered")
        self.data["files"][MODULE] = digest(b"tampered")
        (self.current / "manifest.json").write_text(json.dumps(self.data), encoding="utf-8")
        self.cli("doctor", ok=False)
        self.install(self.build("2"), ok=False)
        self.cli("uninstall", ok=False)
        self.assertEqual((self.current / MODULE).read_bytes(), b"tampered")

    def test_pycache_is_never_copied_or_reactivated(self):
        py_compile.compile(str(self.source / MODULE), doraise=True)
        self.install()
        self.assertFalse((self.current / MODULE).with_name("__pycache__").exists())
        cached = Path(py_compile.compile(str(self.current / MODULE), doraise=True))
        self.assertEqual(self.cli("doctor")["cache_files"], 1)
        self.assertTrue(cached.exists())
        self.install(self.build("2"))
        self.cli("rollback")
        self.assertFalse(cached.exists())
        py_compile.compile(str(self.current / MODULE), doraise=True)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_cache_is_not_an_escape_hatch_for_unmanaged_files(self):
        self.install()
        cache = (self.current / MODULE).with_name("__pycache__")
        cache.mkdir()
        for name in (
            "user.py",
            "saved.pyc",
            "unknown.cpython-37.pyc",
            "__init__.cpython-37.pyc",
            "notes",
        ):
            with self.subTest(name=name):
                item = cache / name
                item.write_bytes(b"user data")
                self.cli("uninstall", ok=False)
                self.assertTrue(item.exists())
                item.unlink()
        (cache / "folder").mkdir()
        self.cli("uninstall", ok=False)

    def test_optimized_and_hash_based_caches_are_disposable(self):
        self.install()
        for opt in (1, 2):
            py_compile.compile(
                str(self.current / MODULE),
                doraise=True,
                optimize=opt,
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
            )
        self.assertEqual(self.cli("doctor")["cache_files"], 2)
        self.cli("uninstall")
        self.assertFalse(self.prefix.exists())

    def test_hard_links_are_not_managed_files(self):
        outside = self.root / "outside"
        os.link(str(self.source / MODULE), str(outside))
        self.install(ok=False)
        outside.unlink()
        self.install()
        os.link(str(self.current / MODULE), str(outside))
        self.cli("uninstall", ok=False)
        self.assertTrue(outside.exists())

    def test_symbolic_links_are_rejected_even_for_expected_bytes(self):
        live = self.source / SERVICE
        outside = self.root / "real-file"
        live.rename(outside)
        try:
            live.symlink_to(outside)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("This Windows account cannot create file symlinks")
            raise
        self.install(ok=False)
        self.assertFalse(self.prefix.exists())
        live.unlink()
        outside.rename(live)
        self.install()
        receipt = self.prefix / RECEIPT
        receipt.rename(outside)
        receipt.symlink_to(outside)
        self.cli("uninstall", ok=False)
        self.assertTrue(outside.is_file())

    def test_redirected_paths_are_rejected_before_install_or_removal(self):
        outside = self.root / "outside"
        outside.mkdir()
        link = self.root / "redirect"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside), str(link))
            self.addCleanup(os.rmdir, str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
            self.addCleanup(link.unlink)
        self.install(prefix=link / "child", ok=False)
        self.assertEqual(list(outside.iterdir()), [])
        self.install()
        web = (self.current / ENTRY).parent
        for item in web.iterdir():
            item.rename(outside / item.name)
        web.rmdir()
        link.rename(web)
        try:
            self.cli("doctor", ok=False)
            self.cli("uninstall", ok=False)
            self.assertTrue((outside / "index.html").exists())
        finally:
            web.rename(link)

    def test_commit_failure_restores_both_slots_and_receipt(self):
        self.install()
        self.install(self.build("2"))
        before = snapshot(self.prefix)
        third = self.build("3")
        with patch.object(os, "replace", side_effect=PermissionError("locked receipt")):
            self.assertIn("locked receipt", self.install(third, ok=False))
            self.assertEqual(snapshot(self.prefix), before)
            self.assertIn("locked receipt", self.cli("rollback", ok=False))
            self.assertEqual(snapshot(self.prefix), before)
        self.install(third)
        self.assertEqual(self.cli("doctor")["current"], third)

    def test_elevated_shared_locations_are_refused(self):
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root / "another")), patch.object(
            installer, "_is_admin", return_value=True
        ), redirect_stderr(io.StringIO()) as err:
            code = installer.main(
                [
                    "install",
                    "--source",
                    str(self.source),
                    "--manifest-sha256",
                    self.pin,
                    "--prefix",
                    str(self.prefix),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("administrator", err.getvalue())
        self.assertFalse(self.prefix.exists())

    @unittest.skipUnless(os.name == "nt", "Windows local user deployment")
    def test_existing_elevated_studio_shell_can_use_its_local_profile(self):
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root)), patch.object(
            installer, "_is_admin", return_value=True
        ), redirect_stdout(io.StringIO()):
            self.assertEqual(
                installer.main(
                    [
                        "install",
                        "--prefix",
                        str(self.prefix),
                        "--source",
                        str(self.source),
                        "--manifest-sha256",
                        self.pin,
                    ]
                ),
                0,
            )
            self.assertEqual(installer.main(["doctor", "--prefix", str(self.prefix)]), 0)
            self.assertEqual(installer.main(["uninstall", "--prefix", str(self.prefix)]), 0)
        self.assertFalse(self.prefix.exists())

    def test_standalone_script_does_not_import_nearby_or_payload_code(self):
        script = self.root / "installer.py"
        shutil.copyfile(str(SCRIPT), str(script))
        for folder in (self.root, self.source):
            (folder / "argparse.py").write_bytes(b"raise RuntimeError('untrusted import')")
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            cwd=str(self.source),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(os.environ, PYTHONPATH=str(self.source)),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"DCC Buddy", result.stdout)


if __name__ == "__main__":
    unittest.main()
