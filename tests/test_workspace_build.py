"""Build contract for an offline deployment without developer checkout state."""

import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_workspace as builder  # noqa: E402

WEB_REVISION = "73429b9cdfff7d90fe6f62c9f792bf4c0c8d7d01"
WEB_SHA256 = "1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f"
UNREAL_REVISION = "a4a6c30a22762a831f442b33f6d9aa29ba106073"


class WorkspaceBuildTests(unittest.TestCase):
    def test_integration_lock_matches_the_complete_supported_host_list(self):
        data = json.loads(builder.LOCK.read_text(encoding="utf-8"))
        self.assertEqual(set(data["packages"]), set(builder.selections([], False)))
        self.assertEqual(data["web"]["sha256"], builder.build_kit.bundle.PIN.sha256)
        candidate = data["web_variants"]["0.1.1"]
        for entry in [
            data["web"],
            *data["packages"].values(),
            *data["native"].values(),
            candidate["web"],
            *candidate["packages"].values(),
        ]:
            repo, revision = builder._identity(entry)
            self.assertEqual(len(revision), 40)
            self.assertTrue(repo.startswith(("dcc-mcp/", "try-auroraview/")))

    def test_web_version_selects_matching_sources_without_changing_baseline(self):
        locks = json.loads(builder.LOCK.read_bytes())
        default = builder.build_kit.bundle.PIN
        self.assertEqual(default.version, "0.1.0")
        self.assertEqual(
            default.sha256, "11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2"
        )
        web, release, packages = builder._locked_inputs(locks, None, "0.1.1", None)
        self.assertEqual(
            web, {"repo": "dcc-mcp/dcc-assistant", "revision": WEB_REVISION, "sha256": WEB_SHA256}
        )
        self.assertEqual(release, builder.build_kit.bundle.Release("0.1.1", WEB_SHA256))
        self.assertEqual(
            packages["unreal-assistant"],
            {
                "repo": "dcc-mcp/unreal-assistant",
                "revision": UNREAL_REVISION,
            },
        )
        changed = {name for name, value in packages.items() if value != locks["packages"][name]}
        self.assertEqual(changed, {"unreal-assistant"})
        base, pin, original = builder._locked_inputs(locks, None, "0.1.0", None)
        self.assertEqual(pin, default)
        self.assertEqual(base["revision"], "4ffb0219b993012e86cd180c9955167a1ae3ffde")
        self.assertEqual(
            original["unreal-assistant"]["revision"], "bc212a8543fd9f4ab2f189ef89120038a17b0ed2"
        )
        self.assertEqual(locks, json.loads(builder.LOCK.read_bytes()))
        self.assertIs(builder.build_kit.bundle.PIN, default)

    def test_default_kit_uses_the_reviewed_transfer_build_with_matching_host_packages(self):
        locks = json.loads(builder.LOCK.read_bytes())
        web, release, packages = builder._locked_inputs(locks, None, None, None)
        self.assertEqual(release, builder.build_kit.motion_archive.CURRENT)
        self.assertEqual(web["review_run"], "52616934169")
        self.assertEqual(web["review_merge"], "cc46d01750b7b80f6efe3b2d9a30de29dee1f5d4")
        self.assertNotIn("ci_run", web)
        self.assertEqual(web["revision"], "ed455f5122b34e882160a9a89942da3c117eb083")
        self.assertEqual(set(packages), set(locks["web_variants"][release.version]["packages"]))
        for name, record in packages.items():
            self.assertEqual(builder._identity(record)[0], locks["packages"][name]["repo"])
            self.assertTrue(record["version"])
        self.assertEqual(packages["auroraview-3dsmax"]["version"], "0.1.2")
        for version, variant in locks["web_variants"].items():
            web_record = variant["web"]
            if "review_run" in web_record or "ci_run" in web_record:
                with self.subTest(version=version):
                    builder._ci_source(web_record)
        baseline = Path(builder.build_kit.bundle.PIN.filename)
        self.assertEqual(builder._locked_inputs(locks, baseline, None, None)[1].version, "0.1.0")

    def test_prior_authorized_releases_remain_selectable(self):
        locks = json.loads(builder.LOCK.read_bytes())
        motion = builder.build_kit.motion_archive
        for release in (
            builder.build_kit.bundle.PIN,
            motion.STREAM,
            motion.WORKSPACE,
            motion.UNIFIED,
            motion.LINKED,
            motion.FOCUS,
            motion.WORKBENCH,
            motion.RECONNECT,
            motion.LINKS,
        ):
            with self.subTest(version=release.version):
                web, selected, _ = builder._locked_inputs(
                    locks, Path(release.filename), release.version, release.sha256
                )
                self.assertEqual(selected, release)
                self.assertEqual(web["sha256"], release.sha256)
        with self.assertRaisesRegex(ValueError, "locked web SHA-256"):
            builder._locked_inputs(
                locks,
                Path(motion.LINKED.filename),
                "0.1.6",
                "95dbde75099682510d2cd11c6620d0e7527b91401cb42843efcd708fbd710f6a",
            )

    def test_locked_adapter_version_is_checked_after_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = "auroraview-3dsmax"
            folder = root / "wheels" / name
            folder.mkdir(parents=True)
            path = folder / "adapter.whl"
            path.write_bytes(b"mock")
            with patch.object(builder, "_run"), patch.object(
                builder.build_kit, "_wheel", return_value=(name, "0.1.3", {})
            ):
                with self.assertRaisesRegex(ValueError, "Locked auroraview-3dsmax version"):
                    builder._wheel(root, root, name, "0.1.2")
                self.assertEqual(builder._wheel(root, root, name, "0.1.3"), path)

    def test_download_requires_a_matching_successful_main_push_and_locked_bytes(self):
        web, release, _ = builder._locked_inputs(
            json.loads(builder.LOCK.read_bytes()), None, "0.1.6", None
        )
        run = {
            "head_repository": {"full_name": web["repo"]},
            "head_sha": web["revision"],
            "head_branch": "main",
            "path": ".github/workflows/verify.yml",
            "event": "push",
            "conclusion": "success",
        }
        for key, value in (
            ("event", "pull_request"),
            ("conclusion", "failure"),
            ("head_sha", "a" * 40),
            ("path", "other.yml"),
            ("head_branch", "other"),
            ("head_repository", {"full_name": "other/dcc-assistant"}),
            ("head_repository", None),
        ):
            with self.subTest(key=key), patch.object(
                builder, "_run", return_value=json.dumps({**run, key: value})
            ) as request:
                with self.assertRaisesRegex(ValueError, "locked main"):
                    builder._ci_archive(web, release, Path("scratch"))
                request.assert_called_once()

        def download(args, capture=False):
            if capture:
                return json.dumps(run)
            self.assertEqual(args[3], web["ci_run"])
            self.assertEqual(args[7], "dcc-assistant-web-" + web["revision"])
            destination = Path(args[-1])
            destination.mkdir()
            (destination / release.filename).write_bytes(b"wrong same-version build")

        with tempfile.TemporaryDirectory() as temp, patch.object(
            builder, "_run", side_effect=download
        ), patch.object(builder, "_wheel") as build:
            with self.assertRaisesRegex(ValueError, "archive SHA-256"):
                builder.assemble(Path(temp) / "out.zip", fetch=True, web_version="0.1.6")
            build.assert_not_called()

    def test_candidate_requires_reviewed_web_and_unreal_records(self):
        for change in ("missing_unreal", "other_host", "branch", "wrong_repo", "baseline_sha"):
            locks = json.loads(builder.LOCK.read_bytes())
            candidate = locks["web_variants"]["0.1.1"]
            if change == "missing_unreal":
                candidate["packages"].clear()
            elif change == "other_host":
                candidate["packages"]["unreal-assistant"] = locks["packages"]["maya-assistant"]
            elif change == "branch":
                candidate["web"]["revision"] = "main"
            elif change == "wrong_repo":
                candidate["web"]["repo"] = "dcc-mcp/other"
            else:
                candidate["web"]["sha256"] = locks["web"]["sha256"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                builder._locked_inputs(locks, None, "0.1.1", None)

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
            baseline = Path(tmp) / builder.build_kit.bundle.PIN.filename
            for path in (candidate, baseline):
                with zipfile.ZipFile(path, "x") as archive:
                    archive.writestr("index.html", b"substituted")
                other_sha = builder.build_kit.digest(path.read_bytes())
                with self.assertRaisesRegex(ValueError, "locked web SHA-256"):
                    builder.assemble(dest, archive=path, web_sha256=other_sha, fetch=True)
                with self.assertRaisesRegex(ValueError, "archive SHA-256"):
                    builder.assemble(dest, archive=path, fetch=True)
            with self.assertRaisesRegex(ValueError, "archive SHA-256"):
                builder.assemble(dest, archive=candidate, web_sha256=WEB_SHA256)
            for path, version in ((candidate, "0.1.0"), (baseline, "0.1.1")):
                with self.assertRaisesRegex(ValueError, "web-version"):
                    builder.assemble(dest, archive=path, web_version=version, fetch=True)
            with self.assertRaisesRegex(ValueError, "explicit --archive"):
                builder.assemble(dest, web_sha256="1" * 64, fetch=True)
            with self.assertRaisesRegex(ValueError, "No locked"):
                builder.assemble(dest, web_version="0.1.2", fetch=True)
            with self.assertRaisesRegex(ValueError, "Unsupported web archive"):
                builder.assemble(dest, archive=Path(tmp) / "renamed.zip", fetch=True)
            self.assertFalse(dest.exists())
            dest.write_bytes(b"owned")
            with self.assertRaises(FileExistsError):
                builder.assemble(dest, fetch=True)
            self.assertEqual(dest.read_bytes(), b"owned")
            run.assert_not_called()

    def test_fetch_cli_builds_candidate_without_a_local_archive_or_user_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            filename = "dcc-assistant-web-0.1.1.zip"
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as pack:
                for name in (
                    "index.html",
                    "host.js",
                    "LICENSE",
                    "NOTICE",
                    "legal/THIRD-PARTY-NOTICES.txt",
                ):
                    pack.writestr(name, b"fixture")
            digest = builder.build_kit.digest(archive.getvalue())
            locks = json.loads(builder.LOCK.read_bytes())
            locks["web_variants"]["0.1.1"]["web"]["sha256"] = digest
            lock = root / "integration-lock.json"
            lock.write_text(json.dumps(locks), encoding="utf-8")
            output = root / "kit.zip"
            argv = [
                "build_workspace.py",
                "--web-version",
                "0.1.1",
                "--fetch",
                "--host",
                "unreal",
                "--output",
                str(output),
            ]

            def export(record, scratch, roots, fetch):
                self.assertTrue(fetch)
                self.assertEqual(roots, [])
                source = scratch / record["repo"].split("/")[1]
                source.mkdir()
                if record["revision"] == WEB_REVISION:
                    (source / "package.json").write_text(
                        '{"name":"@dcc-mcp/dcc-assistant","version":"0.1.1"}', encoding="utf-8"
                    )
                return source

            def run(args, cwd=None, capture=False):
                if capture:
                    self.assertEqual(args[-1], "--version")
                    return "v24.11.1"
                if args[-1] == "scripts/archive.mjs":
                    (cwd / "artifacts").mkdir()
                    (cwd / "artifacts" / filename).write_bytes(archive.getvalue())

            with ExitStack() as stack:
                stack.enter_context(patch.object(builder, "LOCK", lock))
                stack.enter_context(patch.object(sys, "argv", argv))
                sources = stack.enter_context(patch.object(builder, "_source", side_effect=export))
                stack.enter_context(patch.object(builder.shutil, "which", side_effect=str))
                stack.enter_context(patch.object(builder, "_run", side_effect=run))
                stack.enter_context(patch.object(builder, "_wheel"))
                build = stack.enter_context(
                    patch.object(builder.build_kit, "build", return_value={})
                )
                stack.enter_context(redirect_stdout(io.StringIO()))
                builder.main()
            self.assertEqual(
                [item[0][0]["revision"] for item in sources.call_args_list],
                [WEB_REVISION, UNREAL_REVISION],
            )
            self.assertEqual(build.call_args[0][1].name, filename)
            self.assertEqual(build.call_args[1]["web_sha256"], digest)

    def test_rebuilt_archive_must_match_before_host_fetch_or_wheel_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "dcc-assistant-web-0.1.1.zip"
            with zipfile.ZipFile(archive, "w") as pack:
                pack.writestr("index.html", b"different build")
            with patch.object(builder, "_source") as export, patch.object(
                builder, "_web", return_value=archive
            ), patch.object(builder, "_wheel") as wheel:
                with self.assertRaisesRegex(ValueError, "archive SHA-256"):
                    builder.assemble(root / "out.zip", fetch=True, web_version="0.1.1")
            export.assert_called_once()
            self.assertEqual(export.call_args[0][0]["revision"], WEB_REVISION)
            wheel.assert_not_called()
            self.assertFalse((root / "out.zip").exists())

    def test_archive_only_infers_candidate_and_matching_digest_is_an_assertion(self):
        locks = json.loads(builder.LOCK.read_bytes())
        archive = Path("dcc-assistant-web-0.1.1.zip")
        for assertion in (None, WEB_SHA256, WEB_SHA256.upper()):
            web, release, packages = builder._locked_inputs(locks, archive, None, assertion)
            self.assertEqual(web["revision"], WEB_REVISION)
            self.assertEqual(release.sha256, WEB_SHA256)
            self.assertEqual(packages["unreal-assistant"]["revision"], UNREAL_REVISION)

    def test_wrong_web_source_version_is_rejected_before_npm(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(builder, "_run") as run:
            source = Path(tmp)
            (source / "package.json").write_text(
                '{"name":"@dcc-mcp/dcc-assistant","version":"0.1.0"}', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "Web source"):
                builder._web(source, builder.build_kit.bundle.Release("0.1.1", WEB_SHA256))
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
