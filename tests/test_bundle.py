import hashlib
import io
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

import stage_web  # noqa: E402

from dcc_assistant_host import bundle  # noqa: E402


class TestPack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "dcc-assistant-web-0.1.0.zip"
        self.out = self.root / "_web"

    def create_pack(self, names=("index.html", "assets/main.js")):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as pack:
            for name in names:
                pack.writestr(name, b"fixture")
        data = buf.getvalue()
        self.archive.write_bytes(data)
        return bundle.Release("0.1.0", hashlib.sha256(data).hexdigest())

    def test_reviewed_pack_is_staged_and_resolved(self):
        pin = self.create_pack()
        stage_web.stage(self.archive, self.out, pin)
        with zipfile.ZipFile(self.archive) as pack:
            assets = {k: hashlib.sha256(pack.read(k)).hexdigest() for k in pack.namelist()}
        with patch.object(bundle, "_ASSETS", assets), patch.object(
            bundle, "PIN", pin
        ), patch.object(bundle, "__file__", self.root / "bundle.py"):
            # packaged_entry() resolves __file__, so the expected path must be
            # resolved too: Windows runners hand back 8.3 short temp paths.
            self.assertEqual(bundle.packaged_entry(), (self.out / "index.html").resolve())
            (self.out / "assets/main.js").write_bytes(b"changed")
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_entry()
            (self.out / "assets/main.js").write_bytes(b"fixture")
            (self.out / ".release-sha256").write_text("mismatch")
            with self.assertRaises(bundle.NotReady):
                bundle.packaged_entry()
        with self.assertRaisesRegex(ValueError, "already exists"):
            stage_web.stage(self.archive, self.out, pin)

    def test_missing_pin_is_not_an_install_or_network_request(self):
        with patch.object(bundle, "PIN", None), self.assertRaises(bundle.NotReady):
            bundle.packaged_entry()
        with self.assertRaisesRegex(ValueError, "No reviewed"):
            stage_web.stage(self.archive, self.out, None)

    def test_digest_and_canonical_name_are_mandatory(self):
        pin = self.create_pack()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            stage_web.stage(self.archive, self.out, pin._replace(sha256="0" * 64))
        with self.assertRaisesRegex(ValueError, "name"):
            stage_web.stage(self.archive, self.out, pin._replace(version="0.1.1"))
        self.assertFalse(self.out.exists())

    def test_invalid_pack_does_not_partially_stage(self):
        link = zipfile.ZipInfo("assets/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for names in (
            ("sub/index.html",),
            ("index.html", "../escaped"),
            ("index.html", "assets//item"),
            ("index.html", "s:stream"),
            ("index.html", "con.txt"),
            ("index.html", "Index.HTML"),
            ("index.html", link),
            ("index.html", ".release-sha256"),
        ):
            with self.subTest(names=names):
                pin = self.create_pack(names)
                with self.assertRaises(ValueError):
                    stage_web.stage(self.archive, self.out, pin)
                self.assertFalse(self.out.exists())
                self.assertFalse((self.root / "escaped").exists())

    def test_size_limits_apply_before_writing(self):
        pin = self.create_pack()
        with patch.object(stage_web, "MAX_FILES", 1), self.assertRaisesRegex(ValueError, "limit"):
            stage_web.stage(self.archive, self.out, pin)
        self.assertFalse(self.out.exists())
