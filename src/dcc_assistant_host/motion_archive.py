"""The exact large Web ZIP supported by the DCC Buddy native adapters.

The compatibility record alone never authorizes runtime use. The installed
SDK must also pin the release and every unpacked member.
"""

import hashlib
import io
import os
import re
import stat
import zipfile
from pathlib import Path

from . import bundle

MOTION = bundle.Release("0.1.0", "f0c41b9ff852c1a4022a5132737508cca008ea82b230994ca42dbf08103f8c6c")
SIZE = 19_032_927
MEMBERS = 110
EXPANDED = 20_021_362
_DEVICE = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.I)


def _manifest(entries):
    """Apply the stricter of the two Unreal reader policies before decompression."""
    if not (
        len(entries) == MEMBERS <= 512
        and sum(e.file_size for e in entries) == EXPANDED <= 32 * 1024 * 1024
    ):
        raise ValueError("Unexpected motion ZIP inventory or expanded size")
    seen = set()
    for entry in entries:
        name = entry.filename
        if (
            name != entry.orig_filename
            or len(name) > 240
            or name.lower() in seen
            or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
            or entry.flag_bits & 1
            or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or any(
                not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part)
                or part.endswith(".")
                or _DEVICE.match(part)
                for part in name.split("/")
            )
        ):
            raise ValueError("Invalid or duplicate motion ZIP member")
        seen.add(name.lower())


def _candidate_files(archive):
    """Read the fixed build input. Never trust a digest or limit supplied by a caller."""
    path = Path(archive)
    info = path.lstat()
    if (
        path.name != MOTION.filename
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size != SIZE
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Unexpected motion archive filename, type or size")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Motion archive changed while opening")
        data = stream.read(SIZE + 1)
    if len(data) != SIZE or hashlib.sha256(data).hexdigest() != MOTION.sha256:
        raise ValueError("Motion archive size or SHA-256 mismatch")

    # Parse the very same bytes that were authenticated, never a reopened path.
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        entries = package.infolist()
        _manifest(entries)
        return {entry.filename: package.read(entry) for entry in entries}


def read_pinned(archive, release):
    """Only the active SDK release may opt into the exact-size exception."""
    if release is not bundle.PIN or type(release) is not bundle.Release or release != MOTION:
        raise ValueError("Archive too large for this SDK release (size limit)")
    files = _candidate_files(archive)
    if {name: hashlib.sha256(data).hexdigest() for name, data in files.items()} != bundle._ASSETS:
        raise ValueError("Motion archive does not match the SDK per-file pins")
    return files
