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
STREAM = bundle.Release("0.1.3", "0be873bd9c1d5becd4339439bac81d52848948811716697ebc82cb3dd665c58f")
STREAM_SIZE = 19_050_347
STREAM_MEMBERS = 110
STREAM_EXPANDED = 20_075_293
WORKSPACE = bundle.Release(
    "0.1.4", "8c592159d74a75b031f5ae426ba5d88dbab0b13b3945d411d580aaa486d3a937"
)
WORKSPACE_SIZE = 19_053_200
WORKSPACE_MEMBERS = 110
WORKSPACE_EXPANDED = 20_084_752
UNIFIED = bundle.Release(
    "0.1.5", "359c3cb7a74d47ee159374e0f22d1c0b0f08036abfe11e4f459546f80b050c6b"
)
UNIFIED_SIZE = 19_657_328
UNIFIED_MEMBERS = 110
UNIFIED_EXPANDED = 20_729_031
LINKED = bundle.Release("0.1.6", "a2ac5e8b8977a4d7b725f7b0d23a842dea64330e5878e9e6d2276ee7c07ee3b1")
LINKED_SIZE = 19_887_579
LINKED_MEMBERS = 112
LINKED_EXPANDED = 21_773_274
FOCUS = bundle.Release("0.1.7", "e0e6b2c33a9afd1be4de3e3f3cd2180939fb0ac97b01d63f7a593f7025c50d2c")
FOCUS_SIZE = 19_899_875
FOCUS_MEMBERS = 112
FOCUS_EXPANDED = 21_816_988
WORKBENCH = bundle.Release(
    "0.1.8", "976abd481dcc66cc652efa49401c74e8172f28f460f4f34f392b7a000e924e30"
)
WORKBENCH_SIZE = 19_907_723
WORKBENCH_MEMBERS = 112
WORKBENCH_EXPANDED = 21_843_167
RECONNECT = bundle.Release(
    "0.1.9", "9c428e08c660a0ed0952e525ff530ca19ea87f9d583ca8ff61232651e645c6fe"
)
RECONNECT_SIZE = 19_908_080
RECONNECT_MEMBERS = 112
RECONNECT_EXPANDED = 21_844_254
_DEVICE = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.I)


def _manifest(entries, members, expanded):
    """Apply the stricter of the two Unreal reader policies before decompression."""
    if not (
        len(entries) == members <= 512
        and sum(e.file_size for e in entries) == expanded <= 32 * 1024 * 1024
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


def _verified_files(archive, release, size, members, expanded):
    path = Path(archive)
    if path.name != release.filename:
        raise ValueError("Unexpected archive filename")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size != size
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Unexpected archive filename, type or size")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Archive changed while opening")
        data = stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != release.sha256:
        raise ValueError("Archive size or SHA-256 mismatch")

    # Parse the very same bytes that were authenticated, never a reopened path.
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        entries = package.infolist()
        _manifest(entries, members, expanded)
        return {entry.filename: package.read(entry) for entry in entries}


def _candidate_files(archive):
    """Check the pinned input before assembling the original motion preview."""
    return _verified_files(archive, MOTION, SIZE, MEMBERS, EXPANDED)


def _build_stream_files(archive):
    """Check the pinned streaming input before generating its asset inventory."""
    return _verified_files(archive, STREAM, STREAM_SIZE, STREAM_MEMBERS, STREAM_EXPANDED)


def _build_workspace_files(archive):
    """Validate the workspace release before the kit writes its per-file pins."""
    return _verified_files(
        archive, WORKSPACE, WORKSPACE_SIZE, WORKSPACE_MEMBERS, WORKSPACE_EXPANDED
    )


def _build_unified_files(archive):
    """Authenticate the shared Agent UI release before generating the offline kit."""
    return _verified_files(archive, UNIFIED, UNIFIED_SIZE, UNIFIED_MEMBERS, UNIFIED_EXPANDED)


def _build_linked_files(archive):
    """Authenticate the shared Desktop preference and streaming release."""
    return _verified_files(archive, LINKED, LINKED_SIZE, LINKED_MEMBERS, LINKED_EXPANDED)


def _build_focus_files(archive):
    return _verified_files(archive, FOCUS, FOCUS_SIZE, FOCUS_MEMBERS, FOCUS_EXPANDED)


def _build_workbench_files(archive):
    return _verified_files(
        archive, WORKBENCH, WORKBENCH_SIZE, WORKBENCH_MEMBERS, WORKBENCH_EXPANDED
    )


def _build_reconnect_files(archive):
    return _verified_files(
        archive, RECONNECT, RECONNECT_SIZE, RECONNECT_MEMBERS, RECONNECT_EXPANDED
    )


def read_pinned(archive, release):
    """Require both the installed release and its verified asset inventory."""
    if release is not bundle.PIN or type(release) is not bundle.Release:
        raise ValueError("Archive too large for this SDK release (size limit)")
    if release == MOTION:
        files = _candidate_files(archive)
    elif release == STREAM:
        files = _build_stream_files(archive)
    elif release == WORKSPACE:
        files = _build_workspace_files(archive)
    elif release == LINKED:
        files = _build_linked_files(archive)
    elif release == FOCUS:
        files = _build_focus_files(archive)
    elif release == WORKBENCH:
        files = _build_workbench_files(archive)
    elif release == RECONNECT:
        files = _build_reconnect_files(archive)
    elif release == UNIFIED:
        files = _build_unified_files(archive)
    else:
        raise ValueError("Archive too large for this SDK release (size limit)")
    if {name: hashlib.sha256(data).hexdigest() for name, data in files.items()} != bundle._ASSETS:
        raise ValueError("Web archive does not match the SDK per-file pins")
    return files


def read_stream(archive, release):
    """Reject other installation channels at streaming-only entry points."""
    if release != STREAM:
        raise ValueError("Unsupported streaming web release (size limit)")
    return read_pinned(archive, release)
