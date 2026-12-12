"""Offline build step. Stage the reviewed static archive in the wheel's package tree."""

import argparse
import hashlib
import io
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dcc_assistant_host import bundle, motion_archive  # noqa: E402

# Bound packaging work and avoid Windows path aliases/streams and non-regular files.
MAX_BYTES = 128 * 1024 * 1024
MAX_FILES = 4096
RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.I)


def _parts(name):
    parts = name.split("/")
    for part in parts:
        if (
            not re.fullmatch(r"[A-Za-z0-9_.@+ -]+", part)
            or part.startswith(".")
            or part.endswith((".", " "))
            or RESERVED.match(part)
        ):
            raise ValueError("Invalid static asset name")
    return parts


def stage(archive, destination, pin):
    if pin is None:
        raise ValueError("No reviewed frontend release is pinned; staging is disabled.")
    if destination.exists():
        raise ValueError("Destination already exists; stage into a clean checkout.")
    if archive.name != pin.filename or archive.stat().st_size > MAX_BYTES:
        raise ValueError("Incorrect archive name or size")
    limit = min(MAX_BYTES, 8 * 1024 * 1024)
    if archive.stat().st_size > limit or pin == motion_archive.MOTION:
        # The desktop kit must apply the same exact-byte policy as Unreal.
        motion_archive.read_pinned(archive, pin)
        limit = min(MAX_BYTES, motion_archive.SIZE)
    with archive.open("rb") as source:
        blob = source.read(limit + 1)
    if len(blob) > limit or hashlib.sha256(blob).hexdigest() != pin.sha256:
        raise ValueError("Archive SHA-256 mismatch")
    with tempfile.TemporaryDirectory(dir=str(destination.parent)) as scratch:
        out = Path(scratch) / "web"
        out.mkdir()
        with zipfile.ZipFile(io.BytesIO(blob)) as pack:
            entries = pack.infolist()
            if len(entries) > MAX_FILES or sum(e.file_size for e in entries) > MAX_BYTES:
                raise ValueError("Archive exceeds static resource limit")
            names = set()
            for entry in entries:
                if entry.orig_filename != entry.filename:
                    raise ValueError("Noncanonical static asset name")
                name = entry.filename.rstrip("/") if entry.is_dir() else entry.filename
                parts = _parts(name)
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if name.lower() in names or kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise ValueError("Duplicate or non-regular asset")
                names.add(name.lower())
                target = out.joinpath(*parts)
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with pack.open(entry) as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
        if not (out / "index.html").is_file():
            raise ValueError("Expected index.html at the archive root")
        (out / ".release-sha256").write_text(pin.sha256 + "\n", encoding="ascii")
        out.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    stage(args.archive, ROOT / "src" / "dcc_assistant_host" / "_web", bundle.PIN)
