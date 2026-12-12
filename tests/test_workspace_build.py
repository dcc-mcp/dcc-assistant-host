"""Build contract for an offline deployment without developer checkout state."""

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_workspace as builder  # noqa: E402


class WorkspaceBuildTests(unittest.TestCase):
    def test_integration_lock_matches_the_complete_supported_host_list(self):
        data = json.loads(builder.LOCK.read_text(encoding="utf-8"))
        self.assertEqual(set(data["packages"]), set(builder.selections([], False)))
        self.assertEqual(data["web"]["sha256"], builder.build_kit.bundle.PIN.sha256)
        for entry in [data["web"], *data["packages"].values(), *data["native"].values()]:
            repo, revision = builder._identity(entry)
            self.assertEqual(len(revision), 40)
            self.assertTrue(repo.startswith(("dcc-mcp/", "try-auroraview/")))

    def test_minimal_build_selects_the_requested_host_once(self):
        self.assertEqual(
            list(builder.selections(["maya", "maya"], False)), ["maya-assistant", "auroraview-maya"]
        )
        self.assertEqual(list(builder.selections(["3dsmax"], True)), ["3dsmax-assistant"])
        self.assertEqual(list(builder.selections(["unreal"], False)), ["unreal-assistant"])
        with self.assertRaises(ValueError):
            list(builder.selections(["unknown"], False))

    def test_unknown_remotes_or_unpinned_branches_cannot_be_fetched(self):
        with patch.object(builder, "_run") as run:
            for repository, ref in (
                ("other/project", "a" * 40),
                ("dcc-mcp/../../escape", "a" * 40),
                ("dcc-mcp/dcc-assistant", "main"),
                ("dcc-mcp/dcc-assistant", "a" * 8),
            ):
                with self.assertRaises(ValueError):
                    builder._repository({"repo": repository, "revision": ref}, Path("."), [], True)
            run.assert_not_called()

    def test_no_fetch_or_build_before_valid_input_selection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(builder, "_run") as run:
            dest = Path(tmp) / "release.zip"
            with self.assertRaises(ValueError):
                builder.assemble(dest)
            candidate = Path(tmp) / "dcc-assistant-web-0.1.1.zip"
            with self.assertRaisesRegex(ValueError, "web-sha256"):
                builder.assemble(dest, archive=candidate, fetch=True)
            with self.assertRaisesRegex(ValueError, "explicit --archive"):
                builder.assemble(dest, web_sha256="1" * 64, fetch=True)
            with self.assertRaisesRegex(ValueError, "default web"):
                builder.assemble(
                    dest,
                    archive=Path(tmp) / builder.build_kit.bundle.PIN.filename,
                    web_sha256="1" * 64,
                )
            dest.write_bytes(b"owned")
            with self.assertRaises(FileExistsError):
                builder.assemble(dest, fetch=True)
            self.assertEqual(dest.read_bytes(), b"owned")
            run.assert_not_called()

    def test_local_export_uses_commit_and_forces_lf_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            record = {"repo": "dcc-mcp/fixture", "revision": "f" * 40}

            def export(command, cwd):
                self.assertEqual(cwd, repo)
                self.assertTrue({"core.autocrlf=false", "core.eol=lf"}.issubset(command))
                self.assertEqual(command[-1], record["revision"])
                with zipfile.ZipFile(command[command.index("-o") + 1], "x") as archive:
                    archive.writestr("test.txt", b"committed\n")

            with patch.object(builder, "_repository", return_value=repo), patch.object(
                builder, "_run", side_effect=export
            ):
                output = builder._source(record, root, [], False)
                self.assertEqual((output / "test.txt").read_bytes(), b"committed\n")
