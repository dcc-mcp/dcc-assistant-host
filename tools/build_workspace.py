"""Reproduce a DCC Buddy preview from immutable source revisions in a fresh directory."""

import argparse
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


def _wheel(source, scratch, name):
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
    if build_kit._wheel(build_kit.read(wheel, build_kit.MAX_WHEEL))[0] != name:
        raise ValueError("Build produced a different distribution")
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


def _web(source):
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
    return source / "artifacts" / build_kit.bundle.PIN.filename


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
):
    locks = json.loads(LOCK.read_text(encoding="utf-8"))
    if locks["schema"] != 1 or locks["web"]["sha256"] != build_kit.bundle.PIN.sha256:
        raise ValueError("Inconsistent frontend and source pins")
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new kit path")
    if archive is None and not fetch:
        raise ValueError("Offline builds require --archive. Use --fetch to rebuild the web ZIP.")
    if archive is None and web_sha256 is not None:
        raise ValueError("--web-sha256 requires an explicit --archive")
    if archive is not None:
        build_kit.web_release(archive, web_sha256)
    with tempfile.TemporaryDirectory(prefix="buddy-build-") as staging:
        scratch = Path(staging)
        roots = [p.resolve() for p in source_root]
        if archive is None:
            archive = _web(_source(locks["web"], scratch, roots, fetch))
        packages = list(selections(host, external_adapters))
        wheels = [_wheel(_sdk_source(scratch), scratch, build_kit.SDK)]
        for name in packages:
            source = _source(locks["packages"][name], scratch, roots, fetch)
            wheels.append(_wheel(source, scratch, name))
        return build_kit.build(
            wheels,
            archive,
            output,
            service,
            service_sha256,
            service_licenses,
            web_sha256=web_sha256,
        )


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
    parser.add_argument("--web-sha256", help="Trusted digest required for the 0.1.1 web ZIP")
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Use Git for missing public revisions and npm for missing web assets",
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
