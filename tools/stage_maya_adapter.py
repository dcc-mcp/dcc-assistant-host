"""Assemble or verify one private Win64 Maya plug-in tree without loading Maya."""

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

# Support python -I -S -B without adding either input tree to the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import stage_core_runtime as core
finally:
    sys.path.pop(0)

FORMAT = "private-maya-adapter-v1"
REPOSITORY = "https://github.com/dcc-mcp/dcc-mcp-maya"
VERSION = "0.9.49"
COMMIT = "1f0cf66eed17fe84513fa0bb753c14227f08feb2"
COMMIT_SHA256 = "c1ad855acf9f175c1cfacca2b8a26c9ad59b06577a61b01dc19bbc998d1ed130"
PLUGIN_SHA256 = "73ad331c231e51fce1746a896f27ebbcb76b05d28abdfb14b95519105dd71558"
# SHA-256 of core._json(core._inventory(blobs)) in Git path space. This binds
# the name, length and SHA-256 of every package resource, plug-in and license.
SOURCES_SHA256 = "1d18056ff4646ba397ef870a6635715d5ef9773923964777104000783592276f"
PACKAGE = "src/dcc_mcp_maya/"
PLUGIN_SOURCE = "maya/plugin/dcc_mcp_maya_plugin.py"
PLUGIN = "plug-ins/dcc_mcp_maya_plugin.py"
LICENSE = "licenses/dcc-mcp-maya/LICENSE"
CORE_MANIFEST = "core-manifest.json"
UPSTREAM = {
    "upstream/METADATA",
    "upstream/RECORD",
    "upstream/WHEEL",
    "upstream/entry_points.txt",
    "upstream/sboms/dcc-mcp-core.cyclonedx.json",
}


def _python_dir(target):
    core._require(target in core.TARGETS, "Unsupported CPython target")
    return "python37" if target == "3.7" else "python"


def _digest(value):
    core._require(
        isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{64}", value),
        "Expected a 64-digit SHA-256",
    )
    return value.lower()


def _private_output(output, source, repo):
    root = core._local(output)
    core._require(not os.path.lexists(root), "Output must be a new private directory")
    parent = root.parent.resolve()
    ancestors = (parent, *parent.parents)
    core._require(parent != parent.parent, "Choose a private parent directory")
    for folder in (source, repo):
        core._regular(folder, directory=True)
        core._require(folder.resolve() not in ancestors, "Output overlaps an input")
    if os.name == "nt":
        import ctypes

        core._require(
            ctypes.windll.kernel32.GetDriveTypeW(parent.anchor) in (2, 3, 6),
            "Use a local Windows drive",
        )
        for key in (
            "SystemRoot",
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramW6432",
            "ProgramData",
            "PUBLIC",
        ):
            location = os.environ.get(key)
            if location:
                core._require(Path(location) not in ancestors, "Refusing a shared system location")
    else:
        info = parent.stat()
        core._require(
            info.st_uid == os.geteuid() and not info.st_mode & 0o022,
            "Choose a private user-owned parent directory",
        )
    return root


def _safe_name(name):
    parts = name.split("/")
    core._require(
        len(name) <= 250
        and all(
            re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_+.-]*", part)
            and not part.endswith(".")
            and not core._DEVICE.fullmatch(part.split(".")[0])
            and part.lower() != "__pycache__"
            for part in parts
        ),
        "Unsafe module path",
    )


def _adapter_path(name, python_dir):
    if name == PLUGIN_SOURCE:
        return PLUGIN
    if name == "LICENSE":
        return LICENSE
    _safe_name(name)
    core._require(
        name.startswith(PACKAGE) and name.endswith((".py", ".md", ".json", ".yaml")),
        "Unexpected Maya source file",
    )
    return python_dir + "/" + name[len("src/") :]


def _git_sources(objects, scratch):
    """Read raw objects in an isolated Git directory. The plug-in exceeds 64 KiB."""
    (scratch / "HEAD").write_bytes(b"ref: refs/heads/unused\n")
    (scratch / "refs").mkdir()
    exe = "git.exe" if os.name == "nt" else "git"
    git = next(
        (
            Path(p) / exe
            for p in os.get_exec_path()
            if Path(p).is_absolute() and (Path(p) / exe).is_file()
        ),
        None,
    )
    core._require(git, "Install Git on a trusted PATH")
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "PATH") if k in os.environ}
    env.update(
        GIT_DIR=str(scratch),
        GIT_OBJECT_DIRECTORY=str(objects),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
    )

    def read(*args, request=b""):
        process = subprocess.run(
            [str(git), "--no-pager", *args],
            cwd=str(scratch),
            env=env,
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        core._require(process.returncode == 0, "Cannot read the pinned Maya Git objects")
        return process.stdout

    commit = read("cat-file", "commit", COMMIT)
    core._require(core._sha(commit) == COMMIT_SHA256, "Maya commit SHA-256 mismatch")
    tree = read("ls-tree", "-rlz", "--full-tree", COMMIT, "--", PACKAGE, PLUGIN_SOURCE, "LICENSE")
    rows = {}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        header, raw_name = entry.split(b"\t", 1)
        mode, kind, oid, size = header.split()
        name = raw_name.decode("ascii")
        _adapter_path(name, "python")
        core._require(
            mode == b"100644"
            and kind == b"blob"
            and name not in rows
            and re.fullmatch(b"[0-9a-f]{40}", oid)
            and 0 < int(size) <= 1024 * 1024,
            "Unexpected Maya Git entry",
        )
        rows[name] = (oid, int(size))
    core._require(
        len(rows) <= 1024 and sum(size for _, size in rows.values()) <= 8 * 1024 * 1024,
        "Maya sources exceed staging limits",
    )
    request = b"".join(oid + b"\n" for oid, _ in rows.values())
    stream = io.BytesIO(read("cat-file", "--batch", request=request))
    blobs = {}
    for name, (oid, size) in rows.items():
        core._require(stream.readline() == b"%s blob %d\n" % (oid, size), "Git blob changed")
        blobs[name] = stream.read(size)
        core._require(stream.read(1) == b"\n", "Truncated Git blob")
    core._require(not stream.read(1), "Trailing Git data")
    core._require(
        core._sha(core._json(core._inventory(blobs))) == SOURCES_SHA256,
        "Maya source inventory SHA-256 mismatch",
    )
    return blobs


def _core_files(info, target):
    """Enforce the declared minor version, native wheel and the four Core API pins."""
    tag = core.TARGETS[target]
    wheel = core.WHEELS[tag]
    version = core.VERSION + "+maya." + core.COMMIT[:12]
    expected_wheel = {
        "name": f"dcc_mcp_core-{core.VERSION}-{tag}.whl",
        "version": core.VERSION,
        "release_commit": core.RELEASE,
        **wheel._asdict(),
    }
    core._require(
        info["format"] == "private-maya-core-v1"
        and info["distribution"] == "dcc-mcp-core"
        and info["local_version"] == version
        and info["target"] == {"platform": "win_amd64", "cpython": target, "tag": tag}
        and info["wheel"] == expected_wheel
        and info["repository"] == core.REPOSITORY
        and info["source"]["commit"] == core.COMMIT
        and info["source"]["commit_sha256"] == core.COMMIT_SHA256
        and info["source"]["pyproject_sha256"] == core.PROJECT_SHA256,
        "Core identity or target ABI mismatch",
    )
    files = info["files"]
    core._require(isinstance(files, dict) and len(files) <= 1024, "Invalid Core file list")
    core._require(
        files["python/" + core.NATIVE]["sha256"] == wheel.native_sha256
        and all(
            files["python/" + core.PACKAGE + k]["sha256"] == v for k, v in core.SOURCES.items()
        ),
        "Core native or Python API digest mismatch",
    )
    dist = f"python/dcc_mcp_core-{version}.dist-info/"
    required = (
        "python/dcc_mcp_core/__init__.py",
        "python/dcc_mcp_core/THIRD_PARTY_LICENSES.txt",
        "python/dcc_mcp_core/THIRD_PARTY_NOTICES.txt",
        dist + "licenses/LICENSE",
        dist + "licenses/NOTICE",
        dist + "RECORD",
        dist + "METADATA",
    )
    core._require(all(files[k]["size"] > 0 for k in required), "Incomplete Core runtime")
    for name, item in files.items():
        _safe_name(name)
        core._require(type(item["size"]) is int and item["size"] >= 0, "Invalid Core file size")
        core._require(
            name == "python/" + core.NATIVE
            or (
                name.startswith("python/" + core.PACKAGE)
                and name.endswith((".py", ".pyi", ".typed", ".md", ".txt", ".json", ".yaml"))
            )
            or name in required
            or name in UPSTREAM,
            "Unexpected Core payload",
        )
    core._require(
        sum(item["size"] for item in files.values()) <= core._MAX_BYTES, "Oversized Core runtime"
    )
    return files


def _core_path(name, python_dir):
    return python_dir + name[len("python") :] if name.startswith("python/") else name


def _manifest(target, core_bytes, files):
    """Reconstruct both source inventories from their exact module locations."""
    python_dir = _python_dir(target)
    info = json.loads(core_bytes)
    core._require(core._json(info) == core_bytes, "Noncanonical Core manifest")
    remaining = files.copy()
    for name, expected in _core_files(info, target).items():
        core._require(
            remaining.pop(_core_path(name, python_dir), None) == expected,
            "Staged Core inventory mismatch",
        )
    core_pin = core._sha(core_bytes)
    core._require(
        remaining.pop(CORE_MANIFEST) == {"sha256": core_pin, "size": len(core_bytes)},
        "Core manifest entry mismatch",
    )
    sources = {PLUGIN_SOURCE: remaining.pop(PLUGIN), "LICENSE": remaining.pop(LICENSE)}
    for name, item in remaining.items():
        core._require(name.startswith(python_dir + "/dcc_mcp_maya/"), "Unexpected adapter path")
        sources["src/" + name[len(python_dir) + 1 :]] = item
    core._require(
        sources[PLUGIN_SOURCE]["sha256"] == PLUGIN_SHA256
        and core._sha(core._json(sources)) == SOURCES_SHA256,
        "Maya adapter inventory mismatch",
    )
    return {
        "format": FORMAT,
        "target": info["target"],
        "python_dir": python_dir,
        "plugin": PLUGIN,
        "core_manifest_sha256": core_pin,
        "adapter": {
            "repository": REPOSITORY,
            "version": VERSION,
            "commit": COMMIT,
            "commit_sha256": COMMIT_SHA256,
            "sources_sha256": SOURCES_SHA256,
            "plugin_sha256": PLUGIN_SHA256,
        },
        "files": files,
    }


def verify(root, sha256, target_python=None, core_manifest_sha256=None):
    root = core._local(root)
    core._regular(root, directory=True)
    raw = core._read(root / core.MANIFEST, 1024 * 1024)
    core._require(core._sha(raw) == _digest(sha256), "Manifest SHA-256 mismatch")
    manifest = json.loads(raw)
    target = manifest["target"]["cpython"]
    core._require(target_python is None or target_python == target, "Wrong target CPython ABI")
    core_bytes = core._read(root / CORE_MANIFEST, 1024 * 1024)
    core._require(
        core._sha(core_bytes) == manifest["core_manifest_sha256"],
        "Staged Core manifest SHA-256 mismatch",
    )
    if core_manifest_sha256 is not None:
        core._require(
            core._sha(core_bytes) == _digest(core_manifest_sha256), "Core manifest SHA-256 mismatch"
        )
    files = manifest["files"]
    core._require(isinstance(files, dict), "Invalid module file list")
    core._require(
        core._json(_manifest(target, core_bytes, files)) == raw, "Unexpected Maya module manifest"
    )
    core._verify_tree(root, {**files, **core._inventory({core.MANIFEST: raw})})
    return manifest


def _publish(root, payload, manifest):
    raw = core._json(manifest)
    pin = core._sha(raw)
    # Reserve the output itself. A failed read-back may remove only our own files.
    with ExitStack() as undo:
        core._mkdir_private(root)
        undo.callback(root.rmdir)
        created = {root}
        for name, data in [*sorted(payload.items()), (core.MANIFEST, raw)]:
            parent = root
            for part in name.split("/")[:-1]:
                parent = parent / part
                if parent not in created:
                    core._mkdir_private(parent)
                    undo.callback(parent.rmdir)
                    created.add(parent)
                core._regular(parent, directory=True)
            path = root / name
            with path.open("xb") as stream:
                undo.callback(path.unlink)
                stream.write(data)
        verify(root, pin)
        undo.pop_all()
    return pin


def _receipt(root, manifest, pin):
    return {
        "output": str(root),
        "plugin": str(root / PLUGIN),
        "python_root": str(root / manifest["python_dir"]),
        "target_python": manifest["target"]["cpython"],
        "tag": manifest["target"]["tag"],
        "maya_commit": COMMIT,
        "manifest_sha256": pin,
        "core_manifest_sha256": manifest["core_manifest_sha256"],
        "files": len(manifest["files"]),
    }


def stage(core_root, core_manifest_sha256, maya_repo, target_python, output):
    python_dir = _python_dir(target_python)
    repo = core._local(maya_repo)
    source = core._local(core_root)
    root = _private_output(output, source, repo)
    pin = _digest(core_manifest_sha256)
    original = core._read(source / core.MANIFEST, 1024 * 1024)
    core._require(core._sha(original) == pin, "Core manifest SHA-256 mismatch")
    info = json.loads(original)
    files = _core_files(info, target_python)
    core.verify(source, pin)
    objects = core._git_objects(repo)
    parent = root.parent.resolve()
    core._require(
        objects.parent.resolve() not in (parent, *parent.parents), "Output overlaps Git metadata"
    )
    with tempfile.TemporaryDirectory(prefix=".maya-objects-", dir=str(root.parent)) as scratch:
        blobs = _git_sources(objects, Path(scratch))
    payload = {_adapter_path(name, python_dir): data for name, data in blobs.items()}
    payload[CORE_MANIFEST] = original
    for name, expected in files.items():
        data = core._read(core._local(source / name), expected["size"])
        payload[_core_path(name, python_dir)] = data
    core._require(
        core._read(source / core.MANIFEST, 1024 * 1024) == original,
        "Core manifest changed during staging",
    )
    manifest = _manifest(target_python, original, core._inventory(payload))
    # The RECORD is relative to the import directory and survives the python37 relocation.
    active = {
        name[len("python/") :]: payload[_core_path(name, python_dir)]
        for name in files
        if name.startswith("python/")
    }
    core._verify_record(active, "dcc_mcp_core-" + info["local_version"] + ".dist-info/RECORD")
    return _receipt(root, manifest, _publish(root, payload, manifest))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("stage", help="Create a new private Maya module root")
    build.add_argument("--core-root", required=True, type=Path)
    build.add_argument("--core-manifest-sha256", required=True)
    build.add_argument("--maya-repo", required=True, type=Path)
    build.add_argument("--target-python", choices=sorted(core.TARGETS), required=True)
    build.add_argument("--output", required=True, type=Path)
    check = commands.add_parser("verify", help="Check a private module against its external pin")
    check.add_argument("--root", required=True, type=Path)
    check.add_argument("--manifest-sha256", required=True)
    check.add_argument("--target-python", choices=sorted(core.TARGETS))
    check.add_argument("--core-manifest-sha256")
    args = parser.parse_args(argv)
    try:
        if args.action == "stage":
            result = stage(
                args.core_root,
                args.core_manifest_sha256,
                args.maya_repo,
                args.target_python,
                args.output,
            )
        else:
            pin = _digest(args.manifest_sha256)
            manifest = verify(args.root, pin, args.target_python, args.core_manifest_sha256)
            result = _receipt(core._local(args.root), manifest, pin)
            result["verified"] = True
    except (OSError, ValueError, KeyError, TypeError, csv.Error, subprocess.SubprocessError) as exc:
        print("Maya adapter staging refused: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
