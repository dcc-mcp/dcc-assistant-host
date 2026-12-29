"""Read-only checks for an installed kit. Run with python -I -S -B."""

import argparse
import importlib.util
import json
import os
import re
import shutil
import struct
import sys
from pathlib import Path

# Use the installer that shipped with this tool, never a module from --kit.
_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / (
    "installer.py"
    if Path(__file__).parent.name == "launch"
    else "src/dcc_assistant_host/installer.py"
)
_SPEC = importlib.util.spec_from_file_location("_buddy_inspector", str(_SCRIPT))
installer = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(installer)

# Load only the reviewed sibling, never a verifier from a supplied module root.
_AV_SPEC = importlib.util.spec_from_file_location(
    "_buddy_auroraview_release", Path(__file__).with_name("auroraview_release.py")
)
av = importlib.util.module_from_spec(_AV_SPEC)
_AV_SPEC.loader.exec_module(av)

HOSTS = {
    "maya": ("maya_assistant", "plug_ins/maya_ai_assistant_plugin.py"),
    "houdini": ("houdini_assistant", "houdini/python_panels/DccAssistant.pypanel"),
    "3dsmax": ("max_assistant", "3dsmax/DccMcpAssistant.mcr"),
    "blender": ("blender_assistant", "blender_manifest.toml"),
    "unreal": ("unreal_assistant", "resources/Content/Python/dcc_buddy_unreal.py"),
}


def _desktop_descriptor():
    home = os.environ.get("CUEMESH_HOME")
    if not home:
        user = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        if not user:
            return "unknown"
        home = Path(user) / ".dcc-buddy" / "cuemesh"
    path = Path(home) / "run" / "assistant-v1.json"
    try:
        value = installer._object(installer._read(path, 4096))
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError, RecursionError):
        return "invalid"
    version = value.get("version")
    address = value.get("endpoint")
    if type(version) is not int or version != 1 or not isinstance(address, str):
        return "invalid"
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/assistant/v1", address)
    return "available" if match and int(match[1]) <= 65535 else "invalid"


def _find_import(roots, name):
    """Return the first package dir or shadowing .py file Python would resolve."""
    for root in roots:
        package = root / name
        if (package / "__init__.py").is_file():
            return package
        module_file = root / (name + ".py")
        if module_file.is_file():
            return module_file
    return None


def _module(roots, name):
    found = _find_import(roots, name)
    return found if found is not None and found.is_dir() else None


def _extension(roots, name):
    """Check the actual extension at the first import location without loading a DLL."""
    folder = _module(roots, name)
    if not folder:
        return "missing"
    path = folder / "_core.pyd"
    try:
        installer._plain(path)
        with path.open("rb") as stream:
            header = stream.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                return "invalid"
            stream.seek(struct.unpack_from("<I", header, 60)[0])
            return "win_amd64" if stream.read(6) == b"PE\0\0\x64\x86" else "invalid"
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "invalid"


def _auroraview(roots, host, target_python):
    """Inspect only the first package Python would resolve, without importing it."""
    folder = _find_import(roots, "auroraview")
    if not folder:
        return {"auroraViewCompatibility": "missing"}
    if folder.is_file():
        return {"auroraViewCompatibility": "shadowed"}

    def read(name, limit):
        path = folder.parent / name
        installer._local_directory(path.parent)
        return installer._read(path, limit)

    if host in ("maya", "houdini"):
        try:
            missing = av.missing_adapter_apis(read("auroraview/adapter/__init__.py", 256 * 1024))
        except (OSError, ValueError, SyntaxError, RecursionError):
            return {"auroraViewCompatibility": "unreadable_adapter"}
        if missing:
            return {
                "auroraViewCompatibility": "missing_adapter_apis",
                "auroraViewMissingApis": missing,
            }
    try:
        tag = av.installed_tag(read)
    except (OSError, ValueError):
        return {"auroraViewCompatibility": "unverified_release"}
    status = "target_required"
    if target_python is not None:
        status = "compatible" if av.TARGETS.get(target_python) == tag else "wrong_abi"
    return {
        "auroraViewCompatibility": status,
        "auroraViewVersion": av.VERSION,
        "auroraViewAbi": tag,
    }


def diagnose(kit, host, mode, module_roots=(), manifest_sha256=None, target_python=None):
    """Expose categories only. A valid descriptor does not imply a live service."""
    kit = Path(kit)
    if kit.name != "current" or host not in HOSTS or mode not in ("desktop", "standalone"):
        raise ValueError("Invalid kit slot, host or mode")
    package = installer.verified_current(kit.parent, manifest_sha256)
    modules = [kit / "python"] + [Path(path) for path in module_roots]
    module, entry = HOSTS[host]
    required = [
        "launch/open_" + host + ".py",
        "python/" + module + "/__init__.py",
        "python/" + module + "/" + entry,
    ]
    if host != "unreal":
        required.append("python/auroraview_" + host + "/__init__.py")
    bundled = installer.SERVICE in package.files
    checks = {
        "entrypoints": "available" if all(p in package.files for p in required) else "missing",
        "service": "available" if mode == "desktop" or bundled else "missing",
        "brokerDescriptor": _desktop_descriptor(),
        "dccAdapter": "available" if _module(modules, "dcc_mcp_" + host) else "missing",
        "coreExtension": _extension(modules, "dcc_mcp_core"),
        "gatewayCommand": "available" if shutil.which("dcc-mcp-server") else "unknown",
        "providerCommand": "available" if shutil.which("claude") else "unknown",
    }
    if host == "unreal":
        checks["unrealDockPlugin"] = "unknown"
    else:
        checks["auroraViewExtension"] = _extension(modules, "auroraview")
        checks.update(_auroraview(modules, host, target_python))
    if host in ("maya", "houdini", "3dsmax"):
        checks["qtpy"] = "available" if _module(modules, "qtpy") else "unknown"
        checks["pysideBindings"] = [n for n in ("PySide2", "PySide6") if _module(modules, n)]
    if mode == "desktop":
        # Desktop is a separate process. A linked kit needs no bundled executable.
        del checks["service"]
    if checks["brokerDescriptor"] == "missing" and mode == "standalone":
        checks["brokerDescriptor"] = "on_demand"
    return {
        "schema": "dcc-buddy-environment-check/1",
        "host": host,
        "mode": mode,
        "integrity": "release" if manifest_sha256 else "local_receipt",
        "webSha256": package.web_pin,
        "checks": checks,
        "runtimeVerified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--kit", type=Path, required=True, help="Absolute path to the installed current slot"
    )
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("--mode", choices=("desktop", "standalone"), default="desktop")
    parser.add_argument(
        "--module-root", dest="module_roots", type=Path, action="append", default=[]
    )
    parser.add_argument("--manifest-sha256", help="Trusted manifest hash supplied with the release")
    parser.add_argument("--target-python", choices=sorted(av.TARGETS), help="Host CPython version")
    parser.add_argument(
        "--require-auroraview",
        choices=(av.VERSION,),
        help="Fail unless the first AuroraView package matches the reviewed Win64 runtime",
    )
    args = parser.parse_args(argv)
    strict = vars(args).pop("require_auroraview")
    if strict and (not args.target_python or args.host == "unreal"):
        parser.error("--require-auroraview requires a Python AuroraView host and --target-python")
    try:
        result = diagnose(**vars(args))
    except (ValueError, OSError, RecursionError):
        print(json.dumps({"error": "Invalid or changed DCC Buddy installation"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    if strict and result["checks"]["auroraViewCompatibility"] != "compatible":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
