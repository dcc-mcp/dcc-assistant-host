"""Reviewed Windows release inputs. No imports from an inspected runtime."""

import ast
import base64
import csv
import hashlib
import io
from typing import NamedTuple

VERSION = "0.5.24"
TAG = "auroraview-v" + VERSION
COMMIT = "c73ff37981246df40415fd87b4817b2f661115ca"
CHECKSUMS_SHA256 = "31bef55569fbdfba2b5948814b81821a57e05021e0fb508d573baebd37bf3982"
LAYOUT = "b420c88d7e2150f39fba18e18a03d82d2fbe2e15697690f7081ce3a49a3d795e"
CP37 = "cp37-cp37m-win_amd64"
ABI3 = "cp38-abi3-win_amd64"
TARGETS = {"3.7": CP37, **{"3.{}".format(n): ABI3 for n in range(8, 15)}}
DIST = "auroraview-" + VERSION + ".dist-info/"
RECORD = DIST + "RECORD"


class Pin(NamedTuple):
    asset_id: int
    size: int
    sha256: str
    native_sha256: str
    record_sha256: str
    inventory_sha256: str


WHEELS = {
    CP37: Pin(
        921620229,
        5604161,
        "9c30624f80f04c80356bddf8910db01840d4eb04704a1ce3b350aad47ac43677",
        "ffb5c56c38b1a0a8274cbdc4d64108bb589643cea62474fc04e2ea769ceccf34",
        "c759fffbe75da6800dc744ace0cd8bc494d813657977659fc2f68d6335db3ade",
        "6ecd02b2b53948795d5871fcb9192dd868ecd4fee6b07b141c3031f4d645f586",
    ),
    ABI3: Pin(
        921620239,
        5614481,
        "c71b4d3ffcdb4a8b4d6dc5f13b424d047c207428652488819816a2e6d0107f19",
        "9d87b7147c1f3d0f47981024fb43836c102739f845c52edb2d783d430454f916",
        "5aa3edfbcdb4ee2594362c33831bc0953fe8def410cce38788631d95fd25f9eb",
        "8f399875d8441f776ab1f9be96aa2eed38d37fc567a24b3a571450fe65a5294d",
    ),
}


def missing_adapter_apis(source):
    """Check public imports, not names appearing only in comments or __all__."""
    names = {
        alias.asname or alias.name
        for statement in ast.parse(source).body
        if isinstance(statement, ast.ImportFrom)
        for alias in statement.names
    }
    return sorted({"register_host_package", "QtHostAdapterMixin"} - names)


def installed_tag(read):
    """Authenticate RECORD before using its paths. Check every shipped byte offline."""
    record = read(RECORD, 64 * 1024)
    digest = hashlib.sha256(record).hexdigest()
    tag = next((key for key, pin in WHEELS.items() if pin.record_sha256 == digest), None)
    if tag is None:
        raise ValueError("Unknown AuroraView wheel RECORD")
    for name, expected, size in csv.reader(io.StringIO(record.decode("utf-8"))):
        if name == RECORD:
            continue
        data = read(name, int(size))
        hashed = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        if len(data) != int(size) or expected != "sha256=" + hashed.decode("ascii"):
            raise ValueError("AuroraView installed file mismatch")
    return tag
