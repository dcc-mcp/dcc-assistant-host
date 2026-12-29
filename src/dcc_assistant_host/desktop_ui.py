"""Native-only, content-addressed DCC Buddy UI cache. No session or WebView access."""

import errno
import hashlib
import http.client
import io
import os
import re
import socket
import stat
import threading
import zipfile
import zlib
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from . import bundle, desktop, installer, launch_protocol, motion_archive
from .context import SourceContext

_MAX_BYTES = 32 * 1024 * 1024
_TIMEOUT = 10
_MARKER = ".release-sha256"
_LINK = "linked-ui.sha256"
_RETRY = "Start the matching DCC Buddy Desktop, run desktop_ui.prewarm() and retry."
_CACHE_ERROR = (
    "Cannot use the private DCC Buddy UI cache. "
    "Check its permissions, links and unexpected files before retrying."
)
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dcc-buddy-ui")
_activation = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dcc-buddy-wake")
_guard = threading.Lock()
_pending = None


class _CacheMiss(bundle.NotReady):
    """Only missing or corrupt regular files can be re-fetched automatically."""


class _Offline(bundle.NotReady):
    """No descriptor or no listener. A bad descriptor or reply is never a wake signal."""


class _Publishing(bundle.NotReady):
    """Another process is preparing this digest."""


def _pin():
    pin = bundle.PIN
    if type(pin) is not bundle.Release or not re.fullmatch("[a-f0-9]{64}", pin.sha256):
        raise bundle.NotReady("This SDK has no reviewed DCC Buddy web release.")
    if not {"index.html", "host.js"}.issubset(bundle._ASSETS):
        raise bundle.NotReady("The SDK web asset manifest is incomplete.")
    return pin


def _cache_directory(create):
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", ""))
        name = "dcc-buddy-ui-cache"
    else:
        base = Path.home()
        name = ".dcc-buddy-ui-cache"
    if not base.is_absolute():
        raise ValueError("Missing private cache location")
    root, exists = installer._local_directory(base / name, allow_new=create)
    if os.name == "nt":
        installer._private_prefix(root, exists)
    else:
        info = root.parent.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("Expected a private home directory")
        if any(os.path.lexists(str(p / installer.RECEIPT)) for p in root.parents):
            raise ValueError("Cannot cache inside an installation")
    package = Path(bundle.__file__).resolve().parent
    if package.parent in root.parents or os.path.lexists(str(root / installer.RECEIPT)):
        raise ValueError("Cannot cache inside an installation")
    if not exists:
        try:
            installer._mkdir_private(root)
        except FileExistsError:
            pass  # Another native client created it. Check the winner too.
    info = installer._plain(root, directory=True)
    if os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("Expected a private cache")
    return root


def _contents(root):
    """Enumerate only SDK-owned names, checking parents before visiting children."""
    directories = installer._inventory(bundle._ASSETS)
    directories[""].add(_MARKER)
    for relative, expected in directories.items():
        folder = root / relative
        try:
            installer._plain(folder, directory=True)
        except FileNotFoundError:
            if not relative:
                return
            continue
        names = set(os.listdir(str(folder)))
        if names - expected:
            raise ValueError("Unexpected UI cache contents")
        for name in names:
            key = relative + "/" + name if relative else name
            if key not in directories:
                path = folder / name
                yield key, path, installer._plain(path).st_size


def _verified(root, pin):
    """Only missing or corrupted regular files are eligible for automatic recovery."""
    files = list(_contents(root))
    if len(files) != len(bundle._ASSETS) + 1:
        return False
    marker = (pin.sha256 + "\n").encode("ascii")
    if sum(size for _, _, size in files) > _MAX_BYTES + len(marker):
        return False
    for key, path, size in files:
        data = installer._read(path, size)
        if key == _MARKER:
            if data != marker:
                return False
        elif hashlib.sha256(data).hexdigest() != bundle._ASSETS[key]:
            return False
    return True


def cached_entry() -> Path:
    """Read only. Revalidate the complete pinned tree without contacting Desktop."""
    pin = _pin()
    try:
        root = _cache_directory(create=False) / pin.sha256
        if _verified(root, pin):
            return root / "index.html"
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RuntimeError):
        raise bundle.NotReady(_CACHE_ERROR) from None
    raise _CacheMiss("The shared DCC Buddy page is not ready. " + _RETRY)


def _linked_marker():
    return Path(bundle.__file__).resolve().with_name(_LINK)


def is_linked():
    """A packaging hint picks the loader. The worker still checks the signed-off digest."""
    return getattr(bundle, "LINKED_KIT", False) is True


def _check_marker(marker, pin):
    try:
        if installer._read(marker, 65) != (pin.sha256 + "\n").encode("ascii"):
            raise ValueError("Wrong linked marker")
    except (OSError, ValueError):
        raise bundle.NotReady("Invalid linked DCC Buddy installation. Reinstall the kit.") from None


def linked_entry(marker) -> Path:
    """The synchronous API may prewarm the cache but never starts Desktop."""
    _check_marker(marker, _pin())
    try:
        return cached_entry()
    except _CacheMiss:
        prewarm()
        raise bundle.NotReady(
            "DCC Buddy is preparing the page. Start the matching Desktop and reopen the panel."
        ) from None


def _endpoint():
    try:
        port, identity = desktop.desktop_endpoint(with_identity=True)
    except FileNotFoundError:
        raise _Offline("DCC Buddy Desktop is unavailable. " + _RETRY) from None
    except (OSError, AttributeError, TypeError, ValueError, RecursionError):
        raise bundle.NotReady("DCC Buddy Desktop is unavailable. " + _RETRY) from None
    if type(port) is not int or not 0 < port <= 65535 or not identity:
        raise ValueError("Invalid Desktop endpoint")
    return port, identity


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise CancelledError()


def _read_response(response, cancelled):
    length = response.getheader("Content-Length")
    transfer = response.getheader("Transfer-Encoding")
    if (
        response.status != 200
        or response.getheader("Content-Encoding", "identity").lower() != "identity"
        or response.getheader("Content-Range") is not None
        or (transfer is not None and (transfer.lower() != "chunked" or length is not None))
        or (length is not None and (not length.isdigit() or not 0 < int(length) <= _MAX_BYTES))
    ):
        raise bundle.NotReady("Desktop did not provide the pinned web release. " + _RETRY)
    data = io.BytesIO()
    deadline = monotonic() + _TIMEOUT
    while data.tell() <= _MAX_BYTES:
        _check_cancelled(cancelled)
        chunk = response.read1(min(256 * 1024, _MAX_BYTES + 1 - data.tell()))
        if monotonic() > deadline:
            raise TimeoutError("Desktop UI transfer timed out")
        if not chunk:
            break
        data.write(chunk)
    if data.tell() > _MAX_BYTES or (length is not None and data.tell() != int(length)):
        raise ValueError("Incorrect web archive size")
    return data


def _download(pin, cancelled, progress):
    port, identity = _endpoint()
    _check_cancelled(cancelled)
    # HTTPConnection has no proxy, cookie jar or redirect handler. The descriptor
    # supplies only a port, never a URL or a path consumed by this client.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=_TIMEOUT)
    try:
        route = "/assistant/v1/ui/{}/bundle.zip".format(pin.sha256)
        try:
            connection.request(
                "GET", route, headers={"Accept": "application/zip", "Connection": "close"}
            )
        except ConnectionRefusedError:
            raise _Offline("DCC Buddy Desktop is unavailable. " + _RETRY) from None
        if progress:
            progress("downloading")
        with connection.getresponse() as response:
            data = _read_response(response, cancelled)
    finally:
        connection.close()
    try:
        current = _endpoint()
    except _Offline:
        # The first request reached a listener. Do not wake or retry a changed owner.
        current = None
    if current != (port, identity):
        raise ValueError("Desktop changed during download")
    if progress:
        progress("verifying")
    if hashlib.sha256(data.getbuffer()).hexdigest() != pin.sha256:
        raise ValueError("Web archive SHA-256 mismatch")
    data.seek(0)
    return data


def _release_files(pin, cancelled, progress):
    """Authenticate the ZIP and every member before any asset reaches disk."""
    try:
        with _download(pin, cancelled, progress) as data, zipfile.ZipFile(data) as archive:
            entries = archive.infolist()
            expanded = sum(e.file_size for e in entries)
            motion_archive._manifest(entries, len(bundle._ASSETS), expanded)
            special = stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT
            if any(e.external_attr & special for e in entries):
                raise ValueError("Unexpected Windows directory or reparse point")
            if {e.filename for e in entries} != set(bundle._ASSETS):
                raise ValueError("Unreviewed UI archive inventory")
            files = {}
            for name, digest in bundle._ASSETS.items():
                _check_cancelled(cancelled)
                asset = archive.read(name)
                if hashlib.sha256(asset).hexdigest() != digest:
                    raise ValueError("Web asset SHA-256 mismatch")
                files[name] = asset
            return files
    except bundle.NotReady:
        raise
    except (
        OSError,
        ValueError,
        RuntimeError,
        http.client.HTTPException,
        zipfile.BadZipFile,
        EOFError,
        zlib.error,
    ):
        raise bundle.NotReady("Could not verify the shared DCC Buddy page. " + _RETRY) from None


def _write_release(files, root, pin):
    for relative in installer._inventory(files):
        if relative:
            (root / relative).mkdir(mode=0o700)
    for name, asset in files.items():
        with (root / name).open("xb") as target:
            target.write(asset)
    with (root / _MARKER).open("xb") as marker:
        marker.write((pin.sha256 + "\n").encode("ascii"))


@contextmanager
def _publisher(path, *, wait=True):
    """Serialize cold starts across DCC processes. Closing releases a crashed writer's lock."""
    try:
        stream = path.open("xb")
    except FileExistsError:
        info = installer._plain(path)
        if info.st_size:
            raise ValueError("Invalid cache lock")
        stream = path.open("rb")
    with stream:
        if not os.path.samestat(installer._plain(path), os.fstat(stream.fileno())):
            raise ValueError("Cache lock changed")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                flags = fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(stream.fileno(), flags)
        except OSError as exc:
            if not wait and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise _Publishing("Waiting for the shared DCC Buddy page.") from None
            raise
        yield


def _publish(cache, pin, files):
    root = cache / pin.sha256
    staging = cache / (".staging-" + uuid4().hex)
    installer._mkdir_private(staging)
    try:
        _write_release(files, staging, pin)
        if not _verified(staging, pin):
            raise ValueError("Incomplete web release")
        if os.path.lexists(str(root)):
            # Preserve damaged files. Never recursively delete or edit a live mount.
            if _verified(root, pin):
                return
            root.rename(cache / (".damaged-" + uuid4().hex))
        staging.rename(root)
    finally:
        if os.path.lexists(str(staging)):
            _discard_staging(staging)


def _prepare(cancelled=None, progress=None):
    pin = _pin()
    try:
        cache = _cache_directory(create=True)
        root = cache / pin.sha256
        if _verified(root, pin):
            return root / "index.html"
        with _publisher(cache / (pin.sha256 + ".lock"), wait=cancelled is None):
            _check_cancelled(cancelled)
            if _verified(root, pin):
                return root / "index.html"
            files = _release_files(pin, cancelled, progress)
            _check_cancelled(cancelled)
            _publish(cache, pin, files)
            if not _verified(root, pin):
                raise ValueError("Published web release changed")
        return root / "index.html"
    except bundle.NotReady:
        raise
    except (OSError, ValueError, RuntimeError):
        raise bundle.NotReady(_CACHE_ERROR) from None


def _discard_staging(root):
    """Only remove this writer's unpublished, known files."""
    for _, path, _ in list(_contents(root)):
        path.unlink()
    for relative in reversed(list(installer._inventory(bundle._ASSETS))):
        folder = root / relative
        if folder.exists():
            installer._plain(folder, directory=True)
            folder.rmdir()


def prewarm():
    """Return a Future[Path]. Only the worker may fetch the installed SDK's exact ZIP."""
    global _pending
    with _guard:
        if _pending is None or _pending.done():
            _pending = _worker.submit(_prepare)
        return _pending


class LinkedPage:
    """One visible panel's recovery. No Qt objects or host callbacks cross threads."""

    def __init__(self, source):
        self._cancelled = threading.Event()
        self._probe = None
        self.stage = "preparing"
        self._hint = ()
        if (
            isinstance(source, SourceContext)
            and source.instance_id
            and UUID(source.instance_id).version == 4
        ):
            self._hint = (source.dcc, source.instance_id, os.getpid())
        self.start_manually = False

    def cancel(self):
        self._cancelled.set()
        if self._probe is not None:
            self._probe.cancel()

    def submit(self):
        """Return a future for a verified path, or None while waiting for Desktop."""
        return _worker.submit(self._attempt)

    def _progress(self, stage):
        # Transfer progress means the GET reached a listener. Never wake
        # again if the service disappears after accepting our request.
        self._hint = None
        self.stage = stage

    def _wake(self, marker, pin, hint):
        _check_marker(marker, pin)
        _check_cancelled(self._cancelled)
        self.stage = "starting"
        self.start_manually = (
            os.environ.get("DCC_BUDDY_AUTOSTART") == "1"
            or os.environ.get("DCC_BUDDY_LAUNCH_DESKTOP", "1") != "1"
            or not launch_protocol.request_launch(*hint)
        )
        if self.start_manually:
            self.stage = "manual"

    def _check_desktop(self, marker, pin, hint):
        """A verified hot page can mount independently of this one startup check."""
        _check_cancelled(self._cancelled)
        try:
            port, _ = _endpoint()
            # A stale descriptor alone is not proof of a running Desktop. Never
            # issue a second GET, send a grant or wake on an ambiguous timeout.
            with socket.create_connection(("127.0.0.1", port), timeout=3):
                return
        except (_Offline, ConnectionRefusedError):
            self._wake(marker, pin, hint)
        except (OSError, ValueError, bundle.NotReady):
            return

    def _attempt(self):
        _check_cancelled(self._cancelled)
        marker, pin = _linked_marker(), _pin()
        _check_marker(marker, pin)
        try:
            entry = _prepare(self._cancelled, self._progress)
        except _Publishing:
            self.stage = "preparing"
            return None
        except _Offline:
            # Retry on the panel's timer, never sleep under the publisher lock or
            # occupy the shared worker while another client can populate the cache.
            if self._hint is not None:
                hint, self._hint = self._hint, None
                self._wake(marker, pin, hint)
            else:
                self.stage = "manual" if self.start_manually else "waiting"
            return None
        _check_cancelled(self._cancelled)
        _check_marker(marker, pin)
        if self._hint is not None:
            # Consume the activation opportunity even when Desktop is already
            # online. A later exit is the user's decision, not a new open.
            hint, self._hint = self._hint, None
            self._probe = _activation.submit(self._check_desktop, marker, pin, hint)
        return entry
