"""Stage official AuroraView 0.5.24 or the independent legacy 0.5.17 Qt overlay."""

import argparse
import csv
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import zipfile
from contextlib import ExitStack
from email.parser import BytesParser
from pathlib import Path

# Allow isolated invocation with python -I -S. Use the SDK's trusted tools only.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import auroraview_release as official
    import stage_core_runtime as shared
finally:
    sys.path.pop(0)

REPO = "https://github.com/try-auroraview/auroraview"
RELEASE = "c3f4ba27d00fe8b64735c0da7708ede5ec54e3fd"
PR = "623765c8d3b135501670a27f0909ce4db2c5c24e"
VERSION = "0.5.17"
LOCAL = VERSION + "+buddy." + PR[:12]
FORMAT = "private-auroraview-runtime-v1"
OFFICIAL_FORMAT = "official-auroraview-runtime-v1"
DIST = f"auroraview-{VERSION}.dist-info/"
NATIVE = "auroraview/_core.pyd"
WHEELS = {
    shared.CP37: shared.WheelPin(
        5582028,
        "4a144c03a405896ed18e53ef832e09e3e2f233502f1612e822d7df3c3c9293ef",
        "83cea05db0472ede21640b3c95cb427064165adf214637f8b1a142ea98e9ac83",
    ),
    shared.ABI3: shared.WheelPin(
        5605375,
        "ef80d46bc25866fbbe959d2ae3e894cfcaad9c6b4c5878636dda80ab76aeb2b2",
        "3aa8ca6da41771b2fa2e9c26b896d6670c98756bd952e5537eadec60d68ea212",
    ),
}
# Exact allowlist of sorted, NUL-delimited paths shared by the two release wheels.
LAYOUT = "47e4cb50c49285e4b9481c739e2d4665518a67e74c0688abb36e6c93c28e66a4"
RELEASE_SHA = "c93f3a398fc67d53ecab0ed1873aee20647f77512a0fbf0fc7cef9d17d1eab23"
PR_SHA = "7d9604ebb9536f11f34a9ee2729f711a8b26436d727e11fe00b189d06418e5e4"
PATCH = {
    "auroraview/adapter/__init__.py": (
        "df8f4b0355e36fa8858b1eaa4c09d39c1db17ebf0ae41c018123fb1b0046331b"
    ),
    "auroraview/integration/qt/_core.py": (
        "88edcb01af5bea47922fbed91df483097eafe964b44c71c98ad9fb8e84e2ad47"
    ),
    "auroraview/integration/qt/embedding.py": (
        "648645146049fc03e11552987a632658f7b04d0740a9e62c13fff4293d958a1e"
    ),
    "auroraview/integration/qt/event_processor.py": (
        "bafdb422f36e27fb8e8a22bdc54f240ee05027700ab34e1cac225d009f4cd58a"
    ),
    "auroraview/integration/qt/lifecycle.py": (
        "d4beeeeda6958e7937e3d55563955a4f7550416befc1edcd3442751ed73835f5"
    ),
    "auroraview/integration/qt/platforms/win.py": (
        "b2abdac2affa3553901e24d3fc50def614119ffd21f8ca1ba3748394be3de67e"
    ),
    "auroraview/utils/event_timer.py": (
        "530d5ded038561d108c8c28a7666af5a618f4d280d323b31287f676316997deb"
    ),
    "auroraview/utils/thread_dispatcher/backends/houdini.py": (
        "2216d9b8eee82b80abfcaee35c232d42410461dc90e9ff3f9cfced54407b30e0"
    ),
}


def _wheel(path, tag, *, released=False):
    version = official.VERSION if released else VERSION
    layout_pin = official.LAYOUT if released else LAYOUT
    dist = official.DIST if released else DIST
    shared._require(path.name == f"auroraview-{version}-{tag}.whl", "Wrong wheel or target ABI")
    pin = (official.WHEELS if released else WHEELS)[tag]
    raw = shared._read(path, pin.size)
    shared._require(
        len(raw) == pin.size and shared._sha(raw) == pin.sha256,
        "Official AuroraView wheel SHA-256 mismatch",
    )
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        layout = b"\0".join(sorted(e.filename.encode() for e in entries))
        shared._require(
            shared._sha(layout) == layout_pin
            and sum(e.file_size for e in entries) < 32 * 1024 * 1024
            and all(
                e.orig_filename == e.filename
                and not e.flag_bits & 1
                and stat.S_IFMT(e.external_attr >> 16) in (0, stat.S_IFREG)
                for e in entries
            ),
            "Unexpected wheel layout or non-regular member",
        )
        files = {e.filename: archive.read(e) for e in entries}
    shared._verify_record(files, dist + "RECORD")
    metadata = BytesParser().parsebytes(files[dist + "METADATA"])
    wheel = BytesParser().parsebytes(files[dist + "WHEEL"])
    shared._require(
        metadata.get_all("Name") == ["auroraview"]
        and metadata.get_all("Version") == [version]
        and wheel.get_all("Root-Is-Purelib") == ["false"]
        and wheel.get_all("Tag") == [tag],
        "Incorrect distribution or native tag",
    )
    shared._check_native(files[NATIVE], pin)
    if released:
        shared._require(
            shared._sha(files[official.RECORD]) == pin.record_sha256,
            "Official AuroraView RECORD mismatch",
        )
        shared._require(
            not official.missing_adapter_apis(files["auroraview/adapter/__init__.py"]),
            "Missing AuroraView adapter APIs",
        )
    return files


def _read_revision(repo, parent, revision, digest, hashes, license_hash):
    prefix = revision + ":python/"
    queries = {revision: digest, revision + ":LICENSE": license_hash}
    queries.update({prefix + name: value for name, value in hashes.items()})
    with tempfile.TemporaryDirectory(dir=str(parent), prefix=".av-git-") as scratch:
        blobs = shared._git_blobs(repo, Path(scratch), queries)
    return {name: blobs[prefix + name] for name in hashes}


def _assemble(files, replacements):
    active = {name: data for name, data in files.items() if name.startswith("auroraview/")}
    active.update(replacements)
    local = f"auroraview-{LOCAL}.dist-info/"
    # Preserve the release requirements and extras. Keep the official native wheel metadata.
    old = f"\nVersion: {VERSION}\n".encode()
    metadata = files[DIST + "METADATA"]
    shared._require(old in metadata, "Missing release version header")
    active[local + "METADATA"] = metadata.replace(old, f"\nVersion: {LOCAL}\n".encode(), 1)
    active[local + "licenses/LICENSE"] = files[DIST + "licenses/LICENSE"]
    record = local + "RECORD"
    rows = io.StringIO()
    writer = csv.writer(rows, lineterminator="\n")
    for path, data in sorted(active.items()):
        writer.writerow((path, shared._record_hash(data), len(data)))
    writer.writerow((record, "", ""))
    active[record] = rows.getvalue().encode()
    shared._verify_record(active, record)
    payload = {"python/" + name: data for name, data in active.items()}
    for name, data in files.items():
        if name.startswith(DIST) and name != DIST + "licenses/LICENSE":
            payload["upstream/" + name[len(DIST) :]] = data
    return payload


def _official_manifest(target_python, inventory):
    shared._require(target_python in official.TARGETS, "Unsupported CPython target")
    tag = official.TARGETS[target_python]
    pin = official.WHEELS[tag]
    shared._require(
        shared._sha(shared._json(inventory)) == pin.inventory_sha256,
        "Unexpected official AuroraView inventory",
    )
    return {
        "format": OFFICIAL_FORMAT,
        "distribution": "auroraview",
        "local_version": official.VERSION,
        "target": {"platform": "win_amd64", "cpython": target_python, "tag": tag},
        "repository": REPO,
        "wheel": {
            "name": f"auroraview-{official.VERSION}-{tag}.whl",
            "version": official.VERSION,
            "release_tag": official.TAG,
            "release_commit": official.COMMIT,
            "checksums_sha256": official.CHECKSUMS_SHA256,
            **pin._asdict(),
        },
        "files": inventory,
    }


def verify(root, sha256, *, target_python=None, require_official=False):
    if require_official:
        shared._require(target_python in official.TARGETS, "An exact CPython target is required")
    root = shared._local(root)
    shared._regular(root, directory=True)
    raw = shared._read(root / shared.MANIFEST, 1024 * 1024)
    shared._require(shared._sha(raw) == sha256, "Manifest SHA-256 mismatch")
    manifest = json.loads(raw)
    target = manifest["target"]["cpython"]
    if target_python is not None:
        shared._require(target == target_python, "Staged CPython target mismatch")
    if manifest["format"] == OFFICIAL_FORMAT:
        expected = _official_manifest(target, manifest["files"])
        shared._require(raw == shared._json(expected), "Unexpected official release identity")
    else:
        shared._require(
            not require_official
            and manifest["format"] == FORMAT
            and manifest["local_version"] == LOCAL
            and target in shared.TARGETS
            and manifest["target"]["tag"] == shared.TARGETS[target],
            "Unexpected AuroraView runtime identity",
        )
    shared._verify_tree(root, {**manifest["files"], **shared._inventory({shared.MANIFEST: raw})})
    return manifest


def _publish(root, files, manifest):
    # Core's publisher verifies its own product-specific schema. Keep the same
    # exclusive-create and rollback rules here without changing global state.
    pin = shared._sha(manifest)
    directories = {p for name in files for p in Path(name).parents}
    with ExitStack() as undo:
        for folder in sorted(directories, key=lambda p: len(p.parts)):
            dest = shared._local(root / folder)
            shared._mkdir_private(dest)
            undo.callback(dest.rmdir)
        for name, data in [*sorted(files.items()), (shared.MANIFEST, manifest)]:
            dest = shared._local(root / name)
            with dest.open("xb") as stream:
                undo.callback(dest.unlink)
                stream.write(data)
        verify(root, pin)
        undo.pop_all()
    return pin


def stage_official(wheel, target_python, output):
    """Keep every vendor file intact, including WHEEL, RECORD and the original license."""
    root = shared._local(output)
    shared._require(not os.path.lexists(root), "Output must be a new private directory")
    shared._require(target_python in official.TARGETS, "Unsupported CPython target")
    tag = official.TARGETS[target_python]
    files = _wheel(shared._local(wheel), tag, released=True)
    payload = {"python/" + name: data for name, data in files.items()}
    manifest = _official_manifest(target_python, shared._inventory(payload))
    pin = _publish(root, payload, shared._json(manifest))
    return _receipt(root, manifest, pin)


def _receipt(root, manifest, pin):
    return {
        "output": str(root),
        "local_version": manifest["local_version"],
        "manifest_sha256": pin,
        "files": len(manifest["files"]),
        "tag": manifest["target"]["tag"],
        "target_python": manifest["target"]["cpython"],
        "wheel_sha256": manifest["wheel"]["sha256"],
    }


def stage(wheel, core_repo, target_python, output):
    root = shared._local(output)
    shared._require(not os.path.lexists(root), "Output must be a new private directory")
    shared._require(target_python in shared.TARGETS, "Unsupported CPython target")
    tag = shared.TARGETS[target_python]
    wheel = shared._local(wheel)
    files = _wheel(wheel, tag)
    repo = shared._local(core_repo)
    # The Win64 wheels contain the original license with CRLF endings.
    license_hash = shared._sha(files[DIST + "licenses/LICENSE"].replace(b"\r\n", b"\n"))
    baseline = {name: shared._sha(files[name]) for name in PATCH}
    _read_revision(repo, root.parent, RELEASE, RELEASE_SHA, baseline, license_hash)
    replacements = _read_revision(repo, root.parent, PR, PR_SHA, PATCH, license_hash)
    payload = _assemble(files, replacements)
    manifest = {
        "format": FORMAT,
        "distribution": "auroraview",
        "local_version": LOCAL,
        "target": {"platform": "win_amd64", "cpython": target_python, "tag": tag},
        "repository": REPO,
        "wheel": {
            "name": wheel.name,
            "version": VERSION,
            "release_commit": RELEASE,
            "commit_sha256": RELEASE_SHA,
            **WHEELS[tag]._asdict(),
        },
        "source": {
            "pull_requests": [580, 582],
            "commit": PR,
            "commit_sha256": PR_SHA,
            "files": shared._inventory({"python/" + k: v for k, v in replacements.items()}),
            "replaced": {"python/" + k: v for k, v in baseline.items()},
        },
        "files": shared._inventory(payload),
    }
    pin = _publish(root, payload, shared._json(manifest))
    return _receipt(root, manifest, pin)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("stage")
    build.add_argument("--wheel", type=Path, required=True)
    inputs = build.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--official", action="store_true", help="Unmodified 0.5.24 release")
    inputs.add_argument("--core-repo", type=Path, help="Legacy 0.5.17 overlay only")
    build.add_argument("--target-python", choices=sorted(shared.TARGETS), required=True)
    build.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("verify")
    check.add_argument("--root", type=Path, required=True)
    check.add_argument("--manifest-sha256", required=True)
    check.add_argument(
        "--official", action="store_true", help="Require the official 0.5.24 release"
    )
    check.add_argument("--target-python", choices=sorted(shared.TARGETS))
    args = parser.parse_args(argv)
    try:
        if args.action == "stage" and args.official:
            result = stage_official(args.wheel, args.target_python, args.output)
        elif args.action == "stage":
            result = stage(args.wheel, args.core_repo, args.target_python, args.output)
        else:
            if args.official and not args.target_python:
                parser.error("verify --official requires --target-python")
            info = verify(
                args.root,
                args.manifest_sha256,
                target_python=args.target_python,
                require_official=args.official,
            )
            result = {"verified": True, **_receipt(args.root, info, args.manifest_sha256)}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        SyntaxError,
        csv.Error,
        zipfile.BadZipFile,
        subprocess.SubprocessError,
    ) as exc:
        print("AuroraView staging refused: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
