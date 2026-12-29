"""Reproduce a DCC Buddy preview from immutable source revisions in a fresh directory."""

import argparse
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_kit  # noqa: E402
import stage_web  # noqa: E402

LOCK = ROOT / "integration-lock.json"
KNOWN_HOSTS = sorted(item[0] for item in build_kit.HOSTS.values())


def _run(args, cwd=None, capture=False, timeout=300):
    env = dict(
        os.environ,
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_LAZY_FETCH="1",
        UV_LINK_MODE="copy",
        SOURCE_DATE_EPOCH="1704067200",
        PYTHONDONTWRITEBYTECODE="1",
    )
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    result = subprocess.run(
        [os.fspath(value) for value in args],
        cwd=cwd,
        env=env,
        check=True,
        timeout=timeout,
        stdout=subprocess.PIPE if capture else sys.stderr,
        stdin=subprocess.DEVNULL,
    )
    return result.stdout.decode("utf-8").strip() if capture else None


def _identity(record):
    repo, revision = record["repo"], record["revision"]
    if not re.fullmatch(r"(?:dcc-mcp|try-auroraview)/[a-z0-9][a-z0-9-]+", repo) or not re.fullmatch(
        "[0-9a-f]{40}", revision
    ):
        raise ValueError("Expected a reviewed public repository and complete commit ID")
    return repo, revision


def _repository(record, scratch, roots, fetch):
    repo, revision = _identity(record)
    name = repo.split("/")[1]
    for root in roots:
        candidate = root / name
        if not (candidate / ".git").exists():
            continue
        try:
            found = _run(
                ["git", "rev-parse", "--verify", revision + "^{commit}"],
                cwd=candidate,
                capture=True,
            )
        except subprocess.CalledProcessError:
            continue
        if found == revision:
            return candidate
    if not fetch:
        raise ValueError(
            f"Missing {repo} at {revision}. Supply its local clone or opt into --fetch."
        )
    bare = scratch / (name + ".git")
    _run(["git", "init", "--bare", "--quiet", bare])
    _run(
        [
            "git",
            "fetch",
            "--no-auto-maintenance",
            "--quiet",
            "--no-tags",
            "--depth=1",
            "https://github.com/" + repo + ".git",
            revision,
        ],
        cwd=bare,
    )
    if _run(["git", "rev-parse", "FETCH_HEAD^{commit}"], cwd=bare, capture=True) != revision:
        raise ValueError("Fetched revision differs from the integration lock")
    return bare


def _source(record, scratch, roots, fetch):
    """Export committed files only. Local uncommitted changes never enter a kit."""
    repo, revision = _identity(record)
    checkout = _repository(record, scratch, roots, fetch)
    path = scratch / repo.split("/")[1]
    path.mkdir()
    archive = path.with_suffix(".zip")
    _run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "archive",
            "--format=zip",
            "-o",
            archive,
            revision,
        ],
        cwd=checkout,
    )
    with zipfile.ZipFile(archive) as tree:
        for item in tree.infolist():
            parts = item.filename.rstrip("/").split("/")
            if any(
                part in ("", ".", "..") or ":" in part or "\\" in part for part in parts
            ) or stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError("Unexpected source tree path")
        tree.extractall(path)
    return path


def _wheel(source, scratch, name, version=None):
    destination = scratch / "wheels" / name
    _run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "build",
            "--wheel",
            "--no-isolation",
            "--outdir",
            destination,
            source,
        ]
    )
    (wheel,) = destination.glob("*.whl")
    dist, actual, _ = build_kit._wheel(build_kit.read(wheel, build_kit.MAX_WHEEL))
    if dist != name:
        raise ValueError("Build produced a different distribution")
    if version is not None and version != actual:
        raise ValueError(f"Locked {name} version {version} differs from built wheel {actual}")
    return wheel


def _sdk_source(scratch):
    destination = scratch / build_kit.SDK
    destination.mkdir()
    for name in ("LICENSE", "NOTICE", "pyproject.toml", "README.md"):
        shutil.copyfile(ROOT / name, destination / name)
    # Exclude locally staged web files and any unreviewed native artifacts.
    module = Path("src/dcc_assistant_host")
    (destination / module).mkdir(parents=True)
    for file in (ROOT / module).glob("*.py"):
        shutil.copyfile(file, destination / module / file.name)
    return destination


def _web(source, release):
    package = json.loads((source / "package.json").read_text(encoding="utf-8"))
    if package.get("name") != "@dcc-mcp/dcc-assistant" or package.get("version") != release.version:
        raise ValueError("Web source does not match the locked release")
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise ValueError("Install Node 24.11.1 with npm or provide the reviewed --archive")
    if _run([node, "--version"], capture=True) != "v24.11.1":
        raise ValueError("Use Node 24.11.1 for a reproducible web build")
    local_npm = Path(node).parent / "node_modules/npm/bin/npm-cli.js"
    npm_command = [node, local_npm] if local_npm.is_file() else [npm]
    _run(
        [
            *npm_command,
            "ci",
            "--ignore-scripts",
            "--no-fund",
            "--no-audit",
            "--registry=https://registry.npmjs.org",
        ],
        cwd=source,
    )
    _run([node, "node_modules/typescript/bin/tsc", "--outDir", ".test-build"], cwd=source)
    _run(
        [
            node,
            "--test",
            *sorted(str(p.relative_to(source)) for p in (source / "tests").glob("*.test.mjs")),
        ],
        cwd=source,
    )
    _run([node, "node_modules/vite/bin/vite.js", "build"], cwd=source)
    for step in ("notices", "archive"):
        _run([node, "scripts/" + step + ".mjs"], cwd=source)
    return source / "artifacts" / release.filename


def _ci_source(web):
    """Distinguish a published main build from an explicitly reviewed merge artifact."""
    reviewed = "review_run" in web or "review_merge" in web
    run_id = web.get("review_run" if reviewed else "ci_run")
    if (
        web.get("repo") != "dcc-mcp/dcc-assistant"
        or not isinstance(run_id, str)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
        or (
            reviewed
            and (
                "ci_run" in web
                or not isinstance(web.get("review_merge"), str)
                or not re.fullmatch(r"[0-9a-f]{40}", web["review_merge"])
            )
        )
    ):
        raise ValueError("Invalid web CI source")
    return run_id, web.get("review_merge")


def _ci_archive(web, release, scratch):
    """Download only the locked workflow output. The caller verifies the archive digest."""
    repo, revision = _identity(web)
    run_id, merge = _ci_source(web)
    run = json.loads(_run(["gh", "api", f"repos/{repo}/actions/runs/{run_id}"], capture=True))
    if (
        not isinstance(run, dict)
        or not isinstance(run.get("head_repository"), dict)
        or run["head_repository"].get("full_name") != repo
        or run.get("head_sha") != revision
        or (not merge and run.get("head_branch") != "main")
        or run.get("path") != ".github/workflows/verify.yml"
        or run.get("event") != ("pull_request" if merge else "push")
        or run.get("conclusion") != "success"
    ):
        if merge:
            raise ValueError("Web CI run does not match the reviewed pull request")
        raise ValueError("Web CI run does not match the locked main build")
    destination = scratch / "verified-web"
    _run(
        [
            "gh",
            "run",
            "download",
            run_id,
            "--repo",
            repo,
            "--name",
            "dcc-assistant-web-" + (merge or revision),
            "--dir",
            destination,
        ]
    )
    return destination / release.filename


def _locked_inputs(locks, archive, web_version, web_sha256):
    """Select the web source, archive pin and compatible host revisions as a unit."""
    default = build_kit.bundle.PIN
    if default is None or locks["schema"] != 1 or locks["web"]["sha256"] != default.sha256:
        raise ValueError("Inconsistent frontend and source pins")

    # Preserve older --archive invocations. An explicit version must match the filename.
    if web_version is None:
        web_version = locks["default_web_version"]
        if archive is not None:
            match = re.fullmatch(r"dcc-assistant-web-([0-9]+\.[0-9]+\.[0-9]+)\.zip", archive.name)
            if not match:
                raise ValueError("Unsupported web archive name")
            web_version = match.group(1)

    web = locks["web"]
    packages = locks["packages"]
    if web_version != default.version:
        variant = locks["web_variants"].get(web_version)
        if not variant:
            raise ValueError("No locked web release for version " + web_version)
        web = variant["web"]
        overrides = variant["packages"]
        if "unreal-assistant" not in overrides or web["repo"] != locks["web"]["repo"]:
            raise ValueError("Incomplete web and Unreal compatibility lock")
        for name, record in overrides.items():
            if name not in packages or _identity(record)[0] != packages[name]["repo"]:
                raise ValueError("Unexpected package override in the web lock")
        packages = {**packages, **overrides}

    _identity(web)
    filename = f"dcc-assistant-web-{web_version}.zip"
    if archive is not None and archive.name != filename:
        raise ValueError("Web archive name does not match --web-version")
    release = build_kit.web_release(Path(filename), web["sha256"])
    if web_sha256 is not None and (
        not isinstance(web_sha256, str) or web_sha256.lower() != release.sha256
    ):
        raise ValueError("Cannot override the locked web SHA-256 for " + web_version)
    return web, release, packages


def selections(hosts, external_adapters):
    hosts = set(hosts or KNOWN_HOSTS)
    if not hosts.issubset(KNOWN_HOSTS):
        raise ValueError("Unsupported host")
    for name, (host, _) in build_kit.HOSTS.items():
        if host not in hosts:
            continue
        yield name
        adapter = "auroraview-" + host
        if not external_adapters and adapter in build_kit.ADAPTERS:
            yield adapter


def _verify_desktop_source(source, native, web, release, archive_bytes):
    """Check the selected ZIP against committed Desktop inputs, ignoring checkout edits."""
    repo, desktop = _identity(native["desktop"])
    cue_repo, cue = _identity(native["cuemesh"])
    if repo != "dcc-mcp/dcc-mcp-desktop" or cue_repo != "dcc-mcp/cuemesh":
        raise ValueError("Unexpected Desktop or CueMesh repository")

    def committed(path):
        return _run(["git", "cat-file", "blob", desktop + ":" + path], cwd=source, capture=True)

    record = json.loads(committed("docs/assistant-build-pin.json"))
    run_id, merge = _ci_source(web)
    expected = {
        "schema": "dcc-mcp/assistant-build-pin/v1",
        "upstream_repository": web["repo"],
        "upstream_commit": web["revision"],
        "upstream_ci_run": run_id,
        "version": release.version,
        "archive": release.filename,
        "sha256": release.sha256,
    }
    if merge:
        expected.update(upstream_event="pull_request", upstream_merge_commit=merge)
    elif record.get("upstream_event", "push") != "push" or "upstream_merge_commit" in record:
        raise ValueError("Desktop build pin differs from the selected SDK release")
    if any(record.get(k) != v for k, v in expected.items()):
        raise ValueError("Desktop build pin differs from the selected SDK release")

    inventory = json.loads(committed("src-tauri/src/embedded_assistant/preview-current.json"))
    # The caller has already authenticated these bytes against the SDK release.
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        entries = archive.infolist()
        assets = {
            item.filename: build_kit.digest(archive.read(item))
            for item in entries
            if item.filename == "host.js" or item.filename.startswith("assets/")
        }
    if (
        inventory.get("sha256") != release.sha256
        or inventory.get("bytes") != len(archive_bytes)
        or inventory.get("entries") != len(entries)
        or inventory.get("assets") != assets
        or [name for name in assets if name.endswith(".css")] != [inventory.get("css")]
    ):
        raise ValueError("Desktop public asset inventory differs from the selected SDK release")

    prefix = 'source = "git+https://github.com/dcc-mcp/cuemesh.git'
    sources = {s for s in committed("src-tauri/Cargo.lock").splitlines() if s.startswith(prefix)}
    if sources != {f'{prefix}?rev={cue}#{cue}"'}:
        raise ValueError("Desktop Cargo.lock differs from the locked CueMesh revision")
    return {"revision": desktop, "cuemesh_revision": cue, "public_assets": len(assets)}


def assemble(
    output,
    source_root=(),
    host=(),
    archive=None,
    service=None,
    service_sha256=None,
    service_licenses=None,
    external_adapters=False,
    fetch=False,
    web_sha256=None,
    web_version=None,
    desktop_source=None,
):
    locks = json.loads(LOCK.read_text(encoding="utf-8"))
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new kit path")
    if archive is None and web_sha256 is not None:
        raise ValueError("--web-sha256 requires an explicit --archive")
    web, release, records = _locked_inputs(locks, archive, web_version, web_sha256)
    if archive is None and not fetch:
        raise ValueError("Offline builds require --archive. Use --fetch for the locked web ZIP.")
    packages = list(selections(host, external_adapters))
    with tempfile.TemporaryDirectory(prefix="buddy-build-") as staging:
        scratch = Path(staging)
        roots = [p.resolve() for p in source_root]
        if archive is None:
            if "ci_run" in web or "review_run" in web:
                archive = _ci_archive(web, release, scratch)
            else:
                archive = _web(_source(web, scratch, roots, fetch), release)
        # Fail before fetching hosts or running wheel backends. The kit builder
        # rechecks the exact bytes at staging and pins each unpacked asset.
        archive_bytes = build_kit.read(archive, stage_web.MAX_BYTES)
        if build_kit.digest(archive_bytes) != release.sha256:
            raise ValueError("Web archive SHA-256 mismatch for " + release.filename)
        if desktop_source is not None:
            desktop = _verify_desktop_source(
                desktop_source, locks["native"], web, release, archive_bytes
            )
        del archive_bytes
        wheels = [_wheel(_sdk_source(scratch), scratch, build_kit.SDK)]
        for name in packages:
            source = _source(records[name], scratch, roots, fetch)
            wheels.append(_wheel(source, scratch, name, records[name].get("version")))
        report = build_kit.build(
            wheels,
            archive,
            output,
            service,
            service_sha256,
            service_licenses,
            web_sha256=release.sha256,
        )
        if desktop_source is not None:
            report["desktop"] = desktop
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--host", action="append", choices=KNOWN_HOSTS, default=[])
    parser.add_argument(
        "--source-root",
        type=Path,
        action="append",
        default=[],
        help="Parent of local clones. Repeat for additional parents.",
    )
    parser.add_argument("--archive", type=Path, help="Existing reviewed web ZIP")
    parser.add_argument(
        "--desktop-source",
        type=Path,
        help="Verify the locked Desktop Git commit's web pin, public assets and CueMesh dependency",
    )
    parser.add_argument(
        "--web-version",
        choices=(
            "0.1.0",
            "0.1.1",
            *(pin.version for pin, *_ in build_kit.motion_archive.reviewed_archives()),
        ),
        help="Locked web release (default: workspace pin, or the exact --archive filename)",
    )
    parser.add_argument(
        "--web-sha256", help="Optional assertion for --archive. Must match the locked SHA-256."
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Fetch missing sources and the locked CI archive (rebuild older web versions)",
    )
    parser.add_argument(
        "--external-adapters",
        action="store_true",
        help="Leave pure-Python AuroraView adapters to the studio environment",
    )
    parser.add_argument("--service", type=Path)
    parser.add_argument("--service-sha256")
    parser.add_argument("--service-licenses", type=Path)
    print(json.dumps(assemble(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
