"""Closed input protocol for a verified, sessionless Desktop workbench."""

import re
from uuid import UUID

from . import bundle
from .context import SUPPORTED_HOSTS, canonical_id

_BASE = {"version", "port", "webSha256", "frameId", "action"}
_RECORDING = _BASE | {"recordingId"}
LINK_ACTIONS = ("revealFile", "selectObject")
_NODE_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LANGUAGES = ("zh-CN", "en-US")
_TERMINAL = ("ended", "cancelled", "error")
_STATES = ("starting", "listening", "finishing") + _TERMINAL
_DEVICE = re.compile(
    r"(?:con|prn|aux|nul|conin\$|conout\$|clock\$|(?:com|lpt)[0-9¹²³])(?: *\.|$)", re.IGNORECASE
)


def _uuid4(value):
    return (
        type(value) is str
        and len(value) == 36
        and canonical_id(value) == value
        and value != "00000000-0000-4000-8000-000000000000"
        and UUID(value).version == 4
    )


def supported_links(host):
    """Bound the broker's offer by the installed reviewed web version and host."""
    if (
        getattr(bundle.PIN, "version", None) not in ("0.1.10", "0.1.11")
        or host not in SUPPORTED_HOSTS
    ):
        return ()
    return LINK_ACTIONS if host == "maya" else ("revealFile",)


def _drive_parts(value):
    """Split a bounded local Windows path without consulting the filesystem."""
    if not re.match(r"^[A-Za-z]:[\\/]", value) or re.search(
        r'[:<>"|?*\x00-\x1f\x7f-\x9f]', value[2:]
    ):
        return None
    parts = re.split(r"[\\/]", value[3:])
    if any(not part or part.endswith((".", " ")) or _DEVICE.match(part) for part in parts):
        return None
    return parts


def _link_path(value, *, scene=False):
    # Never expand, resolve, open or stat a user-supplied path in the host.
    if (
        type(value) is not str
        or len(value) > 1024
        or not value.isprintable()
        or len(value.encode("utf-8")) > 1024
        or "'" in value
        or "\x60" in value
        or ("/" in value and "\\" in value)
    ):
        return False
    parts = _drive_parts(value)
    if not parts or any(part.startswith(" ") for part in parts):
        return False
    if scene:
        stem, _, ext = parts[-1].rpartition(".")
        return bool(stem) and ext.lower() in ("ma", "mb")
    return True


def _maya_node(value):
    # Every accepted segment is ASCII, so the character and UTF-8 limits agree.
    if type(value) is not str or not 0 < len(value) <= 256:
        return False
    nodes = value[1:].split("|") if value.startswith("|") else [value]
    return all(_NODE_PART.fullmatch(part) for node in nodes for part in node.split(":"))


def checked_payload(request):
    """Detach just the flat, immutable wire values before crossing a thread boundary."""
    if type(request) is not dict or not _BASE <= request.keys():
        raise ValueError("Invalid workbench input")
    action = request["action"]
    if (
        type(action) is not str
        or type(request["version"]) is not int
        or request["version"] != 1
        or type(request["port"]) is not int
        or not 1 <= request["port"] <= 65535
        or type(request["webSha256"]) is not str
        or not re.fullmatch("[0-9a-f]{64}", request["webSha256"])
        or not _uuid4(request["frameId"])
    ):
        raise ValueError("Invalid workbench input")
    if action in ("capabilities", "pickFolder"):
        expected = _BASE
    elif action == "revealFile":
        expected = _BASE | {"path"}
        if not _link_path(request.get("path")):
            raise ValueError("Invalid workbench file")
    elif action == "selectObject":
        expected = _BASE | {"scene", "object"}
        if not _link_path(request.get("scene"), scene=True):
            raise ValueError("Invalid workbench scene")
        if not _maya_node(request.get("object")):
            raise ValueError("Invalid workbench node")
    elif action in ("start", "read", "finish", "cancel"):
        expected = _RECORDING
        if not _uuid4(request.get("recordingId")):
            raise ValueError("Invalid workbench recording")
        if action == "start":
            expected = expected | {"language"}
            if type(request.get("language")) is not str or request["language"] not in _LANGUAGES:
                raise ValueError("Invalid workbench language")
    else:
        raise ValueError("Unsupported workbench input")
    if request.keys() != expected:
        raise ValueError("Unexpected workbench fields")
    return dict(request)


def _bounded_text(value, limit):
    if type(value) is not str or len(value) > limit:
        return False
    try:
        return len(value.encode("utf-16-le")) <= 2 * limit
    except UnicodeEncodeError:
        return False


def _choices(items, allowed):
    return (
        type(items) is list
        and len(items) <= len(allowed)
        and all(type(item) is str and item in allowed for item in items)
        and len(set(items)) == len(items)
    )


def receipt(request, value):
    """Return a fresh public value or reject the entire untrusted response."""
    if type(value) is not dict:
        raise RuntimeError("Invalid workbench result")
    action = request["action"]
    if action == "capabilities":
        if (
            value.keys() not in ({"folder", "languages"}, {"folder", "languages", "links"})
            or type(value["folder"]) is not bool
            or not _choices(value["languages"], _LANGUAGES)
            or ("links" in value and not _choices(value["links"], LINK_ACTIONS))
        ):
            raise RuntimeError("Invalid workbench capabilities")
        result = {"folder": value["folder"], "languages": list(value["languages"])}
        if "links" in value:
            result["links"] = list(value["links"])
        return result
    if action in LINK_ACTIONS:
        # Only the bound broker can attest to the actual file or scene selection.
        if type(value.get("action")) is not str or value["action"] != action:
            raise RuntimeError("Unexpected workbench link receipt")
        if action == "revealFile":
            if value.keys() != {"action", "revealed"} or value["revealed"] is not True:
                raise RuntimeError("Unconfirmed file selection")
        elif (
            value.keys() != {"action", "selected"}
            or type(value["selected"]) is not str
            or value["selected"] != request["object"]
        ):
            raise RuntimeError("Unconfirmed object selection")
        return dict(value)
    if action == "pickFolder":
        directory = value.get("directory")
        if value.keys() != {"directory"} or (
            directory is not None
            and (not _bounded_text(directory, 4096) or not _drive_parts(directory))
        ):
            raise RuntimeError("Invalid workbench directory")
        return {"directory": directory}

    required = {"recordingId", "state", "text", "partial"}
    if (
        value.keys() not in (required, required | {"error"})
        or type(value["recordingId"]) is not str
        or value["recordingId"] != request["recordingId"]
        or type(value["state"]) is not str
        or value["state"] not in _STATES
        or (action == "cancel" and value["state"] not in ("cancelled", "error"))
        or not _bounded_text(value["text"], 8192)
        or not _bounded_text(value["partial"], 8192)
    ):
        raise RuntimeError("Invalid workbench dictation")
    if "error" in value and (
        value["state"] not in ("cancelled", "error")
        or type(value["error"]) is not str
        or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value["error"])
    ):
        raise RuntimeError("Invalid workbench dictation error")
    result = dict(value)
    if result["state"] in ("cancelled", "error"):
        result.update(text="", partial="")
    return result


class Binding:
    """Private to the serialized transport. A frame is never a conversation."""

    def __init__(self, hint, owner, grant, agent):
        self.hint = dict(hint)
        self.owner = owner
        self.grant = grant
        self.agent = agent
        self.generation = object()
        self.receipts = object()
        self.frame = None
        self.folder = False
        self.languages = ()
        self.links = ()
        self.recording = None

    def accepts(self, request):
        if any(request[key] != self.hint[key] for key in ("version", "port", "webSha256")):
            return False
        action = request["action"]
        if action == "capabilities":
            return self.recording is None or request["frameId"] != self.frame
        if request["frameId"] != self.frame:
            return False
        if action in LINK_ACTIONS:
            return self.recording is None and action in self.links
        if action == "pickFolder":
            return self.folder and self.recording is None
        if action == "start":
            return self.recording is None and request["language"] in self.languages
        return self.recording == request["recordingId"]

    def begin(self, request):
        """Reserve the operation and return any retiring frame's one-shot cancellation."""
        action = request["action"]
        if action in ("capabilities", "start", "cancel"):
            self.receipts = object()
        if action == "capabilities":
            cancel = self.take_cancel()
            self.generation = object()
            self.frame = None
            self.folder = False
            self.languages = ()
            self.links = ()
            return cancel
        if action == "start":
            # An unreadable reply can still mean the broker started recording.
            self.recording = request["recordingId"]
        return None

    def complete(self, request, result):
        if request["action"] == "capabilities":
            self.frame = request["frameId"]
            self.folder = result["folder"]
            self.languages = tuple(result["languages"])
            self.links = tuple(result.get("links", ()))
        elif result.get("state") in _TERMINAL:
            self.receipts = object()
            self.recording = None

    def take_cancel(self):
        if self.recording is None:
            return None
        self.receipts = object()
        recording, self.recording = self.recording, None
        return {
            "version": 1,
            "port": self.hint["port"],
            "webSha256": self.hint["webSha256"],
            "frameId": self.frame,
            "action": "cancel",
            "recordingId": recording,
        }
