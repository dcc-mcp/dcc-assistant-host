"""Assemble an offline DCC Buddy kit from reviewed pure-Python wheels and web assets."""

import argparse
import base64
import csv
import hashlib
import io
import json
import re
import stat
import sys
import tempfile
import tokenize
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import stage_web  # noqa: E402

from dcc_assistant_host import __version__, bundle, motion_archive  # noqa: E402

SDK = "dcc-assistant-host"
SERVICE = "dcc-buddy-service.exe"
HOSTS = {
    "maya-assistant": ("maya", "maya_assistant"),
    "houdini-assistant": ("houdini", "houdini_assistant"),
    "3dsmax-assistant": ("3dsmax", "max_assistant"),
    "blender-assistant": ("blender", "blender_assistant"),
    "unreal-assistant": ("unreal", "unreal_assistant"),
}
ADAPTERS = {
    "auroraview-" + host: "auroraview_" + host for host in ("maya", "houdini", "3dsmax", "blender")
}
PACKAGES = {
    SDK: "dcc_assistant_host",
    **{dist: module for dist, (_, module) in HOSTS.items()},
    **ADAPTERS,
}
WEB = "python/dcc_assistant_host/_web/"
NATIVE = "python/dcc_assistant_host/_native/"
MAX_INPUT = 256 * 1024 * 1024
MAX_WHEEL = 32 * 1024 * 1024
CANDIDATE_SCHEMA = "local-motion-candidate"
CANDIDATE_LOCK_SHA256 = "3261e3b527387c92703b74a5e1cac087141ce445bfdb18e2d5cfe9ff614eca3d"
_ALLOWED = {".py", ".mcr", ".pypanel", ".toml", ".typed", ".json", ".pyi"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit=MAX_INPUT):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Expected a regular, bounded build input: " + path.name)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized build input")
    return data


def _record_hash(data):
    encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
    return "sha256=" + encoded.rstrip(b"=").decode("ascii")


def _wheel(data):
    """Read a trusted build input without running it or extracting arbitrary paths."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 4096 or sum(e.file_size for e in entries) > MAX_WHEEL:
            raise ValueError("Wheel is too large")
        members = {}
        seen = set()
        for entry in entries:
            name = entry.filename
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if (
                entry.orig_filename != name
                or name.casefold() in seen
                or kind not in (0, stat.S_IFREG)
                or any(
                    not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", part)
                    or part.endswith(".")
                    or stage_web.RESERVED.match(part)
                    for part in name.split("/")
                    if part != ".release-sha256"
                )
            ):
                raise ValueError("Unsafe wheel member")
            seen.add(name.casefold())
            members[name] = archive.read(entry)
    (metadata_name,) = (k for k in members if re.fullmatch(r"[^/]+\.dist-info/METADATA", k))
    info = metadata_name.rsplit("/", 1)[0] + "/"
    metadata = BytesParser().parsebytes(members[metadata_name])
    dist = re.sub("[-_.]+", "-", metadata["Name"].lower())
    if dist not in PACKAGES or not metadata["Version"]:
        raise ValueError("Unknown or unversioned distribution")
    if dist not in ADAPTERS and metadata["Version"] != __version__:
        raise ValueError("Mismatched DCC Buddy package version")
    if dist in HOSTS and not any(
        re.fullmatch(r"dcc[-_]assistant[-_]host==" + re.escape(__version__), dep.replace(" ", ""))
        for dep in metadata.get_all("Requires-Dist", [])
    ):
        raise ValueError("Host does not pin the expected SDK")
    wheel = BytesParser().parsebytes(members[info + "WHEEL"])
    if wheel.get("Root-Is-Purelib", "").lower() != "true":
        raise ValueError("Native wheels must be provisioned through the DCC")
    record = info + "RECORD"
    rows = list(csv.reader(io.StringIO(members[record].decode("utf-8"))))
    if len(rows) != len(members) or {row[0] for row in rows} != set(members):
        raise ValueError("Incomplete wheel RECORD")
    module = PACKAGES[dist] + "/"
    copied = {}
    for name, expected, length in rows:
        value = members[name]
        if name == record:
            continue
        if _record_hash(value) != expected or str(len(value)) != length:
            raise ValueError("Wheel RECORD digest mismatch")
        if name.startswith(info):
            suffix = name[len(info) :]
            if suffix in {"LICENSE", "NOTICE", "licenses/LICENSE", "licenses/NOTICE"}:
                copied["licenses/" + dist + "/" + suffix.split("/")[-1]] = value
            continue
        if name.startswith("dcc_assistant_host/_web/") and dist == SDK:
            # Always use the independently verified archive, even for pre-staged wheels.
            continue
        # Blender's docking module imports demo.HTML even for the standalone
        # window. This one adapter resource is outside the assistant web root.
        blender_dock_asset = (
            dist == "auroraview-blender"
            and name == "auroraview_blender/assets/scene.html"
            and digest(value) == "786c3a706802968b6218f99769de30480efe2abb6c66cf823e267ccf03066e6c"
        )
        if not name.startswith(module) or (
            Path(name).suffix not in _ALLOWED and not blender_dock_asset
        ):
            raise ValueError("Unexpected package payload: " + name)
        copied["python/" + name] = value
    if "python/" + module + "__init__.py" not in copied:
        raise ValueError("Missing Python package")
    if "licenses/" + dist + "/LICENSE" not in copied:
        raise ValueError("Missing distribution license")
    return dist, metadata["Version"], copied


def candidate_lock():
    """A source-built Web bundle has its own immutable review, distinct from a release."""
    data = read(ROOT / "motion-candidate.lock.json")
    if digest(data) != CANDIDATE_LOCK_SHA256:
        raise ValueError("Candidate source lock mismatch")
    return json.loads(data)


def _channel(lock):
    if lock.get("schema") != CANDIDATE_SCHEMA:
        if bundle.PIN == motion_archive.MOTION:
            raise ValueError("Motion preview requires an explicit candidate lock")
        return "integration-preview"
    pin = candidate_lock()
    if (
        bundle.PIN != motion_archive.MOTION
        or bundle._ASSETS != pin["assets"]
        or lock.get("web") != pin["web"]
        or lock.get("artwork") != pin["artwork"]
        or lock.get("candidate_lock_sha256") != CANDIDATE_LOCK_SHA256
    ):
        raise ValueError("Inconsistent candidate inputs")
    return CANDIDATE_SCHEMA


def web_release(archive, web_sha256=None):
    """The source lock remains authoritative for the default release."""
    pin = bundle.PIN
    if pin is None:
        raise ValueError("No reviewed default web release")
    if web_sha256 is not None:
        if not isinstance(web_sha256, str) or not re.fullmatch("[0-9a-fA-F]{64}", web_sha256):
            raise ValueError("Expected an explicit 64-digit web SHA-256")
        web_sha256 = web_sha256.lower()
    if archive.name == pin.filename:
        if web_sha256 is not None and web_sha256 != pin.sha256:
            raise ValueError("Cannot override the default web SHA-256")
        return pin
    if pin == motion_archive.MOTION:
        raise ValueError("Motion preview requires its exact reviewed web archive")
    for candidate in (
        motion_archive.STREAM,
        motion_archive.WORKSPACE,
        motion_archive.UNIFIED,
        motion_archive.LINKED,
        motion_archive.FOCUS,
        motion_archive.WORKBENCH,
        motion_archive.RECONNECT,
    ):
        if archive.name == candidate.filename:
            if web_sha256 != candidate.sha256:
                raise ValueError(
                    f"Web {candidate.version} requires its exact reviewed --web-sha256"
                )
            return candidate
    if archive.name != "dcc-assistant-web-0.1.1.zip":
        raise ValueError("Unsupported web archive name or version")
    if web_sha256 is None or web_sha256 == pin.sha256:
        raise ValueError("Web 0.1.1 requires its own trusted --web-sha256")
    return bundle.Release("0.1.1", web_sha256)


def _web_payload(archive, pin):
    with tempfile.TemporaryDirectory() as scratch:
        staged = Path(scratch).resolve() / "web"
        stage_web.stage(archive, staged, pin)
        if pin == bundle.PIN and not bundle._verify_assets(staged.resolve()):
            raise ValueError("Archive does not match the per-file release pins")
        files = {}
        for path in sorted(staged.rglob("*")):
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Unexpected link in staged web assets")
            if path.is_file():
                files[path.relative_to(staged).as_posix()] = read(path, stage_web.MAX_BYTES)
    data = read(archive, stage_web.MAX_BYTES)
    if digest(data) != pin.sha256:
        raise ValueError("Archive changed during staging")
    if files.pop(".release-sha256", b"").strip() != pin.sha256.encode("ascii"):
        raise ValueError("Incorrect web release marker")
    assets = bundle._ASSETS
    if pin != bundle.PIN:
        # Derive pins from the authenticated ZIP, never from mutable staged files.
        with zipfile.ZipFile(io.BytesIO(data)) as pack:
            assets = {e.filename: digest(pack.read(e)) for e in pack.infolist() if not e.is_dir()}
        required = ("index.html", "host.js", "LICENSE", "NOTICE", "legal/THIRD-PARTY-NOTICES.txt")
        if not all(files.get(name) for name in required):
            raise ValueError("Incomplete shared web release")
    if {name: digest(value) for name, value in files.items()} != assets:
        raise ValueError("Staged assets differ from per-file release pins")
    files[".release-sha256"] = (pin.sha256 + "\n").encode("ascii")
    return {WEB + name: value for name, value in files.items()}, data, assets


def _kit_bundle(source, pin, assets):
    """Render only the two static pin declarations in the verified kit copy of bundle.py."""
    lines = source.decode("utf-8").splitlines(keepends=True)
    declarations = {
        "PIN": "PIN: Optional[Release] = Release({!r}, {!r})\n".format(*pin),
        "_ASSETS": "_ASSETS = " + json.dumps(assets, sort_keys=True, indent=4) + "\n",
    }
    # NEWLINE ends a logical statement, including multiline literals on Python 3.7.
    tokens = tokenize.tokenize(io.BytesIO(source).readline)
    spans = []
    for token in tokens:
        start, column = token.start
        if column == 0 and token.type == tokenize.NAME and token.string in declarations:
            end = next(t for t in tokens if t.type == tokenize.NEWLINE)
            spans.append((start - 1, end.end[0], token.string))
    if [name for _, _, name in spans] != list(declarations):
        raise ValueError("Unexpected SDK release declarations")
    for start, end, name in reversed(spans):
        lines[start:end] = [declarations[name]]
    return "".join(lines).encode("utf-8")


def _package(wheels, archive, service, service_sha256, service_licenses, web_sha256):
    pin = web_release(archive, web_sha256)
    files, raw_archive, assets = _web_payload(archive, pin)
    distributions = {}
    for wheel in wheels:
        data = read(wheel, MAX_WHEEL)
        dist, version, payload = _wheel(data)
        if dist in distributions or set(files).intersection(payload):
            raise ValueError("Duplicate wheel or path")
        distributions[dist] = {"version": version, "sha256": digest(data)}
        files.update(payload)
    hosts = sorted(HOSTS[dist][0] for dist in distributions if dist in HOSTS)
    if SDK not in distributions or not hosts:
        raise ValueError("Expected the DCC Buddy SDK and at least one host")
    for adapter in set(distributions).intersection(ADAPTERS):
        if adapter[len("auroraview-") :] not in hosts:
            raise ValueError("Adapter does not match a selected host")
    for name in (
        "bundle.py",
        "motion_archive.py",
        "installer.py",
        "desktop.py",
        "run_input.py",
        "surface.py",
        "web_bridge.py",
    ):
        if files["python/dcc_assistant_host/" + name] != read(
            ROOT / "src/dcc_assistant_host" / name
        ):
            raise ValueError("Rebuild SDK wheel after source changes: " + name)
    if pin != bundle.PIN:
        module = "python/dcc_assistant_host/bundle.py"
        files[module] = _kit_bundle(files[module], pin, assets)
    if "unreal" in hosts:
        files["unreal/" + pin.filename] = raw_archive
    native = None
    if service is not None:
        if service.name != SERVICE or not service_licenses:
            raise ValueError("Provide the Windows service and its license directory")
        data = read(service)
        if digest(data) != service_sha256:
            raise ValueError("Unexpected service digest")
        native = {"name": SERVICE, "sha256": service_sha256}
        files[NATIVE + SERVICE] = data
        files[NATIVE + ".service-sha256"] = (service_sha256 + "\n").encode("ascii")
        for name in ("LICENSE", "NOTICE", "THIRD-PARTY-NOTICES.txt"):
            source = service_licenses / name
            if name == "LICENSE" or source.exists():
                files["licenses/desktop/" + name] = read(source)
    elif service_sha256 or service_licenses:
        raise ValueError("Unexpected service options for a desktop-only kit")
    files["installer.py"] = files["python/dcc_assistant_host/installer.py"]
    # The quickstart lives at docs/quickstart.md in the checkout (where its
    # sibling links resolve) and at the kit root (where the guides move under
    # docs/). Repoint the in-kit guide link so both locations work.
    quickstart = read(ROOT / "docs/quickstart.md").decode("utf-8")
    files["README.md"] = (
        quickstart.replace("](core-runtime.md#", "](docs/core-runtime.md#")
        .replace("](core-runtime.md)", "](docs/core-runtime.md)")
        .replace("](auroraview-runtime.md)", "](docs/auroraview-runtime.md)")
        .encode("utf-8")
    )
    files["docs/installer.md"] = read(ROOT / "docs/installer.md")
    files["docs/core-runtime.md"] = read(ROOT / "docs/core-runtime.md")
    files["docs/auroraview-runtime.md"] = read(ROOT / "docs/auroraview-runtime.md")
    files["integration-lock.json"] = read(ROOT / "integration-lock.json")
    files["launch/environment.ps1"] = read(ROOT / "launch/environment.ps1")
    files["launch/entry.py"] = read(ROOT / "launch/entry.py")
    files["launch/check_environment.py"] = read(ROOT / "tools/check_environment.py")
    files["launch/auroraview_release.py"] = read(ROOT / "tools/auroraview_release.py")
    for host in hosts:
        files["launch/open_" + host + ".py"] = (
            "from pathlib import Path\nimport runpy\n\n"
            "runpy.run_path(str(Path(__file__).with_name('entry.py')), "
            f"init_globals={{'DCC_BUDDY_HOST': '{host}'}})\n"
        ).encode("ascii")
    lock = json.loads(files["integration-lock.json"])
    metadata = {
        "channel": _channel(lock),
        "version": __version__,
        "hosts": hosts,
        "distributions": distributions,
        "web": pin._asdict(),
        "service": native,
        "files": {name: digest(value) for name, value in files.items()},
    }
    files["manifest.json"] = json.dumps(metadata, sort_keys=True, indent=2).encode("utf-8")
    return files, metadata


def build(
    wheels,
    archive,
    output,
    service=None,
    service_sha256=None,
    service_licenses=None,
    *,
    web_sha256=None,
):
    files, meta = _package(wheels, archive, service, service_sha256, service_licenses, web_sha256)
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = "DCC-Buddy/"
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        temp = Path(scratch) / "kit.zip"
        with zipfile.ZipFile(temp, "x") as writer:
            for name, payload in sorted(files.items()):
                info = zipfile.ZipInfo(prefix + name, (2000, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                writer.writestr(info, payload, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(temp) as reader:
            for name, payload in files.items():
                if reader.read(prefix + name) != payload:
                    raise ValueError("Archive failed round-trip validation")
        built = read(temp)
        with output.open("xb") as stream:
            stream.write(built)
    return {
        "archive": output.name,
        "sha256": digest(built),
        "manifest_sha256": digest(files["manifest.json"]),
        "installer_sha256": digest(files["installer.py"]),
        "files": len(meta["files"]),
        "hosts": meta["hosts"],
        "web": meta["web"],
        "service": meta["service"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True, action="append", dest="wheels")
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--web-sha256", help="Reviewed web SHA-256 for a non-default ZIP")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--service", type=Path)
    parser.add_argument("--service-sha256")
    parser.add_argument("--service-licenses", type=Path)
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
