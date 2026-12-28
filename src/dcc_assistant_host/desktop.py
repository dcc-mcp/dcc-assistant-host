"""Native-only client for the Desktop embedded assistant contract."""

import base64
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from . import run_input
from .context import SUPPORTED_HOSTS, UnconfirmedHandoff, canonical_id

_ROUTE = "/assistant/v1"
_WRITE_TIMEOUT = 60
_MAX_RESPONSE = 4 * 1024 * 1024
_MAX_NOTE = 2048
_MAX_TEXT = 4096
_MAX_IMAGE = 1024 * 1024
_MAX_REPLY = 32768
_MAX_FIELD = 256
_TURN_FIELDS = {"referenceSessionIds", "skillIds", "attachments"}
_DIRECTIONS = {"handoffTargetId": "targets", "handoffId": "handoffs"}
_ACTIONS = {"openSession": "open", "createSession": "create", "send": "send", "cancel": "cancel"}
_WORKSPACE_OPERATIONS = {"chooseWorkspace": "chooseWorkspace", "clearWorkspace": "clearWorkspace"}
_INSPECTION_KINDS = frozenset({"structure", "modelViews"})
_INSPECTION_FIELDS = frozenset({"nodeName", "attribute"})
_DICTATION_ACTIONS = frozenset({"start", "read", "finish", "cancel"})
_DICTATION_LANGUAGES = frozenset({"zh-CN", "en-US"})
_DICTATION_STATES = frozenset({"starting", "listening", "finishing", "ended", "cancelled", "error"})
_DICTATION_TEXT_LIMIT = 8192
_DICTATION_ERROR_LIMIT = 64
_ACTIVE_STATUSES = frozenset({"queued", "running", "retry_wait", "cancel_requested"})
_TERMINAL_EVENTS = frozenset({"prompt.completed", "prompt.failed", "prompt.cancelled"})
_ACTIVITY_TOOL_EVENTS = frozenset(
    {
        "prompt.tool.started",
        "prompt.tool.updated",
        "prompt.tool.completed",
        "prompt.tool.failed",
        "prompt.tool.cancelled",
    }
)
_ACTIVITY_APPROVAL_EVENTS = frozenset({"prompt.approval.requested", "prompt.approval.resolved"})
_ACTIVITY_LIMIT = 32
_ACTIVITY_ID_LIMIT = 1024
_RECONNECT_INTERVAL = 2.0
_SERVICE = Path(__file__).resolve().parent / "_native" / "dcc-buddy-service.exe"
_service_lock = threading.Lock()
_service_process = None
_retry_service_after = 0.0


def _start_packaged_service():
    """Only a staged Windows installation may opt into launching its local broker."""
    if sys.platform != "win32" or os.environ.get("DCC_BUDDY_AUTOSTART") != "1":
        return
    global _service_process, _retry_service_after
    with _service_lock:
        if _service_process is not None and _service_process.poll() is None:
            return
        now = monotonic()
        if now < _retry_service_after:
            return
        _retry_service_after = now + 15
        if not _SERVICE.is_file() or _SERVICE.is_symlink():
            return
        marker = _SERVICE.with_name(".service-sha256")
        if marker.is_symlink() or not marker.is_file():
            raise RuntimeError("Missing DCC Buddy service digest")
        expected = marker.read_text(encoding="ascii").strip()
        digest = hashlib.sha256()
        with _SERVICE.open("rb") as binary:
            for block in iter(lambda: binary.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise RuntimeError("DCC Buddy service digest mismatch")
        _service_process = subprocess.Popen(
            [str(_SERVICE)],
            cwd=str(_SERVICE.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )


class _DesktopRejected(RuntimeError):
    def __init__(self, status):
        super().__init__("Desktop rejected the Assistant operation")
        self.status = status


def _fits(value, limit):
    try:
        return isinstance(value, str) and len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _workspace(row):
    """Project only the verified top-level workspace selection."""
    if not isinstance(row, dict) or row.get("supported") is not True:
        return None
    result = {"supported": True}
    feature = row.get("progressAttempts")
    if type(feature) is bool:
        result["progressAttempts"] = feature
    selected = row.get("selected")
    if selected is not None:
        if not isinstance(selected, dict):
            return None
        workspace_id = canonical_id(selected.get("id"))
        label = selected.get("label")
        if (
            workspace_id is None
            or not isinstance(label, str)
            or not 1 <= len(label) <= 96
            or any(char in label for char in "/\\\x00")
            or any(ord(char) < 32 or ord(char) == 127 for char in label)
        ):
            return None
        result["selected"] = {"id": workspace_id, "label": label}
    return result


def _inspection_kind(skill):
    if not isinstance(skill, dict):
        return None
    kind = skill.get("inspection")
    return kind if isinstance(kind, str) and kind in _INSPECTION_KINDS else None


def _inspection_value(value, *, node=False):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 512:
        raise ValueError("Invalid inspection input")
    path = value[1:] if node and value.startswith("|") else value
    parts = re.split(r"[|:]", path) if node else [path]
    if not all(re.fullmatch(r"[^\W\d]\w*", part) for part in parts):
        raise ValueError("Expected an exact object or field name")
    return value


def _identity(row):
    if not isinstance(row, dict):
        return None
    instance = canonical_id(row.get("instanceId"))
    dcc, pid = row.get("dccType"), row.get("pid")
    if not instance or not _nonblank(dcc) or type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        return None
    return {"instanceId": instance, "dccType": dcc, "pid": pid}


def _label(row):
    if not isinstance(row, dict):
        return None
    handle = canonical_id(row.get("id"))
    if not handle or not _nonblank(row.get("label")) or not isinstance(row.get("detail"), str):
        return None
    return {"id": handle, "label": row["label"], "detail": row["detail"]}


def _receipt(row, sender, session=None):
    """Allow legacy summaries. New locator fields must agree with their owner and record."""
    item = _label(row)
    if not item:
        return None
    sha = row.get("sha256")
    if (
        not isinstance(sha, str)
        or not re.fullmatch("[0-9a-fA-F]{64}", sha)
        or row.get("kind", "handoff") != "handoff"
        or canonical_id(row.get("clientId", sender)) != sender
        or canonical_id(row.get("recordId", item["id"])) != item["id"]
        or ("contextId" in row and not _nonblank(row["contextId"]))
        or (session is not None and row.get("contextId", session) != session)
    ):
        return None
    for field in ("sha256", "kind", "clientId", "contextId", "recordId"):
        if field in row:
            item[field] = row[field]
    return item


def _peer(row, local):
    peer = _identity(row)
    if peer and peer["instanceId"] != local["instanceId"] and peer["pid"] != local["pid"]:
        return peer
    return None


def _target(row, local):
    label, peer = _label(row), _peer(row, local)
    return {**label, **peer} if label and peer else None


def _incoming(row, local):
    if not isinstance(row, dict) or _identity(row.get("target")) != local:
        return None
    source = _peer(row.get("source"), local)
    if not source or not _fits(row.get("note"), _MAX_NOTE):
        return None
    item = _receipt(row, source["instanceId"])
    if item:
        # Older brokers included the note. Only the broker should resolve its contents.
        item.update(source=source, target=dict(local), note="")
    return item


def _choices(rows, limit, project, local):
    projected = (project(row, local) for row in rows[:limit])
    items = [item for item in projected if item]
    counts = Counter(item["id"] for item in items)
    return [item for item in items if counts[item["id"]] == 1]


def _dcc_skills(rows, choices):
    """Project installation state without turning inventory into permission."""
    if not isinstance(rows, list) or len(rows) > 1024:
        return None, set()
    catalog = {}
    blocked = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("id")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", name):
            if _nonblank(name):
                blocked.add(name)
            continue
        state = row.get("status")
        if name in catalog or state not in ("loaded", "discovered"):
            state = "unavailable"
        catalog[name] = {
            "id": name,
            "status": state,
            "selectable": state != "unavailable"
            and row.get("selectable") is True
            and name in choices,
        }
    return list(catalog.values()), blocked


def _composer(raw, local, session, handoff_version):
    """Copy only fields from the portable composer contract to the web view."""

    def limit(key, maximum):
        value = raw.get(key)
        return min(value, maximum) if type(value) is int and value > 0 else 0

    skills = {}
    if isinstance(raw.get("skills"), list):
        for skill in raw["skills"]:
            if not isinstance(skill, dict) or not _nonblank(skill.get("id")):
                continue
            key = skill["id"]
            label = skill.get("label")
            item = {"id": key, "label": label if _nonblank(label) else key}
            kind = _inspection_kind(skill)
            if kind is not None:
                item["inspection"] = kind
            if isinstance(skill.get("detail"), str):
                item["detail"] = skill["detail"]
            skills.setdefault(key, item)
    raw_inventory = raw.get("dccSkills")
    inventory = []
    if raw_inventory is not None:
        inventory, blocked = _dcc_skills(raw_inventory, skills)
        if inventory is None:
            skills.clear()
            inventory = []
        else:
            for key in blocked:
                skills.pop(key, None)
            for row in inventory:
                if not row["selectable"]:
                    skills.pop(row["id"], None)
    result = {
        "attachmentBytes": limit("attachmentBytes", _MAX_TEXT),
        "imageBytes": limit("imageBytes", _MAX_IMAGE),
        "skills": list(skills.values()),
    }
    if inventory:
        result["dccSkills"] = inventory
    if handoff_version != 1:
        return result
    if isinstance(raw.get("targets"), list):
        targets = _choices(raw["targets"], 7, _target, local)
        counts = Counter(item["instanceId"] for item in targets)
        result["targets"] = [item for item in targets if counts[item["instanceId"]] == 1]
    if isinstance(raw.get("handoffs"), list):
        result["handoffs"] = _choices(raw["handoffs"], 16, _incoming, local)
    if session:
        receipt = _receipt(raw.get("lastHandoff"), local["instanceId"], session)
        if receipt:
            result["lastHandoff"] = receipt
    return result


def _attachment(file, text_limit, image_limit):
    if not isinstance(file, dict) or file.keys() != {"name", "mimeType", "encoding", "data"}:
        raise ValueError("Invalid attachment fields")
    name, data = file["name"], file["data"]
    if not name or not _fits(name, 255) or re.search(r"[/\\\x00-\x1f\x7f-\x9f]", name):
        raise ValueError("Invalid attachment name")
    if not isinstance(data, str) or not data:
        raise ValueError("Empty or invalid attachment")
    if file["encoding"] == "text" and file["mimeType"] == "text/plain":
        if "\0" in data or not _fits(data, text_limit):
            raise ValueError("Invalid UTF-8 text attachment or size")
    elif (
        image_limit
        and file["encoding"] == "base64"
        and file["mimeType"] in ("image/png", "image/jpeg", "image/webp")
        and len(data) <= 4 * ((image_limit + 2) // 3)
    ):
        if not 0 < len(base64.b64decode(data, validate=True)) <= image_limit:
            raise ValueError("Invalid image size")
    else:
        raise ValueError("Unsupported attachment")
    return dict(file)


def _selected_ids(values, available, limit):
    if (
        not isinstance(values, list)
        or len(values) > limit
        or any(not isinstance(key, str) or key not in available for key in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("Invalid or unavailable composer selection")
    return list(values)


def _model_selection(value):
    """Project only bounded model IDs. Provider configuration never reaches the panel."""
    if not isinstance(value, dict):
        return None
    choices = value.get("models")
    if not isinstance(choices, list) or not 1 <= len(choices) <= 128:
        return None
    if any(
        not isinstance(item, str)
        or not re.fullmatch(r"[A-Za-z0-9._/+\[\]:-]{1,160}", item)
        or "://" in item
        for item in choices
    ):
        return None
    current = value.get("current")
    if len(set(choices)) != len(choices) or (current != "@default" and current not in choices):
        return None
    return {"current": current, "models": list(choices)}


class _TurnOptions:
    """Keep IDs and byte limits from one idle snapshot, independent of the mutable view."""

    def __init__(self, composer, references, workspace=None):
        self.references = references
        self.model_selection = None
        self.workspace = workspace
        self.skills = {item["id"] for item in composer["skills"]}
        self.inspections = {
            item["id"]: _inspection_kind(item)
            for item in composer["skills"]
            if _inspection_kind(item) is not None
        }
        self.text_limit = composer["attachmentBytes"]
        self.image_limit = composer["imageBytes"]
        self.choices = {
            key: {item["id"] for item in composer.get(field, [])}
            for key, field in _DIRECTIONS.items()
        }

    def select(self, context, workspace_id=None, skill_id=None):
        fields = context.keys() - _TURN_FIELDS - {"workspaceId"}
        if "inspection" in context:
            fields = fields - {"inspection"}
        if (
            not _TURN_FIELDS.issubset(context)
            or len(fields) > 1
            or not fields <= self.choices.keys()
        ):
            raise ValueError("Invalid turn context fields")
        result = {}
        for key in fields:
            handle = context[key]
            if not isinstance(handle, str) or handle not in self.choices[key]:
                raise ValueError("Invalid or unavailable cross-instance selection")
            result[key] = handle
        outgoing = "handoffTargetId" in context
        result["referenceSessionIds"] = _selected_ids(
            context["referenceSessionIds"], self.references, 0 if fields else 8
        )
        result["skillIds"] = _selected_ids(context["skillIds"], self.skills, 0 if outgoing else 1)
        inspection = context.get("inspection")
        inspection_kind = (
            self.inspections.get(result["skillIds"][0]) if result["skillIds"] else None
        )
        if inspection_kind and fields:
            raise ValueError("Scene evidence cannot be combined with a handoff")
        if inspection is not None:
            if (
                outgoing
                or len(result["skillIds"]) != 1
                or result["skillIds"][0] != skill_id
                or result["skillIds"][0] not in self.inspections
                or not isinstance(inspection, dict)
                or set(inspection) - _INSPECTION_FIELDS
            ):
                raise ValueError("Inspection is not available for this turn")
            kind = self.inspections[result["skillIds"][0]]
            node_name = _inspection_value(inspection.get("nodeName"), node=True)
            attribute = _inspection_value(inspection.get("attribute"))
            if kind != "structure" and inspection.get("attribute") not in (None, ""):
                raise ValueError("Inspection attribute is not available for this skill")
            if node_name is not None or attribute is not None:
                projected = {}
                if node_name is not None:
                    projected["nodeName"] = node_name
                if attribute is not None:
                    projected["attribute"] = attribute
                result["inspection"] = projected
        files = context["attachments"]
        if not isinstance(files, list) or len(files) > (0 if outgoing else 8):
            raise ValueError("Invalid attachments for this turn")
        image_limit = 0 if fields or inspection_kind == "modelViews" else self.image_limit
        selected = self.workspace.get("selected") if self.workspace else None
        if workspace_id is not None and (
            selected is None or workspace_id != selected["id"] or fields
        ):
            raise ValueError("The selected workspace is no longer available")
        result["attachments"] = []
        for file in files:
            item = _attachment(file, self.text_limit, image_limit)
            if item["encoding"] == "base64":
                image_limit = 0
            result["attachments"].append(item)
        if workspace_id is not None:
            result["workspaceId"] = workspace_id
        return result


def _confirm_delivery(response):
    if isinstance(response, dict) and response.get("status") == "delivered":
        handle, sha = response.get("handoffId"), response.get("sha256")
        if (
            isinstance(handle, str)
            and canonical_id(handle) == handle
            and isinstance(sha, str)
            and re.fullmatch("[a-f0-9]{64}", sha)
        ):
            return
    raise UnconfirmedHandoff("Unable to confirm delivery. Check the receipt before retrying.")


def _dictation(value, session, recording):
    """Project one bounded dictation response without routing audio or files."""
    if not isinstance(value, dict) or set(value) - {
        "instanceId",
        "sessionId",
        "recordingId",
        "state",
        "text",
        "partial",
        "error",
    }:
        return None
    if (
        value.get("recordingId") != recording
        or value.get("instanceId", session[0]) != session[0]
        or value.get("sessionId", session[1]) != session[1]
        or not isinstance(value.get("state"), str)
        or value["state"] not in _DICTATION_STATES
    ):
        return None
    result = {
        "instanceId": session[0],
        "sessionId": session[1],
        "recordingId": recording,
        "state": value["state"],
    }
    for key in ("text", "partial"):
        text = value.get(key, "")
        if (
            not isinstance(text, str)
            or len(text) > _DICTATION_TEXT_LIMIT
            or len(text.encode("utf-16-le", "surrogatepass")) > _DICTATION_TEXT_LIMIT * 2
        ):
            return None
        result[key] = "" if value["state"] in ("cancelled", "error") else text
    error = value.get("error")
    if error is not None:
        if not isinstance(error, str) or not 1 <= len(error) <= _DICTATION_ERROR_LIMIT:
            return None
        if any(char in error for char in "\\\r\n") or value["state"] not in ("error", "cancelled"):
            return None
        result["error"] = error
    return result


def _display_preferences(value):
    """Project only the workbench's display choices, never the settings store."""
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        return None
    prefs = {"version": 1}
    for field, allowed in (
        ("theme", ("dark", "light")),
        ("chatFont", ("codex-sans", "antigravity-sans", "crisp-medium")),
        ("reasoningDisplayMode", ("hidden", "minimal", "steps_only", "expanded")),
    ):
        if value.get(field) not in allowed:
            return None
        prefs[field] = value[field]
    if "dictationLocale" in value:
        language = value["dictationLocale"]
        if not isinstance(language, str) or language not in _DICTATION_LANGUAGES:
            return None
        prefs["dictationLocale"] = language
    return prefs


def _dictation_capability(value):
    """Expose just the installed, supported recognizers. A single locale is valid."""
    if not isinstance(value, dict) or value.get("supported") is not True:
        return None
    languages = value.get("languages")
    if (
        not isinstance(languages, list)
        or not 1 <= len(languages) <= len(_DICTATION_LANGUAGES)
        or any(not isinstance(lang, str) or lang not in _DICTATION_LANGUAGES for lang in languages)
        or len(set(languages)) != len(languages)
    ):
        return None
    return {
        "supported": True,
        "languages": [lang for lang in ("zh-CN", "en-US") if lang in languages],
    }


def _descriptor_identity(info, raw):
    return (
        getattr(info, "st_dev", 0),
        getattr(info, "st_ino", 0),
        getattr(info, "st_mtime_ns", 0),
        hashlib.sha256(raw).hexdigest(),
    )


def desktop_endpoint(*, with_identity=False):
    home = os.environ.get("CUEMESH_HOME")
    if not home:
        user = os.environ.get("USERPROFILE") or os.environ.get("HOME") or tempfile.gettempdir()
        home = Path(user) / ".dcc-buddy" / "cuemesh"
    descriptor = Path(home) / "run" / "assistant-v1.json"
    with descriptor.open("rb") as source:
        raw = source.read(4097)
        if with_identity:
            identity = _descriptor_identity(os.fstat(source.fileno()), raw)
    if len(raw) > 4096:
        raise ValueError("Assistant endpoint descriptor is too large")
    endpoint = json.loads(raw)
    if endpoint.get("version") != 1 or not isinstance(endpoint.get("endpoint"), str):
        raise ValueError("Unsupported Assistant endpoint descriptor")
    address = urlsplit(endpoint["endpoint"])
    if (
        address.scheme != "http"
        or address.hostname != "127.0.0.1"
        or address.netloc != "127.0.0.1:{}".format(address.port)
        or not address.port
        or address.path != _ROUTE
        or address.query
        or address.fragment
    ):
        raise ValueError("Assistant endpoint must be an exact loopback address")
    if with_identity:
        return address.port, identity
    return address.port


class DesktopSession:
    """Hold the expiring grant and selected conversation in the originating process."""

    def __init__(self, instance_id, dcc_type):
        if dcc_type not in SUPPORTED_HOSTS:
            raise ValueError("Unsupported Assistant host")
        instance_id = canonical_id(instance_id)
        if instance_id is None:
            raise ValueError("Expected a complete, nonzero instance UUID")
        self._instance = {"dccType": dcc_type, "instanceId": instance_id, "pid": os.getpid()}
        self._activity_namespace = uuid4().hex
        self._reset_connection(None)

    def _post(self, operation, payload, timeout=10):
        if self._instance["pid"] != os.getpid():
            raise RuntimeError("The originating host process changed")
        headers = {"Content-Type": "application/json"}
        if self._grant is not None:
            # The endpoint can be replaced while reading a progress page, closing a
            # panel or finishing a recording. Never carry an old bearer across it.
            if self._endpoint_identity is not None:
                port, _ = self._refresh_endpoint(allow_reconnect=False)
                if port != self._port or self._grant is None:
                    raise RuntimeError("The Assistant connection changed")
            headers["Authorization"] = "Bearer " + self._grant
        envelope = {
            "version": 1,
            "instance": self._instance,
            "operation": operation,
            "payload": payload,
        }
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            connection.request("POST", _ROUTE, json.dumps(envelope).encode("utf-8"), headers)
            response = connection.getresponse()
            raw = response.read(_MAX_RESPONSE + 1)
            if response.status != 200:
                raise _DesktopRejected(response.status)
            if len(raw) > _MAX_RESPONSE:
                raise RuntimeError("Desktop Assistant response is too large")
            reply = json.loads(raw)
            if (
                not isinstance(reply, dict)
                or type(reply.get("version")) is not int
                or reply["version"] != 1
                or reply.get("ok") is not True
                or not isinstance(reply.get("data"), dict)
            ):
                raise RuntimeError("Desktop Assistant response is unavailable")
            return reply["data"]
        finally:
            connection.close()

    def _connect(self, *, force=False):
        now = monotonic()
        # Dedup is scoped to one broker generation: _refresh_endpoint clears the
        # flag and cooldown when the descriptor identity changes, so a new broker
        # can always bootstrap even after a failed prior request.
        if not force and now < self._next_connect:
            raise RuntimeError("Waiting to reconnect to Desktop")
        self._next_connect = now + 2
        if not force and self._requested:
            raise RuntimeError("Open the Assistant again to request a new grant")
        self._requested = True
        try:
            negotiated = self._post("bootstrap", {}, timeout=60)
            grant = negotiated.get("grant")
        except Exception:
            # Any failed request must leave the dedup state clear so the next
            # read (or a broker switch) can request a fresh grant.
            self._requested = False
            raise
        if not isinstance(grant, str) or not re.fullmatch(r"[a-f0-9]{64}", grant):
            self._requested = False
            raise RuntimeError("Desktop did not issue a valid Assistant grant")
        self._grant = grant
        feature = negotiated.get("handoffVersion")
        self._handoff_version = 1 if type(feature) is int and feature == 1 else None

    def _clear_authorization(self, *, notify=True):
        if self._session_id:
            self._reconnected = {"previousSessionId": self._session_id}
        try:
            if notify:
                self._cancel_dictation()
            else:
                self._dictation_recording = None
                self._dictation_session = None
        finally:
            self._grant = None
            self._session_id = None
            self._requested = False
            self._handoff_version = None
            self._options = None
            self._next_connect = 0.0
            self._workspace = None
            self._dictation = None
            self._dictation_session = None
            self._partial_replies = {}
            self._run_key = None
            self._run_attempt = None
            self._event_cursor = -1
            self._partial_reply = ""
            self._idle_cursors = {}
            self._active_run = None
            self._refresh_run = None
            self._cursor_trusted = False
            self._session_current = False
            self._reset_activity()

    def _refresh_endpoint(self, *, allow_reconnect):
        """Resolve the current broker generation without reusing stale grants."""
        try:
            endpoint = desktop_endpoint(with_identity=True)
        except (ValueError, OSError):
            self._clear_authorization(notify=False)
            self._endpoint_identity = None
            raise
        if isinstance(endpoint, tuple) and len(endpoint) == 2:
            port, identity = endpoint
        else:
            port, identity = endpoint, ("port", endpoint)
        if identity == self._endpoint_identity:
            return port, False
        # A new broker generation is a fresh bootstrap opportunity even if the
        # previous attempt never yielded a grant. Do not carry its cooldown or
        # outstanding-request flag onto the new endpoint.
        changed = self._endpoint_identity is not None
        if changed and not allow_reconnect:
            self._clear_authorization(notify=False)
            raise RuntimeError("The Assistant is disconnected")
        if changed:
            self._clear_authorization(notify=False)
        self._endpoint_identity = identity
        return port, changed

    def _reset_connection(self, port):
        self._port = port
        self._grant = None
        self._session_id = None
        self._requested = False
        self._handoff_version = None
        self._options = None
        self._next_connect = 0
        self._partial_replies = {}
        self._run_key = None
        self._run_attempt = None
        self._event_cursor = -1
        self._partial_reply = ""
        self._idle_cursors = {}
        self._active_run = None
        self._refresh_run = None
        self._cursor_trusted = False
        self._session_current = False
        self._reset_activity()
        self._workspace = None
        self._dictation = None
        self._dictation_recording = None
        self._dictation_session = None
        self._endpoint_identity = None
        self._reconnected = None

    def _remember_idle_cursor(self, snapshot):
        after = snapshot.get("after")
        if self._active_run is not None:
            return
        if not self._session_id or type(after) is not int or after < -1:
            return
        self._idle_cursors[self._session_id] = after
        self._cursor_trusted = True
        if len(self._idle_cursors) > 8:
            self._idle_cursors.pop(next(iter(self._idle_cursors)))

    def _begin_run(self, run_key, attempt=None):
        if run_key == self._run_key and attempt == self._run_attempt:
            return
        parked = self._partial_replies.pop(self._session_id, None)
        self._run_key = run_key
        self._run_attempt = attempt
        self._reset_activity()
        if parked and parked["runKey"] == run_key and parked["attempt"] == attempt:
            parked_cursor = parked.get("eventCursor")
            self._event_cursor = (
                parked_cursor if type(parked_cursor) is int and parked_cursor >= -1 else -1
            )
            self._cursor_trusted = False
            calls = parked.get("activityCalls")
            if isinstance(calls, dict):
                self._activity_calls = {
                    key: value.copy()
                    for key, value in calls.items()
                    if isinstance(key, tuple) and len(key) == 2 and isinstance(value, dict)
                }
            approvals = parked.get("activityApprovals")
            if isinstance(approvals, (set, tuple, list)):
                self._activity_approvals = {value for value in approvals if isinstance(value, str)}
            self._activity_stopped = parked.get("activityStopped") is True
            self._partial_reply = parked["text"]
            # The parked text came from events before the cursor we restore; do
            # not trust incremental deltas from older positions twice.
        else:
            self._event_cursor = self._idle_cursors.get(self._session_id, -1)
            self._cursor_trusted = self._session_id in self._idle_cursors
            self._partial_reply = ""

    def _reset_activity(self):
        self._activity_calls = {}
        self._activity_approvals = set()
        self._activity_stopped = False
        self._activity_revision = getattr(self, "_activity_revision", 0) + 1

    def _stop_activity(self):
        self._activity_calls.clear()
        self._activity_approvals.clear()
        self._activity_stopped = True
        self._activity_revision = getattr(self, "_activity_revision", 0) + 1

    def _activity_token(self, run_key, attempt, field, value):
        if not isinstance(value, str) or not value.strip() or len(value) > _ACTIVITY_ID_LIMIT:
            return None
        try:
            material = "\x00".join(
                (
                    self._activity_namespace,
                    run_key,
                    "" if attempt is None else str(attempt),
                    field,
                    value,
                )
            ).encode("utf-8")
        except UnicodeEncodeError:
            return None
        return hashlib.sha256(material).hexdigest()

    @staticmethod
    def _activity_kind(data):
        transport = data.get("toolTransport")
        kind = data.get("kind")
        if transport == "mcp" and kind in ("mcp", "cua"):
            return kind
        if transport == "native" and kind == "webSearch":
            return "searching"
        if transport == "native" and kind in ("fileChange", "commandExecution"):
            return "executing"
        return "executing"

    def _consume_activity_tool(self, event, data):
        identifier = data.get("toolId")
        if (
            not isinstance(identifier, str)
            or not identifier.strip()
            or len(identifier) > _ACTIVITY_ID_LIMIT
        ):
            self._stop_activity()
            return
        key = ("prompt", identifier)
        if event not in ("prompt.tool.started", "prompt.tool.updated"):
            self._activity_calls.pop(key, None)
            return
        status = data.get("status")
        if (
            status != "running"
            or data.get("endedAt") is not None
            or data.get("ended_at") is not None
        ):
            self._activity_calls.pop(key, None)
            return
        if self._activity_approvals or self._activity_stopped:
            return
        current = self._activity_calls.get(key)
        if event == "prompt.tool.updated":
            if current is None or (data.get("toolTransport") is None and data.get("kind") is None):
                return
            kind = self._activity_kind(data)
            if data.get("toolTransport") is None and data.get("kind") is None:
                kind = current["kind"]
        else:
            kind = self._activity_kind(data)
        if current is None and len(self._activity_calls) >= _ACTIVITY_LIMIT:
            self._stop_activity()
            return
        token = (
            current["token"]
            if current is not None
            else self._activity_token(self._run_key, self._run_attempt, "toolId", identifier)
        )
        if token is None:
            self._stop_activity()
            return
        self._activity_calls[key] = {"kind": kind, "status": "running", "token": token}

    def _consume_activity_approval(self, event, data):
        if self._activity_stopped:
            return
        identifier = data.get("approvalId")
        if event == "prompt.approval.requested":
            self._activity_calls.clear()
            if (
                not isinstance(identifier, str)
                or not identifier.strip()
                or len(identifier) > _ACTIVITY_ID_LIMIT
                or (
                    identifier not in self._activity_approvals
                    and len(self._activity_approvals) >= _ACTIVITY_LIMIT
                )
            ):
                self._stop_activity()
                return
            self._activity_approvals.add(identifier)
            return
        if isinstance(identifier, str) and identifier.strip():
            self._activity_approvals.discard(identifier)

    def _consume_activity_dcc_tool(self, data, seq):
        if self._activity_stopped or self._activity_approvals:
            return
        identifier = None
        field = None
        for candidate, candidate_field in (
            (data.get("responseRequestIdSha256"), "responseRequestIdSha256"),
            (data.get("requestId"), "requestId"),
            (data.get("request_id"), "request_id"),
            (data.get("tool"), "tool"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                identifier, field = candidate, candidate_field
                break
        if identifier is None and type(seq) is int:
            identifier, field = str(seq), "seq"
        token = self._activity_token(self._run_key, self._run_attempt, field, identifier)
        if token is None:
            return
        if (
            token not in {call["token"] for call in self._activity_calls.values()}
            and len(self._activity_calls) >= _ACTIVITY_LIMIT
        ):
            self._stop_activity()
            return
        success = data.get("success")
        status = data.get("status")
        if type(success) is bool:
            status = "completed" if success else "failed"
        elif status not in ("running", "completed", "failed", "cancelled"):
            return
        key = ("dcc", token)
        self._activity_calls[key] = {
            "kind": "mcp",
            "status": status,
            "token": token,
        }

    def _activity_view(self):
        if self._activity_stopped or self._activity_approvals:
            if self._activity_approvals:
                return {"phase": "waiting"}
            return {}
        if not self._activity_calls:
            return {}
        kinds = [call["kind"] for call in self._activity_calls.values()]
        view = {"phase": "searching" if "searching" in kinds else "executing"}
        view["publicDetails"] = [
            {
                "kind": "tool",
                "status": call["status"],
                "name": call["kind"].upper(),
                "protocol": call["kind"],
                "callId": call["token"],
                **({"attempt": self._run_attempt} if self._run_attempt is not None else {}),
            }
            for call in self._activity_calls.values()
            if call["kind"] in ("mcp", "cua")
        ]
        return view

    def _consume_events(self, run_key, session_id, *, incremental=False):
        cursor = self._event_cursor
        page = self._post("events", {"sessionId": session_id, "after": cursor})
        after = page.get("after")
        events = page.get("events")
        if (
            type(after) is not int
            or after < -1
            or after < cursor
            or not isinstance(events, list)
            or page.get("sessionId") != session_id
        ):
            return False, True
        sequences = [event.get("seq") for event in events if isinstance(event, dict)]
        if any(type(seq) is int for seq in sequences):
            if any(type(seq) is not int for seq in sequences):
                return False, True
            previous = -1
            for seq in sequences:
                if seq <= previous or seq > after:
                    return False, True
                previous = seq
        accepted = []
        refresh = False
        trusted_page = False
        for event in events:
            if not isinstance(event, dict):
                refresh = True
                continue
            seq = event.get("seq")
            kind = event.get("type")
            data = event.get("data")
            if not isinstance(data, dict):
                refresh = True
                continue
            owner = data.get("runKey")
            if type(seq) is int and seq <= cursor:
                continue
            if owner != run_key:
                if incremental and kind == "prompt.delta" and type(seq) is int:
                    # Catch up under an authoritative snapshot before changing turns.
                    return False, True
                continue
            generation = data.get("attempt")
            if self._run_attempt is not None:
                if type(generation) is not int or generation < self._run_attempt:
                    continue
                if generation > self._run_attempt:
                    return False, True
            if not isinstance(kind, str):
                continue
            if kind == "prompt.delta":
                delta = data.get("delta")
                if not isinstance(delta, str):
                    refresh = True
                    continue
                if type(seq) is int:
                    trusted_page = True
                elif not self._cursor_trusted:
                    continue
                accepted.append(delta)
            elif kind == "prompt.cancel_requested" and self._active_run:
                if self._active_run["status"] != "cancel_requested":
                    refresh = True
                self._stop_activity()
            elif kind in _TERMINAL_EVENTS:
                self._stop_activity()
                refresh = True
            elif kind in _ACTIVITY_TOOL_EVENTS:
                self._activity_revision += 1
                self._consume_activity_tool(kind, data)
            elif kind in _ACTIVITY_APPROVAL_EVENTS:
                self._activity_revision += 1
                self._consume_activity_approval(kind, data)
            elif kind == "dcc.mcp.tool":
                self._activity_revision += 1
                self._consume_activity_dcc_tool(data, seq)
        if refresh:
            return False, True
        for delta in accepted:
            self._partial_reply = (self._partial_reply + delta)[-_MAX_REPLY:]
        if trusted_page:
            self._cursor_trusted = True
        self._event_cursor = after
        return bool(accepted), False

    def _snapshot(self, reconnected=False):
        selection = {"sessionId": self._session_id}
        if self._handoff_version == 1:
            selection["handoffVersion"] = 1
        snapshot = self._post("getSnapshot", selection)
        if (
            not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("agent"), dict)
            or not _nonblank(snapshot["agent"].get("id"))
        ):
            self._clear_authorization()
            self._next_connect = monotonic() + _RECONNECT_INTERVAL
            raise RuntimeError("Desktop did not identify the Assistant agent")
        runs = snapshot["runs"]
        latest = runs[-1] if runs else None
        status = latest["status"] if latest else None
        active = status in _ACTIVE_STATUSES
        view = {key: snapshot[key] for key in ("agent", "sessions", "sessionId", "messages")}
        agent = view["agent"]["id"]
        sessions = {
            row["id"]
            for row in view["sessions"]
            if row.get("agent_id") == agent and _nonblank(row.get("id"))
        }
        selected = self._session_id
        current = selected == view["sessionId"] and selected in sessions
        self._session_current = current
        notice = self._reconnected
        if notice is not None and notice.get("previousSessionId") == selected:
            notice = None
        self._reconnected = None
        self._workspace = _workspace(snapshot.get("workspace"))
        if self._workspace is not None:
            view["workspace"] = self._workspace
        preferences = _display_preferences(snapshot.get("preferences"))
        if preferences is not None:
            view["preferences"] = preferences
        self._dictation = _dictation_capability(snapshot.get("dictation"))
        if self._dictation is not None:
            view["dictation"] = self._dictation
        view.update(
            connected=True,
            instanceId=self._instance["instanceId"],
            canCreate=True,
            canSend=current and not active,
            canCancel=active and status != "cancel_requested",
        )
        if notice is not None:
            view["reconnected"] = True
            view["previousSessionId"] = notice["previousSessionId"]
        if isinstance(snapshot.get("composer"), dict):
            model = _model_selection(snapshot.get("modelSelection")) if current else None
            if model:
                view["modelSelection"] = model
            view["composer"] = _composer(
                snapshot["composer"],
                self._instance,
                selected if current else None,
                self._handoff_version,
            )
            if view["canSend"]:
                self._options = _TurnOptions(
                    view["composer"], sessions - {selected}, self._workspace
                )
                if model:
                    self._options.model_selection = (model["current"], tuple(model["models"]))
        if active and current:
            run_key = latest["runKey"]
            self._active_run = {
                "sessionId": selected,
                "runKey": run_key,
                "status": status,
                "attempt": latest.get("attempt"),
            }
            attempt = latest.get("attempt")
            if attempt is not None and (type(attempt) is not int or not 0 <= attempt < 2**53):
                raise RuntimeError("Invalid run attempt")
            self._begin_run(run_key, attempt)
            view["pending"] = self._pending_turn(run_key, view["messages"])
            if attempt is not None:
                view["pending"]["attempt"] = attempt
            if (
                self._active_run is not None
                and latest.get("canSubmitInput") is True
                and not snapshot.get("notice")
                and not snapshot.get("outcome")
                and latest.get("sessionId") == selected
                and status != "cancel_requested"
                and run_input.valid_scope(selected, run_key, attempt)
            ):
                self._active_run["canSubmitInput"] = True
                view["canSubmitInput"] = True
        else:
            previous = self._active_run
            if status == "failed":
                view["notice"] = {
                    "kind": "error",
                    "text": "本轮执行失败，请检查 Desktop 的模型运行环境。",
                }
            if previous and previous.get("sessionId") == selected:
                self._refresh_run = previous
            self._active_run = None
            self._run_key = None
            self._run_attempt = None
            self._event_cursor = -1
            self._partial_reply = ""
        if self._dictation_recording is not None and not view["canSend"]:
            self._cancel_dictation()
        if current:
            self._remember_idle_cursor(snapshot)
        return view

    def _pending_turn(self, run_key, messages):
        self._cursor_trusted = True
        changed, refresh = self._consume_events(run_key, self._session_id)
        if refresh:
            self._stop_activity()
            self._active_run = None
            self._refresh_run = {
                "sessionId": self._session_id,
                "runKey": run_key,
                "status": "running",
                **({"attempt": self._run_attempt} if self._run_attempt is not None else {}),
            }
        user = next((message for message in reversed(messages) if message["role"] == "user"), {})
        pending = {
            "key": run_key,
            "text": self._partial_reply,
            "input": user.get("content", ""),
            "userMessageId": user.get("id"),
        }
        pending.update(self._activity_view())
        return pending

    def _progress(self, intent):
        if set(intent) not in (
            {"type", "sessionId", "runKey"},
            {"type", "sessionId", "runKey", "attempt"},
        ):
            return None
        session_id, run_key = intent["sessionId"], intent["runKey"]
        attempt = intent.get("attempt")
        if (
            not _nonblank(session_id)
            or not _nonblank(run_key)
            or len(session_id) > _MAX_FIELD
            or len(run_key) > _MAX_FIELD
            or (attempt is not None and (type(attempt) is not int or attempt < 0))
            or session_id != self._session_id
            or not self._session_current
            or self._port is None
            or self._grant is None
        ):
            return None
        try:
            port, _ = self._refresh_endpoint(allow_reconnect=False)
        except (OSError, RuntimeError, ValueError):
            self._clear_authorization(notify=False)
            return None
        if port != self._port:
            self._reset_connection(port)
            return None
        refresh_run = self._refresh_run
        if (
            refresh_run
            and refresh_run.get("sessionId") == session_id
            and refresh_run.get("runKey") == run_key
            and refresh_run.get("attempt") == attempt
        ):
            self._refresh_run = None
            return {
                "instanceId": self._instance["instanceId"],
                "sessionId": session_id,
                "runKey": run_key,
                **({"attempt": attempt} if attempt is not None else {}),
                "refresh": True,
            }
        active = self._active_run
        if (
            not active
            or active.get("sessionId") != session_id
            or active.get("runKey") != run_key
            or active.get("attempt") != attempt
            or active.get("status") not in _ACTIVE_STATUSES
        ):
            return None
        activity_revision = self._activity_revision
        changed, refresh = self._consume_events(run_key, session_id, incremental=True)
        if refresh:
            self._active_run = None
            self._refresh_run = None
            return {
                "instanceId": self._instance["instanceId"],
                "sessionId": session_id,
                "runKey": run_key,
                **({"attempt": attempt} if attempt is not None else {}),
                "refresh": True,
            }
        result = {
            "instanceId": self._instance["instanceId"],
            "sessionId": session_id,
            "runKey": run_key,
        }
        if changed:
            result["text"] = self._partial_reply
        if attempt is not None:
            result["attempt"] = attempt
        if activity_revision != self._activity_revision:
            activity = self._activity_view()
            result["activityChanged"] = True
            result["publicDetails"] = activity.get("publicDetails", [])
            result["phase"] = activity.get("phase")
        return result

    def _workspace_operation(self, intent, action):
        expected = {"type", "sessionId"}
        if action == "clearWorkspace":
            expected.add("workspaceId")
        if set(intent) != expected:
            raise ValueError("Invalid workspace operation fields")
        session_id = intent["sessionId"]
        if (
            not _nonblank(session_id)
            or len(session_id) > _MAX_FIELD
            or session_id != self._session_id
            or not self._session_current
            or self._port is None
            or self._grant is None
            or self._workspace is None
            or self._workspace.get("supported") is not True
        ):
            raise RuntimeError("This Assistant does not support workspace selection")
        selected = self._workspace.get("selected")
        payload = {"sessionId": session_id}
        if action == "clearWorkspace":
            workspace_id = intent["workspaceId"]
            if (
                not _nonblank(workspace_id)
                or len(workspace_id) > _MAX_FIELD
                or selected is None
                or canonical_id(workspace_id) != selected["id"]
            ):
                raise RuntimeError("The selected workspace changed")
            payload["workspaceId"] = selected["id"]
        try:
            port, _ = self._refresh_endpoint(allow_reconnect=False)
        except (OSError, RuntimeError, ValueError):
            self._clear_authorization(notify=False)
            raise
        if port != self._port:
            self._reset_connection(port)
            raise RuntimeError("The Assistant connection changed")
        self._post(_WORKSPACE_OPERATIONS[action], payload, timeout=_WRITE_TIMEOUT)
        self._options = None
        return self._snapshot()

    def _cancel_dictation(self):
        """Cancel an active recording against the session that started it."""
        recording = self._dictation_recording
        if recording is None or self._grant is None or self._port is None:
            self._dictation_recording = None
            self._dictation_session = None
            return
        session_id = self._dictation_session or self._session_id
        payload = {"sessionId": session_id, "recordingId": recording, "action": "cancel"}
        try:
            self._post("dictation", payload, timeout=_WRITE_TIMEOUT)
        except (OSError, RuntimeError, ValueError, http.client.HTTPException):
            pass
        finally:
            self._dictation_recording = None
            self._dictation_session = None

    def _dictation_operation(self, intent):
        action = intent.get("action")
        session_id = intent.get("sessionId")
        recording = intent.get("recordingId")
        if action not in _DICTATION_ACTIONS:
            raise ValueError("Unsupported dictation action")
        if canonical_id(recording) != recording:
            raise ValueError("Invalid dictation recording ID")
        try:
            uuid_value = UUID(recording)
        except (AttributeError, TypeError, ValueError):
            raise ValueError("Invalid dictation recording ID")
        if uuid_value.version != 4:
            raise ValueError("Dictation recording ID must be version 4")
        expected = {"type", "action", "sessionId", "recordingId"}
        if action == "start":
            expected.add("language")
            if intent.get("language") not in _DICTATION_LANGUAGES:
                raise ValueError("Unsupported dictation language")
        if set(intent) != expected or session_id != self._session_id:
            raise ValueError("Invalid dictation intent")
        if (
            not self._session_current
            or self._grant is None
            or self._port is None
            or self._active_run is not None
        ):
            raise RuntimeError("Dictation is unavailable for this conversation")
        if not self._dictation:
            raise RuntimeError("Dictation is unavailable for this conversation")
        if action == "start" and (
            self._dictation_recording is not None
            or intent["language"] not in self._dictation["languages"]
        ):
            raise RuntimeError("The requested dictation session is unavailable")
        if action != "start" and recording != self._dictation_recording:
            raise RuntimeError("The dictation recording changed")
        payload = {key: intent[key] for key in expected if key != "type"}
        try:
            port, _ = self._refresh_endpoint(allow_reconnect=False)
        except (OSError, RuntimeError, ValueError):
            self._clear_authorization(notify=False)
            raise
        if port != self._port:
            self._reset_connection(port)
            raise RuntimeError("The Assistant connection changed")
        if action == "start":
            self._dictation_recording = recording
            self._dictation_session = session_id
        try:
            response = self._post("dictation", payload, timeout=_WRITE_TIMEOUT)
        except _DesktopRejected:
            if action == "start":
                self._dictation_recording = None
                self._dictation_session = None
            raise
        except (OSError, RuntimeError, ValueError, http.client.HTTPException):
            if action == "start":
                self._cancel_dictation()
            raise
        projected = _dictation(response, (self._instance["instanceId"], session_id), recording)
        if projected is None:
            # The broker may still have a live recording. Keep the binding so a
            # later cancel (or close) can release it against the original session.
            raise RuntimeError("Unexpected dictation response")
        if action == "start":
            self._dictation_recording = recording
            self._dictation_session = session_id
        if projected["state"] in ("ended", "cancelled", "error"):
            self._dictation_recording = None
            self._dictation_session = None
        return projected

    def _post_run_input(self, intent):
        if intent.keys() != {"type", "request"}:
            raise ValueError("Unexpected run input fields")
        payload = run_input.checked_payload(intent["request"])
        active = self._active_run
        if (
            not self._session_current
            or self._session_id != payload["sessionId"]
            or self._dictation_recording is not None
            or not active
            or active.get("canSubmitInput") is not True
            or any(active.get(k) != payload[k] for k in ("sessionId", "runKey", "attempt"))
        ):
            raise RuntimeError("Run input unavailable for this attempt")
        try:
            reply = self._post("postRunInput", payload, timeout=_WRITE_TIMEOUT)
        except _DesktopRejected as error:
            if error.status in (404, 405, 409, 501):
                raise run_input.Rejected(error.status) from None
            raise
        return run_input.receipt(reply, payload["runKey"])

    def _select_model(self, intent):
        if set(intent) != {"type", "sessionId", "modelId", "expectedModelId"}:
            raise ValueError("Unexpected model selection fields")
        if not self._session_id or intent["sessionId"] != self._session_id:
            raise RuntimeError("The selected Assistant conversation changed")
        menu = self._options.model_selection if self._options is not None else None
        if not menu or self._active_run or self._dictation_recording is not None:
            raise RuntimeError("Model selection is unavailable")
        current, models = menu
        model = intent["modelId"]
        if current != intent["expectedModelId"] or (model != "@default" and model not in models):
            raise ValueError("The selected model is no longer available")
        # A lost reply requires a new snapshot, never an automatic repeat.
        self._options = None
        self._post(
            "selectModel",
            {"sessionId": self._session_id, "modelId": model, "expectedModelId": current},
        )

    def _send(self, intent):
        text = intent.get("text")
        if not _nonblank(text):
            raise ValueError("Expected nonempty turn text")
        if "\0" in text:
            raise ValueError("Invalid turn text")
        # Forward the prompt verbatim. Trimming would drop leading Markdown
        # indentation, and the ordinary-send path has no 16 KiB text limit of
        # its own: the broker advertises and enforces that bound. Only the
        # outgoing cross-instance note keeps its own smaller cap.
        payload = {"sessionId": self._session_id, "text": text, "requestId": str(uuid4())}
        outgoing = False
        workspace_id = None
        if "context" in intent:
            context = intent["context"]
            if not isinstance(context, dict):
                raise ValueError("Invalid turn context")
            if _DIRECTIONS.keys() & context.keys() and self._handoff_version != 1:
                raise RuntimeError("This connection does not support cross-instance references")
            if self._options is None:
                raise RuntimeError("No current composer selections are available")
            workspace_id = context.get("workspaceId")
            if workspace_id is not None:
                if intent.get("mode") != "coding" or not _nonblank(workspace_id):
                    raise ValueError("Workspace selection requires coding mode")
                selected = (self._workspace or {}).get("selected")
                if (
                    selected is None
                    or workspace_id != selected["id"]
                    or self._session_id is None
                    or not self._session_current
                ):
                    raise RuntimeError("The selected workspace or conversation changed")
            inspection = context.get("inspection")
            if inspection is not None:
                skill_ids = context.get("skillIds")
                if (
                    not isinstance(skill_ids, list)
                    or len(skill_ids) != 1
                    or self._options.inspections.get(skill_ids[0]) is None
                    or self._session_id is None
                    or not self._session_current
                ):
                    raise RuntimeError("The selected inspection skill changed")
                image_files = [
                    item
                    for item in context.get("attachments", [])
                    if isinstance(item, dict) and item.get("encoding") == "base64"
                ]
                if image_files and self._options.inspections[skill_ids[0]] == "modelViews":
                    raise ValueError("Model views cannot be combined with an image attachment")
            skill_id = context["skillIds"][0] if len(context.get("skillIds", [])) == 1 else None
            payload["context"] = self._options.select(
                context, workspace_id=workspace_id, skill_id=skill_id
            )
            outgoing = "handoffTargetId" in context
        if outgoing and not _fits(text, _MAX_NOTE):
            raise ValueError("Invalid turn text or UTF-8 size")
        response = self._post("send", payload)
        if outgoing:
            _confirm_delivery(response)

    def call(self, intent):
        try:
            return self._dispatch(intent)
        except _DesktopRejected as error:
            if error.status in (401, 403):
                self._clear_authorization(notify=False)
                self._next_connect = monotonic() + _RECONNECT_INTERVAL
            raise

    def _dispatch(self, intent):
        action = intent["type"]
        if action == "progress":
            return self._progress(intent)
        if action == "dictation":
            return self._dictation_operation(intent)
        if action in _WORKSPACE_OPERATIONS:
            return self._workspace_operation(intent, action)
        if action == "read":
            if self._active_run:
                self._active_run.pop("canSubmitInput", None)
            self._options = None
            try:
                port, generation_changed = self._refresh_endpoint(allow_reconnect=True)
                if port != self._port:
                    self._port = port
                if generation_changed or self._grant is None:
                    if generation_changed:
                        self._connect(force=True)
                    else:
                        self._connect()
                return self._snapshot(generation_changed)
            except ConnectionRefusedError:
                self._clear_authorization(notify=False)
                _start_packaged_service()
                raise
            except (OSError, http.client.HTTPException):
                _start_packaged_service()
                raise
            except ValueError:
                self._clear_authorization(notify=False)
                _start_packaged_service()
                raise
        if self._grant is not None:
            try:
                port, _ = self._refresh_endpoint(allow_reconnect=False)
            except FileNotFoundError:
                self._clear_authorization(notify=False)
                raise
            except _DesktopRejected:
                self._clear_authorization(notify=False)
                raise
            if port != self._port:
                self._clear_authorization(notify=False)
                raise RuntimeError("The Assistant is disconnected")
        if self._grant is None:
            raise RuntimeError("The Assistant is disconnected")
        if action == "postRunInput":
            return self._post_run_input(intent)
        if action == "selectModel":
            return self._select_model(intent)
        if action in ("send", "cancel", "chooseWorkspace", "clearWorkspace") and (
            not self._session_id or intent.get("sessionId") != self._session_id
        ):
            raise RuntimeError("The selected Assistant conversation changed")
        if action == "send":
            result = self._send(intent)
            if self._options is not None:
                self._options.model_selection = None
            self._active_run = None
            self._refresh_run = None
            return result
        payload = {key: value for key, value in intent.items() if key != "type"}
        response = self._post(_ACTIONS[action], payload)
        self._options = None
        if action == "cancel":
            self._active_run = None
            self._refresh_run = None
        if action in ("createSession", "openSession"):
            # Release any recording against its original session before switching,
            # otherwise the old recording stays live and cannot be cancelled.
            self._cancel_dictation()
            # Park streamed text and public activity so reopening an active
            # session does not lose its visible progress or approval state.
            if self._session_id and self._run_key:
                self._partial_replies[self._session_id] = {
                    "runKey": self._run_key,
                    "attempt": self._run_attempt,
                    "text": self._partial_reply,
                    "eventCursor": self._event_cursor,
                    "activityCalls": {
                        key: value.copy() for key, value in self._activity_calls.items()
                    },
                    "activityApprovals": tuple(self._activity_approvals),
                    "activityStopped": self._activity_stopped,
                }
                if len(self._partial_replies) > 8:
                    self._partial_replies.pop(next(iter(self._partial_replies)))
        if action == "createSession":
            self._session_id = response["sessionId"]
            self._session_current = False
        elif action == "openSession":
            self._session_id = payload["sessionId"]
            self._session_current = False
        if action in ("createSession", "openSession"):
            self._active_run = None
            self._refresh_run = None
            self._run_key = None
            self._run_attempt = None
            self._event_cursor = -1
            self._partial_reply = ""

    def close(self):
        if self._grant is None:
            self._dictation_recording = None
            self._dictation_session = None
            return
        try:
            self._cancel_dictation()
        except (OSError, RuntimeError, ValueError, http.client.HTTPException):
            pass
        try:
            self._post("revoke", {}, timeout=2)
        except (OSError, RuntimeError, ValueError, http.client.HTTPException):
            pass
        finally:
            self._grant = None
            self._handoff_version = None
            self._options = None
            self._session_id = None
            self._dictation_recording = None
            self._dictation_session = None
            self._active_run = None
            self._refresh_run = None
            self._session_current = False
            self._reconnected = None
