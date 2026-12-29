"""Build a deterministic self-installing DCC Buddy distribution ZIP."""

from __future__ import print_function

import argparse
import hashlib
import io
import json
import stat
import sys
import unicodedata
import zipfile
from pathlib import Path

MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
MAX_MEMBER_BYTES = 512 * 1024 * 1024
MAX_INNER_MEMBERS = 32768
HEX = set("0123456789abcdefABCDEF")
INVALID = set('<>:"\\|?*\x00')


def fail(message):
    raise ValueError(message)


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def plain_file(path, label):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_symlink():
        fail("{} must be one regular non-link file".format(label))
    return info


def unique_json(items):
    result = {}
    for key, value in items:
        if key in result:
            fail("Duplicate JSON key: {}".format(key))
        result[key] = value
    return result


def load_json(path, label):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_json)
    except (OSError, UnicodeError, ValueError) as error:
        fail("Invalid {}: {}".format(label, error))
    if not isinstance(value, dict):
        fail("{} must be an object".format(label))
    return value


def digest(value, label):
    if not isinstance(value, str) or len(value) != 64 or any(ch not in HEX for ch in value):
        fail("Invalid {}".format(label))
    return value.lower()


def safe_member(name, label):
    if not isinstance(name, str) or not name or len(name) > 1024 or "\\" in name or "\x00" in name:
        fail("Unsafe {} member".format(label))
    if (
        name.startswith("/")
        or name.startswith("./")
        or (len(name) > 1 and name[1] == ":" and name[0].isalpha())
    ):
        fail("Absolute {} member".format(label))
    for part in name.split("/"):
        if (
            not part
            or part in (".", "..")
            or not part.isprintable()
            or any(ch in INVALID for ch in part)
        ):
            fail("Unsafe {} member".format(label))
        stem = part.rstrip(" .").casefold()
        if stem in ("con", "prn", "aux", "nul", "conin$", "conout$"):
            fail("Unsafe device member")
        if len(stem) >= 4 and stem[:3] in ("com", "lpt") and stem[3] in "0123456789":
            fail("Unsafe device member")
    return unicodedata.normalize("NFC", name).casefold()


def zip_members(raw, label):
    if len(raw) > MAX_ARCHIVE_BYTES:
        fail("{} is too large".format(label))
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        infos = archive.infolist()
    except (OSError, zipfile.BadZipFile) as error:
        fail("Invalid {}: {}".format(label, error))
    if len(infos) > MAX_INNER_MEMBERS:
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
            fail("Directory or link in {}".format(label))
        if info.file_size > MAX_MEMBER_BYTES:
            fail("{} member is too large".format(label))
    return archive, infos


def receipt_check(receipt, archive_name):
    required = ("archive", "sha256", "manifest_sha256", "installer_sha256", "files", "hosts", "web")
    if any(key not in receipt for key in required):
        fail("Receipt is missing a required field")
    if receipt["archive"] != archive_name or Path(archive_name).name != archive_name:
        fail("Receipt archive name mismatch")
    for key in ("sha256", "manifest_sha256", "installer_sha256"):
        digest(receipt[key], key)
    if type(receipt["files"]) is not int or not 0 < receipt["files"] <= MAX_INNER_MEMBERS:
        fail("Invalid receipt file count")
    if (
        not isinstance(receipt["hosts"], list)
        or not receipt["hosts"]
        or any(not isinstance(h, str) for h in receipt["hosts"])
    ):
        fail("Invalid receipt hosts")
    if not isinstance(receipt["web"], dict) or not isinstance(receipt["web"].get("version"), str):
        fail("Invalid receipt web record")
    digest(receipt["web"].get("sha256"), "web SHA-256")
    if (
        "service" in receipt
        and receipt["service"] is not None
        and not isinstance(receipt["service"], dict)
    ):
        fail("Invalid receipt service")


def validate_inner(raw, receipt):
    if sha_bytes(raw) != receipt["sha256"]:
        fail("Inner archive SHA-256 mismatch")
    archive, infos = zip_members(raw, "inner")
    prefix = "DCC-Buddy/"
    names = {info.filename for info in infos}
    if any(not name.startswith(prefix) or name == prefix for name in names):
        fail("Inner archive must contain only DCC-Buddy files")
    manifest_name = prefix + "manifest.json"
    if manifest_name not in names:
        fail("Inner manifest missing")
    manifest_raw = archive.read(manifest_name)
    if sha_bytes(manifest_raw) != receipt["manifest_sha256"]:
        fail("Manifest digest differs from receipt")
    manifest = json.loads(manifest_raw.decode("utf-8"), object_pairs_hook=unique_json)
    files = manifest.get("files")
    if not isinstance(files, dict) or len(files) != receipt["files"]:
        fail("Manifest file count differs from receipt")
    for name, expected in files.items():
        if not isinstance(name, str) or name.startswith("DCC-Buddy/") or name.startswith("/"):
            fail("Invalid manifest path")
        safe_member(name, "manifest")
        if (
            prefix + name not in names
            or digest(expected, "manifest file digest") != expected.lower()
        ):
            fail("Manifest inventory mismatch")
        data = archive.read(prefix + name)
        if len(data) > MAX_MEMBER_BYTES or sha_bytes(data) != expected.lower():
            fail("Manifest file digest mismatch: {}".format(name))
    if len(names) != len(files) + 1:
        fail("Inner archive contains unlisted members")
    if sha_bytes(archive.read(prefix + "installer.py")) != receipt["installer_sha256"]:
        fail("Installer digest differs from receipt")
    if manifest.get("web") != receipt["web"] or manifest.get("hosts") != receipt["hosts"]:
        fail("Manifest and receipt release fields differ")
    if manifest.get("service") != receipt.get("service"):
        fail("Manifest and receipt service fields differ")
    channel = manifest.get("channel")
    if not isinstance(channel, str) or not channel:
        fail("Manifest channel missing")
    if channel == "dcc-buddy/linked-ui/v1":
        if "source_manifest_sha256" not in manifest:
            fail("Linked source manifest missing")
        distribution = "linked"
    else:
        distribution = "standalone" if manifest.get("service") is not None else "desktop"
    return manifest, distribution


def deterministic_entry(name, data):
    info = zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info, data


def canonical_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def install_text():
    return (
        "# DCC Buddy offline distribution\n\n"
        "Run the package without extracting it with Python 3.7 or newer.\n\n"
        "Use python -I -S -B distribution.zip verify, then install --prefix <private path> "
        "and doctor --prefix <private path>.\n\n"
        "The package validates its inner archive and manifest before writing a prefix. "
        "It never starts a DCC or Desktop process, changes host settings, or contacts a service. "
        "Verify the outer SHA-256 independently before use. Use rollback or uninstall "
        "after closing consumers.\n"
    )


def build(archive, receipt_path, output, distribution_entry=None, distribution=None):
    archive, receipt_path, output = (
        Path(archive).resolve(),
        Path(receipt_path).resolve(),
        Path(output).resolve(),
    )
    if output.exists() or output.is_symlink():
        fail("Choose a new output path")
    plain_file(archive, "Archive")
    plain_file(receipt_path, "Receipt")
    if output in (archive, receipt_path):
        fail("Output overlaps an input")
    receipt = load_json(receipt_path, "receipt")
    receipt_check(receipt, archive.name)
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        fail("Inner archive is too large")
    inner_raw = archive.read_bytes()
    manifest, inferred = validate_inner(inner_raw, receipt)
    if distribution is not None and distribution != inferred:
        fail("Distribution mode does not match the manifest")
    distribution = distribution or inferred
    if distribution_entry is None:
        distribution_entry = Path(__file__).with_name("distribution_entry.py")
    entry = Path(distribution_entry).resolve().read_bytes()
    if not entry:
        fail("Distribution entry is empty")
    installer = zipfile.ZipFile(io.BytesIO(inner_raw)).read("DCC-Buddy/installer.py")
    metadata = {
        "format": "dcc-buddy/distribution/1",
        "distribution": distribution,
        "archive": archive.name,
        "archive_sha256": receipt["sha256"].lower(),
        "manifest_sha256": receipt["manifest_sha256"].lower(),
        "installer_sha256": receipt["installer_sha256"].lower(),
        "web_sha256": receipt["web"]["sha256"].lower(),
        "hosts": receipt["hosts"],
        "receipt_sha256": sha_bytes(canonical_json(receipt)),
    }
    files = {
        "__main__.py": entry,
        "distribution.json": canonical_json(metadata),
        "installer.py": installer,
        "release.json": canonical_json(receipt),
        "INSTALL.md": install_text().encode("utf-8"),
        archive.name: inner_raw,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with io.BytesIO() as buffer:
        with zipfile.ZipFile(buffer, "w") as writer:
            for name in sorted(files):
                info, data = deterministic_entry(name, files[name])
                writer.writestr(info, data)
        payload = buffer.getvalue()
    outer, infos = zip_members(payload, "outer")
    if {info.filename for info in infos} != set(files):
        fail("Outer archive round-trip inventory mismatch")
    for name, data in files.items():
        if outer.read(name) != data:
            fail("Outer archive round-trip mismatch: {}".format(name))
    output.write_bytes(payload)
    return {
        "file": output.name,
        "sha256": sha_bytes(payload),
        "bytes": len(payload),
        "distribution": distribution,
        "archive": archive.name,
        "archive_sha256": receipt["sha256"].lower(),
        "manifest_sha256": receipt["manifest_sha256"].lower(),
        "web_sha256": receipt["web"]["sha256"].lower(),
        "hosts": receipt["hosts"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--distribution", choices=("desktop", "linked", "standalone"))
    args = parser.parse_args(argv)
    try:
        values = vars(args)
        values["receipt_path"] = values.pop("receipt")
        result = build(**values)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        print("DCC Buddy distribution build: {}".format(error), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
