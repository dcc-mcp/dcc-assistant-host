"""Closed draft-input protocol for a verified, sessionless Desktop workbench."""

import re
from uuid import UUID

from .context import canonical_id

_BASE = {"version", "port", "webSha256", "frameId", "action"}
_RECORDING = _BASE | {"recordingId"}
_LANGUAGES = ("zh-CN", "en-US")
_TERMINAL = ("ended", "cancelled", "error")
_STATES = ("starting", "listening", "finishing") + _TERMINAL
_DEVICE = re.compile(
    r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])(?: *\.|$)", re.IGNORECASE
)


def _uuid4(value):
    return (
        type(value) is str
        and len(value) == 36
        and canonical_id(value) == value
        and value != "00000000-0000-4000-8000-000000000000"
        and UUID(value).version == 4
    )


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


def _local_directory(value):
    # Validate the broker's single picker receipt lexically, even on non-Windows hosts.
    # Resolving or probing the directory here could itself cause network access.
    if (
        not _bounded_text(value, 4096)
        or not re.match(r"^[A-Za-z]:[\\/]", value)
        or re.search(r'[:<>"|?*\x00-\x1f\x7f-\x9f]', value[2:])
    ):
        return False
    return all(
        part and not part.endswith((".", " ")) and not _DEVICE.match(part)
        for part in re.split(r"[\\/]", value[3:])
    )


def receipt(request, value):
    """Return a fresh public value or reject the entire untrusted response."""
    if type(value) is not dict:
        raise RuntimeError("Invalid workbench result")
    action = request["action"]
    if action == "capabilities":
        languages = value.get("languages")
        if (
            value.keys() != {"folder", "languages"}
            or type(value["folder"]) is not bool
            or type(languages) is not list
            or len(languages) > len(_LANGUAGES)
            or any(type(item) is not str or item not in _LANGUAGES for item in languages)
            or len(set(languages)) != len(languages)
        ):
            raise RuntimeError("Invalid workbench capabilities")
        return {"folder": value["folder"], "languages": list(languages)}
    if action == "pickFolder":
        directory = value.get("directory")
        if value.keys() != {"directory"} or (
            directory is not None and not _local_directory(directory)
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
        self.recording = None

    def accepts(self, request):
        if any(request[key] != self.hint[key] for key in ("version", "port", "webSha256")):
            return False
        action = request["action"]
        if action == "capabilities":
            return self.recording is None or request["frameId"] != self.frame
        if request["frameId"] != self.frame:
            return False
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
            return cancel
        if action == "start":
            # An unreadable reply can still mean the broker started recording.
            self.recording = request["recordingId"]
        elif action == "cancel":
            self.recording = None
        return None

    def complete(self, request, result):
        if request["action"] == "capabilities":
            self.frame = request["frameId"]
            self.folder = result["folder"]
            self.languages = tuple(result["languages"])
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
