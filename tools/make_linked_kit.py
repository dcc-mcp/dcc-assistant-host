"""Derive a Desktop-linked Qt kit from an extracted, manifest-pinned offline kit."""

import argparse
import io
import json
import os
import stat
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import build_kit  # noqa: E402

from dcc_assistant_host import bundle, installer  # noqa: E402

SDK = installer.SDK
WEB_LICENSE = "licenses/dcc-assistant-web/"
digest = build_kit.digest


def _read(package, name):
    """Recheck the bytes actually used, even after verifying the entire source."""
    data = installer._read(package.root / name, 4 * 1024 * 1024)
    if digest(data) != package.files.get(name):
        raise ValueError("Source file changed: " + name)
    return data


def _source_pins(package):
    web = package.meta.get("web")
    if (
        package.linked
        or not isinstance(web, dict)
        or not isinstance(package.meta.get("hosts"), list)
    ):
        raise ValueError("Expected a full offline kit with reviewed web pins")
    assets = installer._web_assets(_read(package, SDK + "bundle.py"), web)
    inventory = {
        name[len(installer.WEB) :]: value
        for name, value in package.files.items()
        if name.startswith(installer.WEB) and name != installer.MARKER
    }
    if assets != inventory:
        raise ValueError("Offline web assets disagree with the SDK file pins")
    release = bundle.Release(web["version"], web["sha256"])
    if "unreal" in package.meta["hosts"]:
        if package.files.get("unreal/" + release.filename) != release.sha256:
            raise ValueError("Unreal archive differs from the SDK release")
    return release, assets


def _payload(package, hosts):
    release, assets = _source_pins(package)
    available = set(package.meta["hosts"]) & installer.LINKED_HOSTS.keys()
    selected = sorted(available if hosts is None else set(hosts))
    if not selected or not set(selected) <= available:
        raise ValueError("Select available Qt hosts only (maya, houdini, 3dsmax)")

    # Preserve the source's actual adapter and transport code. Only update the
    # linked loader, launch helper, installer and standalone warm-up entry from this checkout.
    runtime = ROOT / "src/dcc_assistant_host"
    setup = build_kit.read(runtime / "installer.py")
    files = {
        "installer.py": setup,
        SDK + "installer.py": setup,
        # Declare the loader choice without filesystem probes on the DCC UI thread.
        # The release marker, ZIP and asset checks remain mandatory on the worker.
        SDK + "bundle.py": build_kit._kit_bundle(
            build_kit.read(runtime / "bundle.py"), release, assets
        )
        + b"\nLINKED_KIT = True\n",
        SDK + "desktop_ui.py": build_kit.read(runtime / "desktop_ui.py"),
        SDK + "launch_protocol.py": build_kit.read(runtime / "launch_protocol.py"),
        installer.PREWARM: build_kit.read(ROOT / "tools/prewarm_desktop_ui.py"),
        installer.LINKED_MARKER: (release.sha256 + "\n").encode("ascii"),
    }
    names = set(package.files) | {WEB_LICENSE + name for name in assets}
    for name in installer._linked_files(selected, names):
        if name in files:
            continue
        source = name
        if name.startswith(WEB_LICENSE):
            source = installer.WEB + name[len(WEB_LICENSE) :]
        if source not in package.files:
            raise ValueError("Missing required Qt kit file: " + source)
        files[name] = _read(package, source)
    installer._inventory(files)
    meta = {
        "channel": installer.LINKED_CHANNEL,
        "source_manifest_sha256": package.pin,
        "version": package.meta["version"],
        "hosts": selected,
        "web": release._asdict(),
        "assets_sha256": installer._assets_digest(assets),
        "service": None,
        "files": {name: digest(data) for name, data in files.items()},
    }
    installer._check_linked(meta, meta["files"])
    if installer._web_assets(files[SDK + "bundle.py"], meta["web"]) != assets:
        raise ValueError("Generated SDK web inventory mismatch")
    files[installer.MANIFEST] = json.dumps(meta, sort_keys=True, indent=2).encode("utf-8")
    return files, meta


def _archive(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as writer:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo("DCC-Buddy/" + name, (2000, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            writer.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(output) as reader:
        for name, data in files.items():
            if reader.read("DCC-Buddy/" + name) != data:
                raise ValueError("Linked ZIP round-trip mismatch")
    return output.getvalue()


def build(source, manifest_sha256, output, hosts=None):
    source, _ = installer._local_directory(source)
    output = Path(output)
    parent, _ = installer._local_directory(output.parent)
    installer._inventory([output.name])
    if output.suffix.lower() != ".zip" or source == parent or source in parent.parents:
        raise ValueError("Choose a new ZIP outside the source kit")
    if any(os.path.lexists(str(p / installer.RECEIPT)) for p in (parent, *parent.parents)):
        raise ValueError("Refusing to write into a managed installation")
    package = installer.Package(source, manifest_sha256)
    package.verify()
    files, meta = _payload(package, hosts)
    data = _archive(files)
    with (parent / output.name).open("xb") as stream:
        stream.write(data)
    return {
        "archive": output.name,
        "sha256": digest(data),
        "manifest_sha256": digest(files[installer.MANIFEST]),
        "installer_sha256": digest(files["installer.py"]),
        "source_manifest_sha256": package.pin,
        "web": meta["web"],
        "hosts": meta["hosts"],
        "files": len(meta["files"]),
        "bytes": len(data),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True, help="Extracted full DCC-Buddy root")
    parser.add_argument("--manifest-sha256", required=True, help="Trusted original manifest digest")
    parser.add_argument("--output", type=Path, required=True, help="New linked kit ZIP")
    parser.add_argument(
        "--host",
        choices=sorted(installer.LINKED_HOSTS),
        action="append",
        dest="hosts",
        help="Repeat to select hosts. Defaults to available Qt hosts",
    )
    try:
        result = build(**vars(parser.parse_args()))
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
