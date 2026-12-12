"""Build a private motion preview without modifying the release lock or any checkout."""

import argparse
import ast
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_kit  # noqa: E402
import build_workspace  # noqa: E402

from dcc_assistant_host import installer  # noqa: E402
from dcc_assistant_host import motion_archive as motion  # noqa: E402


def _pin_candidate(source, hashes):
    """Replace only the two pin declarations in the private SDK build tree."""
    lines = source.splitlines(keepends=True)
    replacements = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "PIN":
                replacements["PIN"] = node
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id == "_ASSETS":
                replacements["_ASSETS"] = node
    if set(replacements) != {"PIN", "_ASSETS"}:
        raise ValueError("Review changed SDK pin declarations before building")
    values = {
        "PIN": (
            "# Private source build. See integration-lock.json for the Web revision.\n"
            f'PIN: Optional[Release] = Release("{motion.MOTION.version}", "{motion.MOTION.sha256}")'
        ),
        "_ASSETS": "_ASSETS = " + json.dumps(hashes, sort_keys=True, indent=4),
    }
    for name, node in sorted(replacements.items(), key=lambda pair: -pair[1].lineno):
        lines[node.lineno - 1 : node.end_lineno] = [values[name] + "\n"]
    return "".join(lines)


def _prepare_sdk(scratch, hashes):
    sdk = build_workspace._sdk_source(scratch)
    for folder in ("docs", "launch"):
        shutil.copytree(ROOT / folder, sdk / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (sdk / "tools").mkdir()
    for tool in ("build_kit.py", "stage_web.py"):
        shutil.copyfile(ROOT / "tools" / tool, sdk / "tools" / tool)
    shutil.copyfile(ROOT / "motion-candidate.lock.json", sdk / "motion-candidate.lock.json")

    # Only mutate the disposable SDK source. No command line pin or import override.
    bundle = sdk / "src/dcc_assistant_host/bundle.py"
    source = bundle.read_text(encoding="utf-8")
    bundle.write_bytes(_pin_candidate(source, hashes).encode("utf-8"))
    return sdk


def _host_source(root, scratch, name):
    source = root / name
    target = scratch / name
    module = "src/" + build_kit.PACKAGES[name]
    shutil.copytree(
        source / module,
        target / module,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    for file in ("README.md", "LICENSE", "NOTICE", "MANIFEST.in", "pyproject.toml"):
        shutil.copyfile(source / file, target / file)
    return target


def _sources(project):
    return {
        path.relative_to(project).as_posix(): build_kit.digest(build_kit.read(path))
        for path in sorted(project.rglob("*"))
        if path.is_file()
    }


def _wheel(project, wheels, hatch_python=None):
    maya = project.name == "maya-assistant"
    backend = "hatchling.build" if maya else "setuptools.build_meta"
    subprocess.run(
        [
            (hatch_python or sys.executable) if maya else sys.executable,
            "-IB",
            "-c",
            f"from {backend} import build_wheel; import sys; build_wheel(sys.argv[1])",
            str(wheels),
        ],
        cwd=project,
        check=True,
        env=dict(os.environ, SOURCE_DATE_EPOCH="1704067200", PIP_NO_INDEX="1"),
        stdout=sys.stderr,
    )


def _verify_kit(kit, report, scratch):
    """Only execute the just-built Python adapters after full kit and manifest readback."""
    data = build_kit.read(kit)
    if build_kit.digest(data) != report["sha256"]:
        raise ValueError("Candidate changed after packaging")
    current = scratch / "validation" / "current"
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        manifest = package.read("DCC-Buddy/manifest.json")
        if build_kit.digest(manifest) != report["manifest_sha256"]:
            raise ValueError("Candidate manifest mismatch")
        metadata = json.loads(manifest)
        if metadata["channel"] != build_kit.CANDIDATE_SCHEMA:
            raise ValueError("Unexpected candidate channel")
        files = metadata["files"]
        expected = {"DCC-Buddy/" + name for name in [*files, "manifest.json"]}
        if len(package.namelist()) != len(expected) or set(package.namelist()) != expected:
            raise ValueError("Unexpected candidate member")
        installer._inventory(files)
        for name in [*files, "manifest.json"]:
            target = current / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(package.read("DCC-Buddy/" + name))
    installer.Package(current, report["manifest_sha256"]).verify()
    for name, (host, module) in build_kit.HOSTS.items():
        if host in report["hosts"]:
            for path in (f"launch/open_{host}.py", f"python/{module}/__init__.py"):
                if path not in files:
                    raise ValueError(f"Missing host entry for {name}")
    test = ROOT.parent / "unreal-assistant/tests/verify_motion_candidate.py"
    command = [sys.executable, "-IBS", str(test), str(current)]
    checks = json.loads(subprocess.check_output(command))
    blender = ROOT.parent / "blender-assistant/tests/verify_motion_candidate.py"
    subprocess.run(
        [sys.executable, "-IBS", str(blender), str(current), report["manifest_sha256"]],
        check=True,
    )
    installer.Package(current, report["manifest_sha256"]).verify()
    checks["blender"] = "offline loader and web entry"
    checks["host_entries"] = report["hosts"]
    return checks


def build(archive, output, source_root=None, hatch_python=None):
    if output.exists() or output.is_symlink():
        raise FileExistsError("Use a fresh candidate output directory")
    pin = build_kit.candidate_lock()
    files = motion._candidate_files(archive)
    if {name: build_kit.digest(data) for name, data in files.items()} != pin["assets"]:
        raise ValueError("Web files differ from the reviewed source build")
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        scratch = Path(temp)
        sdk = _prepare_sdk(scratch, pin["assets"])
        projects = [sdk] + [
            _host_source(ROOT.parent, scratch, name)
            for name in ("unreal-assistant", "blender-assistant")
        ]
        # Use only the local Git objects already pinned in the SDK. Never fetch.
        packages = {}
        if source_root:
            locked = json.loads(build_workspace.LOCK.read_bytes())["packages"]
            for name in ("maya-assistant", "houdini-assistant", "3dsmax-assistant"):
                record = locked[name]
                if record["repo"] != "dcc-mcp/" + name:
                    raise ValueError("Unexpected host source")
                projects.append(build_workspace._source(record, scratch, [source_root], False))
                packages[name] = record
        # The local SDK and adapter sources are hashed, not represented as merged revisions.
        review = {
            "schema": build_kit.CANDIDATE_SCHEMA,
            "candidate_lock_sha256": build_kit.CANDIDATE_LOCK_SHA256,
            "web": pin["web"],
            "artwork": pin["artwork"],
            "packages": packages,
            "sources": {p.name: _sources(p) for p in projects},
        }
        lock = json.dumps(review, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        (sdk / "integration-lock.json").write_bytes(lock)
        wheels = scratch / "wheels"
        wheels.mkdir()
        for project in projects:
            _wheel(project, wheels, hatch_python)
        result = scratch / "candidate"
        result.mkdir()
        kit = result / "DCC-Buddy-local-motion-candidate.zip"
        args = [sys.executable, "-IB", str(sdk / "tools/build_kit.py")]
        for wheel in sorted(wheels.glob("*.whl")):
            args.extend(["--wheel", str(wheel)])
        args.extend(["--archive", str(archive), "--output", str(kit)])
        report = json.loads(subprocess.check_output(args))
        hosts = sorted(build_kit.HOSTS[p.name][0] for p in projects[1:])
        if report["hosts"] != hosts or report["web"] != motion.MOTION._asdict():
            raise ValueError("Incomplete candidate")
        report["channel"] = review["schema"]
        report["web_revision"] = pin["web"]["revision"]
        report["candidate_lock_sha256"] = build_kit.CANDIDATE_LOCK_SHA256
        report["offline_checks"] = _verify_kit(kit, report, scratch)
        (result / "inputs.json").write_bytes(lock)
        (result / "checksums.json").write_bytes(
            json.dumps(report, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        )
        result.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--source-root", type=Path, help="Add pinned Maya, Houdini and 3ds Max sources"
    )
    parser.add_argument("--hatch-python", type=Path, help="Python with Hatchling 1.33 for Maya")
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
