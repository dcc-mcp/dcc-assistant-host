"""Windows Desktop activation. A launch hint never authorizes a DCC call."""

import os
import re
import sys
import threading
from pathlib import Path
from time import monotonic
from urllib.parse import urlencode
from uuid import UUID

from .context import SUPPORTED_HOSTS, canonical_id

_PROTOCOL = "dcc-buddy://launch"
_HANDLER = re.compile(r'"([a-z]:\\[^"\x00-\x1f]+\\dcc-mcp-desktop\.exe)" --protocol "%1"', re.I)
_LOCK = threading.Lock()
_COOLDOWN = 5.0
_last_launch = None


def launch_url(dcc_type=None, instance_id=None, pid=None):
    """Accept a bare launch or a complete Core identity, never a partial hint."""
    if dcc_type is None and instance_id is None and pid is None:
        return _PROTOCOL
    if not isinstance(dcc_type, str) or dcc_type not in SUPPORTED_HOSTS:
        raise ValueError("Unsupported DCC host")
    instance = canonical_id(instance_id)
    if (
        not instance
        or UUID(instance).version != 4
        or type(pid) is not int
        or not 0 < pid <= 0xFFFFFFFF
    ):
        raise ValueError("Invalid DCC instance identity")
    return _PROTOCOL + "?" + urlencode({"dcc": dcc_type, "instanceId": instance, "dccPid": pid})


def _registered():
    """Avoid opening the Windows app chooser when Desktop is absent or uninstalled."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "dcc-buddy") as key:
        if winreg.QueryValueEx(key, "URL Protocol") != ("", winreg.REG_SZ):
            return False
        with winreg.OpenKey(key, r"shell\open\command") as command:
            value, kind = winreg.QueryValueEx(command, None)
            match = _HANDLER.fullmatch(value) if kind == winreg.REG_SZ else None
            if not match:
                return False
            try:
                winreg.QueryValueEx(command, "DelegateExecute")
            except FileNotFoundError:
                return Path(match.group(1)).is_file()
            return False


def request_launch(dcc_type=None, instance_id=None, pid=None):
    """Request one shell activation per process burst, from a panel worker only."""
    global _last_launch
    if sys.platform != "win32" or os.environ.get("DCC_BUDDY_AUTOSTART") == "1":
        return False
    if os.environ.get("DCC_BUDDY_LAUNCH_DESKTOP", "1") != "1":
        return False
    try:
        url = launch_url(dcc_type, instance_id, pid)
        if pid is not None and pid != os.getpid():
            return False
        with _LOCK:
            if _last_launch is not None and monotonic() - _last_launch < _COOLDOWN:
                return True
            if not _registered():
                return False
            os.startfile(url)
            _last_launch = monotonic()
            return True
    except (ImportError, AttributeError, OSError, ValueError):
        return False
