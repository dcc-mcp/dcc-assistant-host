"""Self-contained standard-library entry point for an offline DCC Buddy ZIP."""

from __future__ import print_function

import argparse
import hashlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path

MAX_OUTER_MEMBERS = 16
MAX_INNER_MEMBERS = 32768
MAX_MEMBER_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
OUTER_FILES = frozenset(
    ("__main__.py", "distribution.json", "installer.py", "release.json", "INSTALL.md")
)
HEX = re.compile(r"^[0-9a-fA-F]{64}$")
DEVICE = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(?:\.|$)", re.I)
INVALID = set('<>:"\\|?*\x00')


def fail(message):
    raise ValueError(message)


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha_file(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def json_object(data, label):
    try:
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_bad_number
        )
    except (UnicodeDecodeError, ValueError) as error:
        fail("Invalid {}: {}".format(label, error))
    if not isinstance(value, dict):
        fail("{} must be an object".format(label))
    return value


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            fail("Duplicate JSON key: {}".format(key))
        result[key] = value
    return result


def _bad_number(value):
    fail("Invalid JSON number: {}".format(value))


def digest(value, label="digest"):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        fail("Invalid {}".format(label))
    return value.lower()


def safe_member(name, label):
    if not isinstance(name, str) or not name or len(name) > 1024 or "\\" in name or "\x00" in name:
        fail("Unsafe {} member".format(label))
    if name.startswith("/") or name.startswith("./") or re.match(r"^[A-Za-z]:", name):
        fail("Absolute {} member".format(label))
    parts = name.split("/")
    if any(
        not part
        or part in (".", "..")
        or not part.isprintable()
        or any(c in INVALID for c in part)
        or DEVICE.match(part)
        for part in parts
    ):
        fail("Unsafe {} member".format(label))
    return unicodedata.normalize("NFC", name).casefold()


def zip_entries(blob, label, max_members):
    if len(blob) > MAX_ARCHIVE_BYTES:
        fail("{} is too large".format(label))
    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
        infos = archive.infolist()
    except (OSError, zipfile.BadZipFile) as error:
        fail("Invalid {}: {}".format(label, error))
    if len(infos) > max_members:
        fail("Too many {} members".format(label))
    if sum(info.file_size for info in infos) > MAX_ARCHIVE_BYTES:
        fail("{} expands beyond the size limit".format(label))
    seen = {}
    for info in infos:
        key = safe_member(info.filename, label)
        if key in seen:
            fail("Duplicate {} member".format(label))
        seen[key] = info.filename
        mode = (info.external_attr >> 16) & 0xF000
        if info.is_dir() or mode == stat.S_IFLNK or (mode and mode != stat.S_IFREG):
            fail("Directory or link in {}: {}".format(label, info.filename))
        if info.file_size > MAX_MEMBER_BYTES:
            fail("{} member is too large: {}".format(label, info.filename))
        if info.compress_size > MAX_ARCHIVE_BYTES:
            fail("{} member is too large: {}".format(label, info.filename))
    return archive, infos


def read_receipt(raw):
    receipt = json_object(raw, "receipt")
    for field in (
        "archive",
        "sha256",
        "manifest_sha256",
        "installer_sha256",
        "files",
        "hosts",
        "web",
    ):
        if field not in receipt:
            fail("Receipt is missing {}".format(field))
    if (
        not isinstance(receipt["archive"], str)
        or Path(receipt["archive"]).name != receipt["archive"]
    ):
        fail("Receipt archive must be a basename")
    digest(receipt["sha256"], "archive SHA-256")
    digest(receipt["manifest_sha256"], "manifest SHA-256")
    digest(receipt["installer_sha256"], "installer SHA-256")
    if type(receipt["files"]) is not int or not 0 < receipt["files"] <= MAX_INNER_MEMBERS:
        fail("Invalid receipt file count")
    if (
        not isinstance(receipt["hosts"], list)
        or not receipt["hosts"]
        or any(not isinstance(h, str) for h in receipt["hosts"])
    ):
        fail("Invalid receipt hosts")
    web = receipt["web"]
    if not isinstance(web, dict) or not isinstance(web.get("version"), str):
        fail("Invalid receipt web record")
    digest(web.get("sha256"), "web SHA-256")
    if (
        "service" in receipt
        and receipt["service"] is not None
        and not isinstance(receipt["service"], dict)
    ):
        fail("Invalid receipt service")
    return receipt


def validate_inner(archive_path, receipt, archive_blob=None):
    raw = archive_blob if archive_blob is not None else archive_path.read_bytes()
    if sha_bytes(raw) != receipt["sha256"]:
        fail("Inner archive SHA-256 mismatch")
    inner, infos = zip_entries(raw, "inner", MAX_INNER_MEMBERS)
    names = {info.filename for info in infos}
    prefix = "DCC-Buddy/"
    if any(not name.startswith(prefix) or name == prefix for name in names):
        fail("Inner archive must contain only DCC-Buddy files")
    manifest_name = prefix + "manifest.json"
    if manifest_name not in names:
        fail("Inner manifest is missing")
    manifest_raw = inner.read(manifest_name)
    if sha_bytes(manifest_raw) != receipt["manifest_sha256"]:
        fail("Inner manifest SHA-256 mismatch")
    meta = json_object(manifest_raw, "manifest")
    files = meta.get("files")
    if not isinstance(files, dict) or len(files) != receipt["files"]:
        fail("Manifest file inventory does not match receipt")
    for name, expected in files.items():
        if (
            not isinstance(name, str)
            or not name
            or name.startswith("/")
            or name.startswith("DCC-Buddy/")
        ):
            fail("Invalid manifest path")
        safe_member(name, "manifest")
        full = prefix + name
        if full not in names:
            fail("Manifest member is missing: {}".format(name))
        digest(expected, "manifest file SHA-256")
        data = inner.read(full)
        if len(data) > MAX_MEMBER_BYTES or sha_bytes(data) != expected.lower():
            fail("Manifest file digest mismatch: {}".format(name))
    if len(names) != len(files) + 1:
        fail("Inner archive has unlisted members")
    installer_name = prefix + "installer.py"
    if sha_bytes(inner.read(installer_name)) != receipt["installer_sha256"]:
        fail("Installer SHA-256 mismatch")
    if meta.get("web") != receipt["web"]:
        fail("Manifest and receipt web records differ")
    if meta.get("hosts") != receipt["hosts"]:
        fail("Manifest and receipt hosts differ")
    receipt_service = receipt.get("service")
    if meta.get("service") != receipt_service:
        if not (receipt_service is None and meta.get("service") is None):
            fail("Manifest and receipt service records differ")
    channel = meta.get("channel")
    if not isinstance(channel, str) or not channel:
        fail("Manifest channel is missing")
    if channel == "dcc-buddy/linked-ui/v1" and "source_manifest_sha256" not in meta:
        fail("Linked manifest source pin is missing")
    distribution = (
        "linked"
        if channel == "dcc-buddy/linked-ui/v1"
        else ("standalone" if meta.get("service") is not None else "desktop")
    )
    return {"raw": raw, "manifest": manifest_raw, "meta": meta, "distribution": distribution}


def validate_outer(path):
    if path.suffix.lower() != ".zip":
        fail("Distribution path must be a ZIP")
    raw = path.read_bytes()
    outer, infos = zip_entries(raw, "outer", MAX_OUTER_MEMBERS)
    names = {info.filename for info in infos}
    archive_name = None
    for info in infos:
        if info.filename.endswith(".zip"):
            if archive_name is not None:
                fail("Outer archive contains multiple inner ZIPs")
            archive_name = info.filename
    required = OUTER_FILES | {archive_name} if archive_name else OUTER_FILES
    if names != required or archive_name is None:
        fail("Outer archive inventory mismatch")
    for info in infos:
        outer.read(info)
    receipt = read_receipt(outer.read("release.json"))
    if archive_name != receipt["archive"]:
        fail("Outer and receipt archive names differ")
    installer = outer.read("installer.py")
    if sha_bytes(installer) != receipt["installer_sha256"]:
        fail("Outer installer SHA-256 mismatch")
    metadata = json_object(outer.read("distribution.json"), "distribution metadata")
    receipt_hash = sha_bytes(
        (json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    )
    if (
        metadata.get("archive") != receipt["archive"]
        or metadata.get("manifest_sha256") != receipt["manifest_sha256"]
        or metadata.get("receipt_sha256") != receipt_hash
    ):
        fail("Distribution metadata does not match receipt")
    inner = validate_inner(Path(archive_name), receipt, outer.read(archive_name))
    if metadata.get("distribution") != inner["distribution"]:
        fail("Distribution metadata mode does not match manifest")
    inner["outer_raw"] = raw
    inner["receipt"] = receipt
    inner["installer"] = installer
    inner["distribution"] = metadata.get("distribution", inner["distribution"])
    return inner


def outer_path():
    value = sys.argv[0] or __file__
    path = Path(value).resolve()
    if path.suffix.lower() != ".zip" or not path.is_file() or path.is_symlink():
        fail("Run this entry point from a distribution ZIP")
    return path


def load_installer(data):
    namespace = {"__file__": "installer.py", "__name__": "dcc_buddy_distribution_installer"}
    code = compile(data, "installer.py", "exec")
    exec(code, namespace, namespace)
    return namespace


def default_prefix():
    root = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    if not root:
        root = os.path.expanduser("~/.local/share")
    return str(Path(root) / "DCC-Buddy")


def prefix_args(args):
    return str(Path(args.prefix or default_prefix()).resolve())


def run_installer(inner, command, prefix):
    installer = load_installer(inner["installer"])
    if command == "install":
        source_root = None
        try:
            with tempfile.TemporaryDirectory(
                prefix=".dcc-buddy-distribution-", dir=str(Path(prefix).parent)
            ) as scratch:
                source_root = Path(scratch) / "DCC-Buddy"
                source_root.mkdir()
                archive, _ = zip_entries(inner["raw"], "inner", MAX_INNER_MEMBERS)
                for info in archive.infolist():
                    relative = info.filename[len("DCC-Buddy/") :]
                    target = source_root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as stream:
                        stream.write(archive.read(info))
                package = installer["Package"](source_root, inner["receipt"]["manifest_sha256"])
                package.verify()
                prefix_path, exists = installer["_local_directory"](prefix, allow_new=True)
                installer["_private_prefix"](prefix_path, exists)
                slots = installer["_owned"](prefix_path) if exists else {}
                old_current = slots.get("current")
                if package.pin != old_current:
                    slots = installer["_switch"](prefix_path, slots, package)
                else:
                    package.verify()
                return {
                    "action": "installed"
                    if not exists
                    else ("unchanged" if package.pin == old_current else "upgraded"),
                    "prefix": str(prefix_path),
                    "current": slots.get("current"),
                    "previous": slots.get("previous"),
                }
        finally:
            pass
    prefix_path, exists = installer["_local_directory"](prefix, allow_new=False)
    installer["_private_prefix"](prefix_path, exists)
    slots = installer["_owned"](prefix_path)
    if command == "doctor":
        caches = installer["_verify_slots"](prefix_path, slots)
        return {
            "action": "healthy",
            "prefix": str(prefix_path),
            "current": slots["current"],
            "previous": slots.get("previous"),
            "cache_files": sum(len(x) for x in caches.values()),
        }
    if command == "rollback":
        if "previous" not in slots:
            fail("No previous DCC Buddy installation")
        updated = installer["_switch"](prefix_path, slots, None)
        return {"action": "rolled_back", "prefix": str(prefix_path), **updated}
    if command == "uninstall":
        installer["_uninstall"](prefix_path, slots)
        return {
            "action": "uninstalled",
            "prefix": str(prefix_path),
            "current": None,
            "previous": None,
        }
    fail("Unknown command")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("command", choices=("verify", "install", "doctor", "rollback", "uninstall"))
    parser.add_argument("--prefix")
    parser.add_argument("--manifest-sha256")
    args = parser.parse_args(argv)
    try:
        inner = validate_outer(outer_path())
        receipt = inner["receipt"]
        if (
            args.manifest_sha256
            and args.manifest_sha256.lower() != receipt["manifest_sha256"].lower()
        ):
            fail("Manifest pin does not match this distribution")
        if args.command == "verify":
            print(
                json.dumps(
                    {
                        "verified": True,
                        "distribution": inner["distribution"],
                        "web_sha256": receipt["web"]["sha256"],
                        "manifest_sha256": receipt["manifest_sha256"],
                        "archive_sha256": receipt["sha256"],
                        "hosts": receipt["hosts"],
                    },
                    sort_keys=True,
                )
            )
            return 0
        if not args.prefix and args.command in ("install", "doctor", "rollback", "uninstall"):
            args.prefix = default_prefix()
        result = run_installer(inner, args.command, prefix_args(args))
        result.update(distribution=inner["distribution"], web_sha256=receipt["web"]["sha256"])
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        print("DCC Buddy distribution: {}".format(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
