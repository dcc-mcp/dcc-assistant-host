"""Offline checks for the committed Desktop preview and embedded CueMesh."""

import io
import json
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_workspace as builder  # noqa: E402


class DesktopPinTests(unittest.TestCase):
    def setUp(self):
        locks = json.loads(builder.LOCK.read_bytes())
        self.native = locks["native"]
        self.web = locks["web_variants"]["0.1.6"]["web"]
        self.source = Path("desktop")
        data = io.BytesIO()
        files = {"host.js": b"host", "assets/app.css": b"css"}
        with zipfile.ZipFile(data, "w") as package:
            package.writestr("index.html", b"private")
            for name, value in files.items():
                package.writestr(name, value)
        self.data = data.getvalue()
        digest = builder.build_kit.digest
        self.release = builder.build_kit.bundle.Release("0.1.6", digest(self.data))
        self.web["sha256"] = self.release.sha256
        self.record = {
            "schema": "dcc-mcp/assistant-build-pin/v1",
            "upstream_repository": self.web["repo"],
            "upstream_commit": self.web["revision"],
            "upstream_ci_run": self.web["ci_run"],
            "version": self.release.version,
            "archive": self.release.filename,
            "sha256": self.release.sha256,
        }
        self.inventory = {
            "assets": {name: digest(value) for name, value in files.items()},
            "css": "assets/app.css",
            "bytes": len(self.data),
            "entries": 3,
            "sha256": self.release.sha256,
        }
        cue = self.native["cuemesh"]["revision"]
        self.cargo = f'source = "git+https://github.com/dcc-mcp/cuemesh.git?rev={cue}#{cue}"'

    def verify(self):
        def read(command, cwd, capture):
            self.assertEqual(command[:3], ["git", "cat-file", "blob"])
            self.assertEqual(cwd, self.source)
            self.assertTrue(capture)
            rev, path = command[3].split(":", 1)
            self.assertEqual(rev, self.native["desktop"]["revision"])
            return {
                "docs/assistant-build-pin.json": json.dumps(self.record),
                "src-tauri/src/embedded_assistant/preview-current.json": json.dumps(self.inventory),
                "src-tauri/Cargo.lock": self.cargo,
            }[path]

        with patch.object(builder, "_run", side_effect=read):
            return builder._verify_desktop_source(
                self.source, self.native, self.web, self.release, self.data
            )

    def test_matches_public_assets_and_exact_committed_sources(self):
        self.assertEqual(
            self.verify(),
            {
                "revision": self.native["desktop"]["revision"],
                "cuemesh_revision": self.native["cuemesh"]["revision"],
                "public_assets": 2,
            },
        )

    def test_rejects_unrelated_runs_or_same_version_replacements(self):
        for field in self.record:
            with self.subTest(field=field), patch.dict(self.record, {field: "other"}):
                with self.assertRaisesRegex(ValueError, "Desktop build pin"):
                    self.verify()

    def test_reviewed_kit_requires_the_exact_pull_request_build(self):
        self.web["review_run"] = self.web.pop("ci_run")
        self.web["review_merge"] = "a" * 40
        with self.assertRaisesRegex(ValueError, "Desktop build pin"):
            self.verify()
        self.record.update(upstream_event="pull_request", upstream_merge_commit="a" * 40)
        self.assertEqual(self.verify()["public_assets"], 2)
        for field, value in (("upstream_event", "push"), ("upstream_merge_commit", "b" * 40)):
            with patch.dict(self.record, {field: value}):
                with self.assertRaisesRegex(ValueError, "Desktop build pin"):
                    self.verify()
        self.web["ci_run"] = "23"
        with self.assertRaisesRegex(ValueError, "Invalid web CI source"):
            self.verify()

    def test_review_download_uses_the_merge_name_but_checks_the_original_head(self):
        self.web["review_run"] = self.web.pop("ci_run")
        self.web["review_merge"] = "a" * 40
        run = {
            "head_repository": {"full_name": self.web["repo"]},
            "head_sha": self.web["revision"],
            "head_branch": "topic",
            "path": ".github/workflows/verify.yml",
            "event": "pull_request",
            "conclusion": "success",
        }
        with patch.object(builder, "_run", return_value=json.dumps(run)) as request:
            builder._ci_archive(self.web, self.release, Path("scratch"))
            self.assertIn("dcc-assistant-web-" + "a" * 40, request.call_args[0][0])
        for field, value in (
            ("head_sha", "a" * 40),
            ("event", "push"),
            ("conclusion", "failure"),
            ("head_repository", {"full_name": "other/dcc-assistant"}),
        ):
            with patch.object(
                builder, "_run", return_value=json.dumps({**run, field: value})
            ) as request:
                with self.assertRaisesRegex(ValueError, "reviewed pull request"):
                    builder._ci_archive(self.web, self.release, Path("scratch"))
                request.assert_called_once()

    def test_rejects_changed_missing_and_extra_public_assets(self):
        assets = self.inventory["assets"]
        for value in ({}, {**assets, "host.js": "0" * 64}, {**assets, "index.html": "1" * 64}):
            with self.subTest(assets=value), patch.dict(self.inventory, assets=value):
                with self.assertRaisesRegex(ValueError, "public asset inventory"):
                    self.verify()
        for field in ("css", "bytes", "entries", "sha256"):
            with self.subTest(field=field), patch.dict(self.inventory, {field: None}):
                with self.assertRaisesRegex(ValueError, "public asset inventory"):
                    self.verify()

    def test_rejects_missing_or_mixed_cuemesh_revisions(self):
        source = self.cargo
        other = source.replace(self.native["cuemesh"]["revision"], "a" * 40)
        for value in ("", other, source + "\n" + other):
            with self.subTest(cargo=value), patch.object(self, "cargo", value):
                with self.assertRaisesRegex(ValueError, "CueMesh"):
                    self.verify()
