"""Install, inspect, roll back or remove an offline DCC Buddy distribution."""

import sys

# Use the interpreter's own library locations, including embedded Python.
# encodings has already been loaded at startup. Prefer -I -S to isolate
# startup itself and preserve the interpreter's isolated search path.
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if not (sys.flags.isolated and sys.flags.no_site):
        _library = sys.modules["encodings"].__file__.replace("\\", "/").rsplit("/", 2)[0]
        _trusted = {_library, _library + "/lib-dynload"}
        if sys.platform == "win32":
            _base = sys.base_exec_prefix.replace("\\", "/").rstrip("/")
            _trusted.update((_base, _base + "/DLLs"))
        sys.path[:] = [p for p in sys.path if p.replace("\\", "/").rstrip("/") in _trusted]

import argparse
import ast
import hashlib
import json
import os
import re
import stat
import unicodedata
from contextlib import ExitStack, nullcontext
from pathlib import Path

if os.name == "nt":
    import ctypes

MANIFEST = "manifest.json"
RECEIPT = ".dcc-buddy.json"
WORK = ".dcc-buddy-transaction"
NATIVE = "python/dcc_assistant_host/_native"
SERVICE = NATIVE + "/dcc-buddy-service.exe"
SERVICE_MARKER = NATIVE + "/.service-sha256"
WEB = "python/dcc_assistant_host/_web/"
ENTRY = WEB + "index.html"
MARKER = WEB + ".release-sha256"
SDK = "python/dcc_assistant_host/"
LINKED_CHANNEL = "dcc-buddy/linked-ui/v1"
LINKED_MARKER = SDK + "linked-ui.sha256"
PREWARM = "launch/prewarm_desktop_ui.py"
LINKED_HOSTS = {
    "maya": (
        "maya_assistant",
        "host.py",
        "plug_ins/maya_ai_assistant_plugin.py",
        "surface.py",
        "context.py",
        "bundle.py",
    ),
    "houdini": ("houdini_assistant", "_host.py"),
    "3dsmax": ("max_assistant", "_host.py"),
}
WORKER_MODULES = (
    "__init__",
    "installer",
    "desktop_ui",
    "desktop",
    "launch_protocol",
    "context",
    "run_input",
    "motion_archive",
    "bundle",
)
CACHE = "__pycache__"
DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", re.I)
INVALID = re.compile(r'[<>:"\\|?*]')
BYTECODE = re.compile(r"(.+)\.cpython-3[0-9]+t?(?:\.opt-[12])?\.pyc")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _is_admin():
    if os.name == "nt":
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def _windows_user_sid(kernel, security):
    """Read TokenUser, which can differ from TokenOwner in an elevated shell."""
    from ctypes import wintypes as win

    kernel.GetCurrentProcess.restype = win.HANDLE
    kernel.CloseHandle.argtypes = [win.HANDLE]
    security.OpenProcessToken.argtypes = [win.HANDLE, win.DWORD, ctypes.POINTER(win.HANDLE)]
    security.GetTokenInformation.argtypes = [
        win.HANDLE,
        win.DWORD,
        win.LPVOID,
        win.DWORD,
        ctypes.POINTER(win.DWORD),
    ]
    security.ConvertSidToStringSidW.argtypes = [win.LPVOID, ctypes.POINTER(win.LPWSTR)]
    token = win.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        length = win.DWORD()
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        if ctypes.get_last_error() != 122 or not length.value:  # ERROR_INSUFFICIENT_BUFFER
            raise ctypes.WinError(ctypes.get_last_error())
        info = ctypes.create_string_buffer(length.value)
        if not security.GetTokenInformation(token, 1, info, length, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER starts with SID_AND_ATTRIBUTES.Sid.
        sid = win.LPWSTR()
        if not security.ConvertSidToStringSidW(win.LPVOID.from_buffer(info), ctypes.byref(sid)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return sid.value
        finally:
            kernel.LocalFree(sid)
    finally:
        kernel.CloseHandle(token)


def _mkdir_private(path):
    """Protect a new directory at creation. Never rewrite an existing ACL."""
    if os.name != "nt":
        path.mkdir(mode=0o700)
        return

    from ctypes import wintypes as win

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("length", win.DWORD),
            ("descriptor", win.LPVOID),
            ("inherit_handle", win.BOOL),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.LocalFree.argtypes = [win.LPVOID]
    kernel.LocalFree.restype = win.LPVOID
    kernel.CreateDirectoryW.argtypes = [win.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [win.LPCWSTR, win.DWORD, ctypes.POINTER(win.LPVOID), win.LPVOID]

    # A protected DACL is meaningless on a volume that does not persist ACLs
    # (e.g. exFAT). Fail before creating anything rather than silently leaving
    # the private directory with default permissions. Query the volume root so
    # callers can create a new directory tree in one go.
    kernel.GetVolumeInformationW.argtypes = [
        win.LPCWSTR,
        win.LPWSTR,
        win.DWORD,
        ctypes.POINTER(win.DWORD),
        ctypes.POINTER(win.DWORD),
        ctypes.POINTER(win.DWORD),
        win.LPWSTR,
        win.DWORD,
    ]
    flags = win.DWORD()
    if not kernel.GetVolumeInformationW(
        str(path.anchor), None, 0, None, None, ctypes.byref(flags), None, 0
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    _require(bool(flags.value & 0x00000008), "Filesystem does not support persistent ACLs")

    # OWNER RIGHTS may refer to Administrators for an elevated build shell.
    # Grant the installing account directly so its unelevated DCC can read it.
    user = _windows_user_sid(kernel, security)
    acl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{})".format(user)
    descriptor = win.LPVOID()
    if not convert(acl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attrs)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)


def _plain(path, directory=False):
    # Python 3.7 lstat on Windows can dereference a junction. Inspect the
    # directory entry itself before any call that could follow it.
    if os.name == "nt":
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs == -1:
            raise ctypes.WinError()
        _require(not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT, "Reparse point: {}".format(path))
    info = path.lstat()
    if directory:
        _require(stat.S_ISDIR(info.st_mode), "Expected a plain directory: {}".format(path))
    else:
        _require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
            "Expected a regular file with one link: {}".format(path),
        )
    return info


def _reserved(part):
    return part.endswith((" ", ".")) or DEVICE.fullmatch(part.split(".")[0].rstrip(" "))


def _local_directory(value, allow_new=False):
    path = Path(value)
    _require(value and ".." not in path.parts, "Invalid directory path")
    if os.name == "nt":
        _require(not path.anchor or path.is_absolute(), "Ambiguous Windows path")
    path = Path.cwd() / path
    if os.name == "nt":
        _require(
            re.fullmatch("[a-zA-Z]:", path.drive)
            and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6)
            and all(":" not in p and not _reserved(p) for p in path.parts[1:]),
            "Expected a local, non-device Windows path",
        )
    _require(path.parent != path, "Refusing a filesystem root")
    for parent in reversed(path.parents):
        _plain(parent, directory=True)
    try:
        _plain(path, directory=True)
    except FileNotFoundError:
        if not allow_new:
            raise
        return path.parent.resolve(strict=True) / path.name, False
    # Only canonicalize after checking every component, including 8.3 aliases.
    return path.resolve(strict=True), True


def _private_prefix(prefix, exists):
    # Studio launchers can inherit elevation even for a per-user install.
    # Never request it. Keep such Windows installations inside LocalAppData.
    if _is_admin():
        local = os.environ.get("LOCALAPPDATA")
        if os.name != "nt" or not local or Path(local) not in prefix.parents:
            raise ValueError("An administrator may only install under their own LocalAppData")
    if os.name == "nt":
        shared = (
            "SystemRoot",
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramW6432",
            "ProgramData",
            "PUBLIC",
        )
        for key in shared:
            value = os.environ.get(key)
            if value:
                root = Path(value)
                _require(
                    prefix != root and root not in prefix.parents, "Refusing a shared location"
                )
        _require(prefix.parent != Path(prefix.anchor), "Choose a private parent directory")
    else:
        for location in [prefix.parent, prefix] if exists else [prefix.parent]:
            owner = location.stat()
            _require(
                owner.st_uid == os.geteuid() and not owner.st_mode & 0o022,
                "Expected a private, user-owned installation location",
            )
    _require(
        not any(os.path.lexists(str(parent / RECEIPT)) for parent in prefix.parents),
        "Refusing a nested DCC Buddy installation",
    )


def _read(path, limit):
    _plain(path)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    _require(len(data) <= limit, "Size limit exceeded: {}".format(path))
    return data


def _unique(pairs):
    result = {}
    for name, value in pairs:
        _require(name not in result, "Duplicate JSON key: {!r}".format(name))
        result[name] = value
    return result


def _invalid_number(value):
    raise ValueError("Invalid JSON number: " + value)


def _object(data):
    obj = json.loads(
        data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_number
    )
    _require(isinstance(obj, dict), "Expected a JSON object")
    return obj


def _digest(value):
    _require(
        isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{64}", value),
        "Expected a 64-digit SHA-256 digest",
    )
    return value.lower()


def _inventory(files):
    """Derive the only allowed directory tree, without resolving any paths."""
    paths = {}
    directories = {"": set()}
    for name in files:
        parts = name.split("/")
        _require(
            len(name) <= 512
            and len(parts) <= 64
            and all(
                p
                and p.isprintable()
                and not INVALID.search(p)
                and not _reserved(p)
                and p.casefold() != CACHE
                and (not p.startswith(".") or name in (MARKER, SERVICE_MARKER))
                for p in parts
            )
            and not name.lower().endswith((".pyc", ".pyo")),
            "Unsafe manifest path: {!r}".format(name),
        )
        parent = ""
        for i, part in enumerate(parts):
            directory = i < len(parts) - 1
            child = (parent + "/" if parent else "") + part
            identity = (child, directory)
            key = unicodedata.normalize("NFC", child.casefold())
            _require(
                paths.setdefault(key, identity) == identity,
                "Conflicting manifest path: " + name,
            )
            directories[parent].add(part)
            if directory:
                directories.setdefault(child, set())
            parent = child
    return directories


def _check_service(meta, files):
    _require("service" in meta, "Expected a service object or explicit null")
    service = meta["service"]
    if service is None:
        for name in files:
            path = name.casefold()
            _require(
                path != NATIVE
                and not path.startswith(NATIVE + "/")
                and path.rsplit("/", 1)[-1] != "dcc-buddy-service.exe",
                "Desktop-only releases cannot contain the native service or its directory",
            )
        return
    _require(
        isinstance(service, dict)
        and service.get("name", Path(SERVICE).name) == Path(SERVICE).name
        and SERVICE in files
        and service.get("sha256") == files[SERVICE],
        "Inconsistent DCC Buddy service metadata",
    )
    # The ordinary file pass hashes the actual marker. Pin its only valid
    # encoding here so CRLF, extra bytes and a rehashed wrong pin all fail.
    marker = (files[SERVICE] + "\n").encode("ascii")
    _require(
        files.get(SERVICE_MARKER) == hashlib.sha256(marker).hexdigest(),
        "Missing or inconsistent DCC Buddy service marker",
    )


def _web_assets(source, web):
    """Read only the two static declarations. Never import an inspected SDK."""
    try:
        tree = ast.parse(source)
        declarations = {}
        for stmt in tree.body:
            if isinstance(stmt, ast.AnnAssign):
                targets = [stmt.target]
            elif isinstance(stmt, ast.Assign):
                targets = stmt.targets
            else:
                continue
            for target in targets:
                key = getattr(target, "id", "")
                if key in {"PIN", "_ASSETS"}:
                    _require(key not in declarations, "Duplicate SDK web declaration")
                    declarations[key] = stmt.value
        pin = declarations.get("PIN")
        assets = declarations.get("_ASSETS")
        _require(
            isinstance(pin, ast.Call)
            and getattr(pin.func, "id", "") == "Release"
            and not pin.keywords
            and len(pin.args) == 2
            and isinstance(assets, ast.Dict),
            "Expected a statically pinned SDK",
        )
        version, digest = map(ast.literal_eval, pin.args)
        files = ast.literal_eval(assets)
    except (SyntaxError, TypeError) as error:
        raise ValueError("Invalid SDK web declarations") from error
    _require(
        isinstance(version, str)
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        and web == {"version": version, "sha256": _digest(digest)}
        and digest == web["sha256"],
        "SDK and manifest web pins disagree",
    )
    _require(
        len(assets.keys) == len(files) <= 512
        and {"host.js", "index.html"} <= set(files)
        and all(isinstance(k, str) and _digest(v) == v for k, v in files.items()),
        "Invalid SDK web inventory",
    )
    _inventory(files)
    return files


def _linked_layout(hosts):
    """Allow only the Qt entry points that consume the shared pinned asset tree."""
    _require(
        isinstance(hosts, list)
        and hosts
        and all(isinstance(h, str) for h in hosts)
        and sorted(set(hosts)) == hosts
        and set(hosts) <= LINKED_HOSTS.keys(),
        "Unsupported linked host selection",
    )
    required = {"installer.py", LINKED_MARKER, PREWARM, "launch/entry.py"}
    for module in WORKER_MODULES + ("surface", "web_bridge", "qt_assistant_panel", "qt_layout"):
        required.add(SDK + module + ".py")
    distributions = {"dcc-assistant-host", "dcc-assistant-web"}
    adapters = []
    for host in hosts:
        package, *modules = LINKED_HOSTS[host]
        required.add("launch/open_" + host + ".py")
        required.add("python/" + package + "/__init__.py")
        required.update("python/" + package + "/" + name for name in modules)
        adapter = "python/auroraview_" + host + "/"
        # Keep the pure-Python modules that the selected host imports, including
        # version-specific helpers such as maya_assistant.diagnostics.
        adapters.extend((adapter, "python/" + package + "/"))
        required.update({adapter + "__init__.py", adapter + "frontend.py"})
        distributions.update({host + "-assistant", "auroraview-" + host})
    required.update("licenses/" + dist + "/LICENSE" for dist in distributions)
    required.update(
        {
            "licenses/dcc-assistant-web/NOTICE",
            "licenses/dcc-assistant-web/legal/THIRD-PARTY-NOTICES.txt",
        }
    )
    optional = {"licenses/" + dist + "/NOTICE" for dist in distributions}
    # Earlier portable kits predate the Desktop frame-input channel.
    optional.add(SDK + "workbench_input.py")
    optional.update(
        "licenses/dcc-assistant-web/" + name
        for name in (
            "TRADEMARKS.md",
            "legal/agent-ui-LICENSE",
            "legal/DCC-Buddy-host-sources.md",
        )
    )
    return required, optional, tuple(adapters)


def _linked_files(hosts, names):
    required, optional, adapters = _linked_layout(hosts)
    selected = required | (optional & set(names))
    for name in names:
        if name.startswith(adapters) and re.fullmatch(
            r"[a-zA-Z_][a-zA-Z_0-9]*\.py", name.split("/", 2)[2]
        ):
            selected.add(name)
    return selected


def _check_linked(meta, files):
    _require(
        set(meta)
        == {
            "channel",
            "version",
            "web",
            "service",
            "hosts",
            "files",
            "source_manifest_sha256",
            "assets_sha256",
        },
        "Invalid linked manifest fields",
    )
    _digest(meta["source_manifest_sha256"])
    _digest(meta["assets_sha256"])
    _require(
        isinstance(meta["version"], str)
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", meta["version"]),
        "Invalid linked SDK version",
    )
    _require(
        meta["service"] is None and isinstance(meta["web"], dict),
        "Linked packages require Desktop and a pinned web release",
    )
    _require(set(files) == _linked_files(meta["hosts"], files), "Invalid linked package contents")
    if meta["web"].get("version") in ("0.1.8", "0.1.9", "0.1.10", "0.1.11"):
        _require(SDK + "workbench_input.py" in files, "Missing workbench input module")
    _require(files["installer.py"] == files[SDK + "installer.py"], "Inconsistent installer copies")
    digest = _digest(meta["web"].get("sha256"))
    marker = (digest + "\n").encode("ascii")
    _require(
        files[LINKED_MARKER] == hashlib.sha256(marker).hexdigest(), "Inconsistent linked web marker"
    )


def _assets_digest(assets):
    return hashlib.sha256(json.dumps(assets, sort_keys=True).encode("ascii")).hexdigest()


def _check_names(folder, actual, expected):
    difference = actual ^ expected
    _require(
        not difference,
        "Unexpected or missing paths under {}: {!r}".format(folder, sorted(difference)[:3]),
    )


def _transfer(path, expected, target=None, undo=None):
    info = _plain(path)
    sha = hashlib.sha256()
    with path.open("rb") as reader, target.open("xb") if target else nullcontext() as writer:
        if writer:
            undo.callback(target.unlink)
        while True:
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            sha.update(chunk)
            if writer:
                writer.write(chunk)
    _require(sha.hexdigest() == expected, "SHA-256 mismatch: {}".format(path))
    return info.st_size


class Package:
    """A pinned manifest plus its strictly derived set of owned files."""

    def __init__(self, root, pin):
        self.root = root
        self.pin = _digest(pin)
        _plain(root, directory=True)
        raw = _read(root / MANIFEST, 8 * 1024 * 1024)
        _require(hashlib.sha256(raw).hexdigest() == self.pin, "Manifest SHA-256 mismatch")
        meta = _object(raw)
        files = meta.get("files")
        _require(isinstance(files, dict) and 0 < len(files) <= 32768, "Invalid files map")
        _require(MANIFEST not in files, "Manifest path cannot list itself")
        self.files = {MANIFEST: self.pin}
        self.files.update((name, _digest(pin)) for name, pin in files.items())
        self.directories = _inventory(self.files)
        self.meta = meta
        self.linked = meta.get("channel") == LINKED_CHANNEL
        if self.linked:
            _check_linked(meta, files)
        else:
            _require(ENTRY in files, "Missing DCC Buddy web entry")
            _require(LINKED_MARKER not in files, "Unexpected linked web marker")
        _check_service(meta, self.files)
        self.web_pin = None
        if "web" in meta:
            web = meta["web"]
            _require(
                isinstance(web, dict) and (self.linked or MARKER in files),
                "Missing web release marker",
            )
            self.web_pin = _digest(web.get("sha256"))

    def _cache(self, relative, names):
        folder = self.root / relative / CACHE
        sources = {
            name[:-3]
            for name in names
            if name.endswith(".py") and relative + "/" + name in self.files
        }
        _require(sources, "Unexpected cache directory: {}".format(folder))
        _plain(folder, directory=True)
        entries = []
        for name in os.listdir(str(folder)):
            match = BYTECODE.fullmatch(name)
            _require(match and match.group(1) in sources, "Unmanaged cache file: " + name)
            path = folder / name
            size = _plain(path).st_size
            # Check only the CPython 3.7+ header shape. Never unmarshal code.
            with path.open("rb") as stream:
                header = stream.read(16)
            _require(
                size > 16
                and header[2:4] == b"\r\n"
                and int.from_bytes(header[4:8], "little") in (0, 1, 3),
                "Invalid bytecode cache header: " + name,
            )
            entries.append(path)
        return entries

    def verify(self, target=None, undo=None, changing=False):
        """Hash the exact bytes copied. Never copy a cache or execute the payload."""
        caches = {}
        for relative, names in self.directories.items():
            folder = self.root / relative
            _plain(folder, directory=True)
            actual = set(os.listdir(str(folder)))
            if CACHE in actual and relative.split("/")[0] == "python":
                caches[folder / CACHE] = self._cache(relative, names)
                actual.remove(CACHE)
            _check_names(folder, actual, names)
            if target:
                dest = target / relative
                _mkdir_private(dest)
                undo.callback(dest.rmdir)
        for name, expected in self.files.items():
            size = _transfer(self.root / name, expected, target / name if target else None, undo)
            if name in (ENTRY, SERVICE):
                _require(size, "Empty service or web entry: " + name)
        if self.linked:
            assets = _web_assets(
                _read(self.root / (SDK + "bundle.py"), 1024 * 1024), self.meta["web"]
            )
            _require(
                _assets_digest(assets) == self.meta["assets_sha256"],
                "Linked web inventory mismatch",
            )
        elif self.web_pin:
            marker = _read(self.root / MARKER, 128).decode("ascii").strip()
            _require(marker == self.web_pin, "Inconsistent web release marker")
        if changing:
            for name in self.directories:
                _writable(self.root / name)
            for name in self.files:
                _writable(self.root / name)
            for folder, entries in caches.items():
                _writable(folder)
                for path in entries:
                    _writable(path)
        return caches

    def remove(self):
        # Operate only on freshly verified names. Never recursively delete a tree.
        _clear_caches(self.verify())
        for name in self.files:
            (self.root / name).unlink()
        for relative in reversed(list(self.directories)):
            (self.root / relative).rmdir()


def _clear_caches(caches):
    for folder, entries in caches.items():
        for path in entries:
            path.unlink()
        folder.rmdir()


def _writable(path):
    _require(os.access(str(path), os.W_OK), "Refusing to change read-only path: {}".format(path))


def _receipt(prefix, slots):
    info = _plain(prefix, directory=True)
    # Windows Python 3.7 reports the low 32 bits of the volume serial.
    # Newer runtimes can report all 64 bits for the very same directory.
    device = info.st_dev & 0xFFFFFFFF if os.name == "nt" else info.st_dev
    record = {
        "format": "dcc-buddy/1",
        "prefix": str(prefix),
        "directory": [device, info.st_ino],
        "current": slots["current"],
        "previous": slots.get("previous"),
    }
    return (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("ascii")


def _owned(prefix, locked=False):
    names = set(os.listdir(str(prefix)))
    _require(RECEIPT in names, "Refusing a directory without a DCC Buddy receipt")
    _require(locked or WORK not in names, "Busy or interrupted DCC Buddy transaction")
    raw = _read(prefix / RECEIPT, 64 * 1024)
    receipt = _object(raw)
    slots = {"current": _digest(receipt.get("current"))}
    if receipt.get("previous") is not None:
        slots["previous"] = _digest(receipt["previous"])
        _require(slots["previous"] != slots["current"], "Duplicate release in receipt")
    _require(raw == _receipt(prefix, slots), "Changed or misplaced DCC Buddy receipt")
    _check_names(prefix, names, set(slots) | {RECEIPT} | ({WORK} if locked else set()))
    for name in slots:
        _plain(prefix / name, directory=True)
    return slots


def verified_current(prefix, manifest_sha256=None):
    """Return the installed package only after receipt and all file checks."""
    path, exists = _local_directory(prefix)
    _private_prefix(path, exists)
    slots = _owned(path)
    if manifest_sha256 is not None:
        _require(_digest(manifest_sha256) == slots["current"], "Unexpected active manifest")
    package = Package(path / "current", slots["current"])
    package.verify()
    _require(_owned(path) == slots, "Installation changed during inspection")
    return package


def _verify_slots(prefix, slots, changing=False):
    if changing:
        _require(_owned(prefix, locked=True) == slots, "Installation changed")
        _writable(prefix / RECEIPT)
    caches = {
        name: Package(prefix / name, pin).verify(changing=changing) for name, pin in slots.items()
    }
    _require(_owned(prefix, locked=changing) == slots, "Installation changed during verification")
    return caches


def _move(source, target, undo):
    _plain(source, directory=True)
    _require(not os.path.lexists(str(target)), "Refusing to replace {}".format(target))
    source.rename(target)
    undo.callback(target.rename, source)


def _switch(prefix, slots, package):
    """Publish with same-volume renames. Replace the receipt last."""
    work = prefix / WORK
    current, previous = prefix / "current", prefix / "previous"
    retired = None
    with ExitStack() as undo:
        if not slots:
            _mkdir_private(prefix)
            undo.callback(prefix.rmdir)
        _mkdir_private(work)
        undo.callback(work.rmdir)
        if package:
            staged = work / "new"
            package.verify(staged, undo)
            Package(staged, package.pin).verify()
        # Staging may be slow. Verify the existing tree immediately before
        # moving it, while holding the exclusive transaction directory.
        if slots:
            caches = _verify_slots(prefix, slots, changing=True)
        else:
            _check_names(prefix, set(os.listdir(str(prefix))), {WORK})
        if package:
            updated = {"current": package.pin}
            if "previous" in slots:
                _move(previous, work / "retired", undo)
                retired = slots["previous"]
            if slots:
                _move(current, previous, undo)
                updated["previous"] = slots["current"]
            _move(staged, current, undo)
        else:
            updated = {"current": slots["previous"], "previous": slots["current"]}
            _clear_caches(caches["previous"])
            _move(current, work / "swap", undo)
            _move(previous, current, undo)
            _move(work / "swap", previous, undo)
        pending = work / RECEIPT
        with pending.open("xb") as writer:
            undo.callback(pending.unlink)
            writer.write(_receipt(prefix, updated))
        os.replace(str(pending), str(prefix / RECEIPT))
        undo.pop_all()

    if retired:
        Package(work / "retired", retired).remove()
    work.rmdir()
    return updated


def _uninstall(prefix, slots):
    work = prefix / WORK
    with ExitStack() as undo:
        _mkdir_private(work)
        undo.callback(work.rmdir)
        _verify_slots(prefix, slots, changing=True)
        for name in slots:
            _move(prefix / name, work / name, undo)
        undo.pop_all()
    for name, pin in slots.items():
        Package(work / name, pin).remove()
    (prefix / RECEIPT).unlink()
    work.rmdir()
    prefix.rmdir()


def _warm_linked(prefix, pin):
    """After a trusted install only, isolate the worker from DCCs and existing bytecode."""
    import subprocess
    import tempfile

    if not sys.executable or not re.fullmatch(
        r"python(?:[0-9.]+)?(?:\.exe)?", Path(sys.executable).name, re.I
    ):
        return False
    package = verified_current(prefix, pin)
    _require(package.linked, "Expected linked installation")
    try:
        with tempfile.TemporaryDirectory(prefix="dcc-buddy-warm-") as scratch, ExitStack() as undo:
            root = Path(scratch)
            sdk = root / "dcc_assistant_host"
            _mkdir_private(sdk)
            for module in WORKER_MODULES:
                name = module + ".py"
                path = SDK + name
                _transfer(package.root / path, package.files[path], sdk / name, undo)
            script = root / "prewarm.py"
            _transfer(package.root / PREWARM, package.files[PREWARM], script, undo)
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(script), "--sdk-root", str(root)],
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=35,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        # The validated slot is already committed. The host can retry independently.
        return False


def _run(args):
    installing = args.command == "install"
    prefix, exists = _local_directory(args.prefix, allow_new=installing)
    _private_prefix(prefix, exists)
    slots = _owned(prefix) if exists else {}
    package = None
    if installing:
        source, _ = _local_directory(args.source)
        _require(
            prefix != source and prefix not in source.parents and source not in prefix.parents,
            "Source and prefix must not overlap",
        )
        package = Package(source, args.manifest_sha256)
    elif args.command == "doctor" and args.manifest_sha256 is not None:
        _require(_digest(args.manifest_sha256) == slots["current"], "Unexpected active manifest")

    if args.command == "doctor":
        caches = _verify_slots(prefix, slots)
        action = "healthy"
    elif args.command == "uninstall":
        _uninstall(prefix, slots)
        action, slots = "uninstalled", {}
    elif args.command == "rollback":
        _require("previous" in slots, "No previous DCC Buddy installation")
        slots = _switch(prefix, slots, None)
        action = "rolled_back"
    elif package.pin == slots.get("current"):
        package.verify()
        _verify_slots(prefix, slots)
        action = "unchanged"
    else:
        action = "upgraded" if slots else "installed"
        slots = _switch(prefix, slots, package)

    result = {
        "action": action,
        "prefix": str(prefix),
        "current": slots.get("current"),
        "previous": slots.get("previous"),
    }
    if args.command == "doctor":
        result["cache_files"] = sum(
            len(items) for slot in caches.values() for items in slot.values()
        )
    if installing and package.linked:
        ready = _warm_linked(prefix, package.pin)
        result["desktop_ui"] = "ready" if ready else "pending"
        if not ready:
            result["hint"] = "Open a panel to connect, or start the matching DCC Buddy Desktop."
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (
        ("install", "Install or upgrade an extracted, pinned release"),
        ("doctor", "Check the receipt and both releases without writing"),
        ("rollback", "Exchange the active and previous releases"),
        ("uninstall", "Remove a verified private installation"),
    ):
        command = commands.add_parser(name, help=description, allow_abbrev=False)
        command.add_argument("--prefix", required=True, help="Private DCC Buddy directory")
        if name == "install":
            command.add_argument("--source", required=True, help="Extracted DCC-Buddy directory")
        if name in ("install", "doctor"):
            command.add_argument(
                "--manifest-sha256",
                required=name == "install",
                help="Trusted SHA-256 of the exact manifest.json bytes",
            )
    args = parser.parse_args(argv)
    try:
        print(json.dumps(_run(args), sort_keys=True))
    except (OSError, ValueError, RecursionError) as error:
        print("DCC Buddy: {}".format(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
