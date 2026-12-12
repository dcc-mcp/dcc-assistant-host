"""Stage a verified Win64 Core wheel, optionally with the pinned Maya overlay."""

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile
from contextlib import ExitStack
from email.parser import BytesParser
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import NamedTuple

VERSION = "0.22.5"
REPOSITORY = "https://github.com/dcc-mcp/dcc-mcp-core"
RELEASE = "b4a43959623d0e74b9e644834e7be4de170edea8"
COMMIT = "9d5ba939444a31ed891da42c3cc9a3727834ff4c"
COMMIT_SHA256 = "4ca70dc9e1e79ecf9ff4b617e4b5badedf26074997b893a98da82467fa5ca4f6"
PROJECT_SHA256 = "7a7a4d0e00fbced26376234d2cdc1f079fd1b1dc507d42a73b0e4ada1c429d47"
PACKAGE = "dcc_mcp_core/"
DIST = "dcc_mcp_core-" + VERSION + ".dist-info/"
NATIVE = PACKAGE + "_core.pyd"
CP37 = "cp37-cp37m-win_amd64"
ABI3 = "cp38-abi3-win_amd64"
TARGETS = {"3.7": CP37, **{"3.{}".format(n): ABI3 for n in range(8, 15)}}
MANIFEST = "manifest.json"
SERVER = "dcc-mcp-server>=0.18.17,<1.0.0"


def _directory_factory():
    # Import only the SDK's own installer from this checkout. Neither the
    # incoming wheel nor the adapter Git tree can supply installation code.
    source = Path(__file__).resolve().parents[1] / "src/dcc_assistant_host/installer.py"
    spec = spec_from_file_location("_dcc_buddy_offline_installer", str(source))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._mkdir_private


_mkdir_private = _directory_factory()


class WheelPin(NamedTuple):
    size: int
    sha256: str
    native_sha256: str


WHEELS = {
    CP37: WheelPin(
        25274969,
        "10eb73923ae8152b33cba19c4be5b62930ef23b16f2600ee783114d36c30c1a3",
        "dc90f073f38892392770192bba372dd441812e115e1891786aee7b29eb56aad8",
    ),
    ABI3: WheelPin(
        25244415,
        "373a4e4d4ae0ba61db92ba57e580d8d4cd6296812ef23d01b7944b46dcc2417b",
        "47bd163e618136c9947e5e1ed6d168ff8accae91339e8710ca6e4f714f1c3dfa",
    ),
}

# Only the deployment export replaces an existing wheel file. The release already
# contains the compatible lifecycle helpers, including _normalize_instance_id.
BASE_EXPORT = "012611b26e630403e9cb72ed123397e13932d1ec257a16c65ec2b8a64c7fac77"
EXPORT = "deployment/__init__.py"
SOURCES = {
    EXPORT: "805afcb1ce149d62ee7c0b858e9c3f9461447ad6ba6fd1ec89773769cd820e87",
    "deployment/sidecar_registration.py": (
        "438a9c90920cf7986343f95d116e808634b3a6cf4f089bbf9d1a12b3e685117d"
    ),
    "_runtime/instance_identity.py": (
        "cb771e30d365d59ca461abbbf2a4966ba2bdeae0dbba4300086e987f38cfe78f"
    ),
    "_runtime/instance_reuse.py": (
        "e4f4914a433783db522ebc4e684b2b05e715a1567440043a5da60a3e5d0a667c"
    ),
}

# The exact release archive is pinned before opening it. These checks also
# constrain the extraction contract independently of future pin updates.
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", re.I)
_MAX_BYTES = 96 * 1024 * 1024


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _regular(path, directory=False):
    info = path.lstat()
    _require(not getattr(info, "st_file_attributes", 0) & 0x400, "Reparse point: " + str(path))
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    _require(valid and (directory or info.st_nlink == 1), "Expected a plain path: " + str(path))
    return info


def _local(path):
    """Check lexical ancestors before opening files or creating a destination."""
    path = Path(path)
    _require(".." not in path.parts and path.name, "Expected a non-root path without '..'")
    if os.name == "nt":
        _require(not path.anchor or path.is_absolute(), "Ambiguous Windows path")
    path = Path.cwd() / path
    if os.name == "nt":
        _require(re.fullmatch("[A-Za-z]:", path.drive), "Expected a local Windows drive")
        for part in path.parts[1:]:
            _require(
                ":" not in part
                and not part.endswith((" ", "."))
                and not _DEVICE.fullmatch(part.split(".")[0].rstrip()),
                "Invalid Windows component",
            )
    for parent in reversed(path.parents):
        _regular(parent, directory=True)
    return path


def _read(path, limit):
    _require(_regular(path).st_size <= limit, "Oversized input: " + path.name)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    _require(len(data) <= limit, "Input grew: " + path.name)
    return data


def _member_name(entry):
    name = entry.filename
    _require(
        name == entry.orig_filename
        and len(name) <= 250
        and not entry.flag_bits & 1
        and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
        and all(
            re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part)
            and not part.endswith(".")
            and not _DEVICE.fullmatch(part.split(".")[0])
            and part.lower() != "__pycache__"
            for part in name.split("/")
        ),
        "Unsafe wheel entry",
    )
    _require(
        (
            name.startswith(PACKAGE)
            and name.endswith((".py", ".pyi", ".typed", ".json", ".yaml", ".md", ".txt"))
        )
        or name == NATIVE
        or (
            name.startswith(DIST)
            and name[len(DIST) :]
            in {
                "METADATA",
                "RECORD",
                "WHEEL",
                "entry_points.txt",
                "licenses/LICENSE",
                "licenses/NOTICE",
                "sboms/dcc-mcp-core.cyclonedx.json",
            }
        ),
        "Unexpected wheel member: " + name,
    )
    return name


def _record_hash(data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode("ascii")


def _verify_record(files, record):
    rows = csv.reader(io.StringIO(files[record].decode("utf-8")), strict=True)
    seen = set()
    for name, digest, size in rows:
        _require(name in files and name not in seen, "Unknown or duplicate RECORD entry")
        seen.add(name)
        data = files[name]
        expected = ("", "") if name == record else (_record_hash(data), str(len(data)))
        _require((digest, size) == expected, "Incorrect RECORD for " + name)
    _require(seen == files.keys(), "Incomplete wheel RECORD")


def _check_native(data, pin):
    _require(_sha(data) == pin.native_sha256, "Native digest mismatch")
    _require(len(data) >= 64 and data[:2] == b"MZ", "Invalid PE header")
    offset = struct.unpack_from("<I", data, 60)[0]
    _require(
        data[offset : offset + 6] == b"PE\0\0\x64\x86"
        and data[offset + 24 : offset + 26] == b"\x0b\x02",
        "Expected an AMD64 PE32+ extension",
    )


def _read_wheel(path, tag):
    _require(path.name == f"dcc_mcp_core-{VERSION}-{tag}.whl", "Wrong wheel name or target ABI")
    pin = WHEELS[tag]
    raw = _read(path, pin.size)
    _require(len(raw) == pin.size and _sha(raw) == pin.sha256, "Official wheel SHA-256 mismatch")
    files = {}
    folded = set()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        _require(
            len(entries) <= 1024 and sum(i.file_size for i in entries) <= _MAX_BYTES,
            "Wheel exceeds extraction limits",
        )
        for entry in entries:
            name = _member_name(entry)
            _require(name.lower() not in folded, "Duplicate wheel path: " + name)
            folded.add(name.lower())
            files[name] = archive.read(entry)
    for name in folded:
        _require(
            not any(str(p).replace("\\", "/") in folded for p in Path(name).parents),
            "File/directory collision",
        )
    _verify_record(files, DIST + "RECORD")
    metadata = BytesParser().parsebytes(files[DIST + "METADATA"])
    wheel = BytesParser().parsebytes(files[DIST + "WHEEL"])
    _require(
        metadata.get_all("Name") == ["dcc-mcp-core"]
        and metadata.get_all("Version") == [VERSION]
        and SERVER in metadata.get_all("Requires-Dist", [])
        and wheel.get_all("Root-Is-Purelib") == ["false"]
        and wheel.get_all("Tag") == [tag],
        "Core identity or native wheel tag mismatch",
    )
    _check_native(files[NATIVE], pin)
    for name in (
        "__init__.py",
        "_runtime/__init__.py",
        "_install_lifecycle_sidecar.py",
        "THIRD_PARTY_LICENSES.txt",
        "THIRD_PARTY_NOTICES.txt",
    ):
        _require(files.get(PACKAGE + name), "Missing Core payload: " + name)
    _require(_sha(files[PACKAGE + EXPORT]) == BASE_EXPORT, "Unexpected deployment baseline")
    return files


def _git_objects(repo):
    """Locate a normal clone or linked worktree without loading its Git config."""
    _regular(repo, directory=True)
    git_dir = repo / ".git"
    if git_dir.is_file():
        marker = _read(git_dir, 4096).decode().strip()
        _require(marker.startswith("gitdir: "), "Invalid Git worktree file")
        git_dir = _local(os.path.abspath(repo / marker[8:]))
        _regular(git_dir, directory=True)
        common = git_dir / "commondir"
        if common.is_file():
            relative = _read(common, 4096).decode().strip()
            git_dir = _local(os.path.abspath(git_dir / relative))
    objects = _local(git_dir / "objects")
    _regular(objects, directory=True)
    _require(not os.path.lexists(objects / "info/alternates"), "Use a self-contained Git clone")
    return objects


def _git_blobs(repo, scratch, queries):
    # Only the clone's object database is visible to Git. No checkout, aliases,
    # attributes, hooks, remote configuration, replace refs or lazy network fetch.
    objects = _git_objects(repo)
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
    _require(git, "Install Git on a trusted PATH")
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
    request = "".join(ref + "\n" for ref in queries).encode("ascii")

    def read_batch(option):
        result = subprocess.run(
            [str(git), "--no-pager", "cat-file", option],
            cwd=str(scratch),
            env=env,
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        _require(result.returncode == 0, "Git could not read the pinned Core objects")
        return result.stdout

    headers = read_batch("--batch-check").splitlines()
    _require(len(headers) == len(queries), "Missing Git objects")
    for index, header in enumerate(headers):
        fields = header.split()
        _require(
            len(fields) == 3
            and fields[1] == (b"commit" if index == 0 else b"blob")
            and 0 < int(fields[2]) <= 64 * 1024,
            "Missing, invalid or oversized Git object. Supply a full Core clone.",
        )
    stream = io.BytesIO(read_batch("--batch"))
    result = {}
    for ref, header in zip(queries, headers):
        _require(stream.readline() == header + b"\n", "Git objects changed during staging")
        raw = stream.read(int(header.split()[2]))
        _require(
            stream.read(1) == b"\n" and _sha(raw) == queries[ref],
            "Pinned Git SHA-256 mismatch: " + ref,
        )
        result[ref] = raw
    _require(not stream.read(1), "Trailing Git data")
    return result


def _read_sources(repo, parent, files):
    prefix = COMMIT + ":python/" + PACKAGE
    queries = {COMMIT: COMMIT_SHA256, COMMIT + ":pyproject.toml": PROJECT_SHA256}
    for name in ("LICENSE", "NOTICE"):
        data = files[DIST + "licenses/" + name]
        _require(data, "Missing upstream legal text")
        queries[COMMIT + ":" + name] = _sha(data)
    queries.update({prefix + path: digest for path, digest in SOURCES.items()})
    with tempfile.TemporaryDirectory(prefix=".core-objects-", dir=str(parent)) as scratch:
        data = _git_blobs(repo, Path(scratch), queries)
    project = data[COMMIT + ":pyproject.toml"].decode()
    _require(
        '[project]\nname = "dcc-mcp-core"\nversion = "' + VERSION + '"' in project,
        "Upstream project does not match the release",
    )
    return {PACKAGE + path: data[prefix + path] for path in SOURCES}


def _runtime(files, sources, version):
    """Assemble a private import root. Never mutate a release RECORD in place."""
    for name in sources:
        _require(name == PACKAGE + EXPORT or name not in files, "Unexpected source replacement")
    payload = {name: data for name, data in files.items() if name.startswith(PACKAGE)}
    payload.update(sources)
    local = f"dcc_mcp_core-{version}.dist-info/"
    for name in ("licenses/LICENSE", "licenses/NOTICE"):
        payload[local + name] = files[DIST + name]
    payload[local + "METADATA"] = (
        f"Metadata-Version: 2.4\nName: dcc-mcp-core\nVersion: {version}\n"
        f"Summary: Private Maya staging with Core {VERSION} native and selected Python sources\n"
        f"Requires-Python: >=3.7\nRequires-Dist: {SERVER}\n"
        "License-Expression: MIT\nLicense-File: LICENSE\nLicense-File: NOTICE\n\n"
        f"Private local runtime. Selected source revision {COMMIT}. See manifest.json.\n"
    ).encode()
    record = local + "RECORD"
    rows = io.StringIO()
    writer = csv.writer(rows, lineterminator="\n")
    for name, data in sorted(payload.items()):
        writer.writerow([name, _record_hash(data), len(data)])
    writer.writerow([record, "", ""])
    payload[record] = rows.getvalue().encode()
    _verify_record(payload, record)
    result = {"python/" + name: data for name, data in payload.items()}
    # Retain the release SBOM and original metadata outside the import root.
    for name, data in files.items():
        if name.startswith(DIST) and not name.startswith(DIST + "licenses/"):
            result["upstream/" + name[len(DIST) :]] = data
    return result


def _json(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _inventory(payload):
    return {name: {"sha256": _sha(data), "size": len(data)} for name, data in payload.items()}


def _verify_tree(root, files):
    """Compare the complete on-disk tree, including unlisted directories."""
    seen = set()
    directories = {parent.as_posix() for name in files for parent in Path(name).parents}
    pending = [root]
    while pending:
        folder = pending.pop()
        _regular(folder, directory=True)
        for path in folder.iterdir():
            name = path.relative_to(root).as_posix()
            if name in directories:
                pending.append(path)
            else:
                _require(name in files, "Unexpected staged entry: " + name)
                expected = files[name]
                data = _read(path, expected["size"])
                _require(
                    len(data) == expected["size"] and _sha(data) == expected["sha256"],
                    "Staged file mismatch: " + name,
                )
                seen.add(name)
    _require(seen == files.keys(), "Missing staged files")


def verify(root, sha256):
    root = _local(root)
    _regular(root, directory=True)
    raw = _read(root / MANIFEST, 1024 * 1024)
    _require(_sha(raw) == sha256, "Manifest SHA-256 mismatch")
    manifest = json.loads(raw)
    _require(
        manifest["format"] in ("private-maya-core-v1", "private-core-wheel-v1"),
        "Unknown manifest format",
    )
    _verify_tree(root, {**manifest["files"], **_inventory({MANIFEST: raw})})
    return manifest


def _publish(destination, payload, manifest):
    """Reserve the name exclusively and unwind only files created by this invocation."""
    digest = _sha(manifest)
    with ExitStack() as rollback:
        _mkdir_private(destination)
        rollback.callback(destination.rmdir)
        created = {destination}
        for name, data in [*sorted(payload.items()), (MANIFEST, manifest)]:
            path = destination / name
            parent = destination
            for part in path.relative_to(destination).parts[:-1]:
                parent = parent / part
                if parent not in created:
                    _mkdir_private(parent)
                    rollback.callback(parent.rmdir)
                    created.add(parent)
                _regular(parent, directory=True)
            with path.open("xb") as stream:
                rollback.callback(path.unlink)
                stream.write(data)
        verify(destination, digest)
        rollback.pop_all()
    return digest


def stage(wheel, core_repo, target_python, output):
    """Stage the Maya variant. Never silently fall back if the overlay is missing."""
    _require(core_repo is not None, "Missing Core repository for Maya")
    return _stage(wheel, target_python, output, core_repo)


def stage_official(wheel, target_python, output):
    """Keep the released package, notices and original RECORD byte-for-byte."""
    return _stage(wheel, target_python, output, None)


def _stage(wheel, target_python, output, core_repo):
    output = _local(output)
    _require(not os.path.lexists(output), "Output must be a new private directory")
    _require(target_python in TARGETS, "Unsupported target CPython version")
    tag = TARGETS[target_python]
    wheel = _local(wheel)
    files = _read_wheel(wheel, tag)
    if core_repo is None:
        # This import root does not implement pip's data-directory relocation.
        _require(
            all(name.startswith((PACKAGE, DIST)) for name in files),
            "Unexpected release wheel layout",
        )
        version = VERSION
        payload = {"python/" + name: data for name, data in files.items()}
        provenance = {"format": "private-core-wheel-v1"}
    else:
        sources = _read_sources(_local(core_repo), output.parent, files)
        version = VERSION + "+maya." + COMMIT[:12]
        payload = _runtime(files, sources, version)
        provenance = {
            "format": "private-maya-core-v1",
            "source": {
                "commit": COMMIT,
                "commit_sha256": COMMIT_SHA256,
                "pyproject_sha256": PROJECT_SHA256,
                "files": _inventory({"python/" + k: v for k, v in sources.items()}),
                "replaced": {"python/" + PACKAGE + EXPORT: BASE_EXPORT},
            },
        }
    manifest = {
        **provenance,
        "distribution": "dcc-mcp-core",
        "local_version": version,
        "target": {"platform": "win_amd64", "cpython": target_python, "tag": tag},
        "repository": REPOSITORY,
        "wheel": {
            "name": wheel.name,
            "version": VERSION,
            "release_commit": RELEASE,
            **WHEELS[tag]._asdict(),
        },
        "external_requirement": SERVER,
        "files": _inventory(payload),
    }
    digest = _publish(output, payload, _json(manifest))
    return {
        "output": str(output),
        "local_version": version,
        "manifest_sha256": digest,
        "files": len(payload),
        "tag": tag,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("stage", help="Create a new private Win64 runtime directory")
    build.add_argument("--wheel", required=True, type=Path)
    inputs = build.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--core-repo", type=Path, help="Add the pinned Maya Python overlay")
    inputs.add_argument(
        "--official", action="store_true", help="Stage the unmodified release without Git"
    )
    build.add_argument("--target-python", required=True, choices=sorted(TARGETS))
    build.add_argument("--output", required=True, type=Path)
    check = commands.add_parser("verify", help="Check the complete tree against an external pin")
    check.add_argument("--root", required=True, type=Path)
    check.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "stage" and args.official:
            result = stage_official(args.wheel, args.target_python, args.output)
        elif args.action == "stage":
            result = stage(args.wheel, args.core_repo, args.target_python, args.output)
        else:
            manifest = verify(args.root, args.manifest_sha256)
            result = {
                "verified": True,
                "files": len(manifest["files"]),
                "manifest_sha256": args.manifest_sha256,
            }
    except (
        OSError,
        ValueError,
        KeyError,
        csv.Error,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as exc:
        print("Core staging refused: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
