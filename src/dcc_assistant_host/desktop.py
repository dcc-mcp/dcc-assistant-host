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
from uuid import uuid4

from .context import SUPPORTED_HOSTS, UnconfirmedHandoff, canonical_id

_ROUTE = "/assistant/v1"
_MAX_RESPONSE = 4 * 1024 * 1024
_MAX_NOTE = 2048
_MAX_TEXT = 4096
_MAX_IMAGE = 1024 * 1024
_MAX_REPLY = 32768
_MAX_FIELD = 256
_TURN_FIELDS = {"referenceSessionIds", "skillIds", "attachments"}
_DIRECTIONS = {"handoffTargetId": "targets", "handoffId": "handoffs"}
_ACTIONS = {"openSession": "open", "createSession": "create", "send": "send", "cancel": "cancel"}
_ACTIVE_STATUSES = frozenset({"queued", "running", "retry_wait", "cancel_requested"})
_TERMINAL_EVENTS = frozenset({"prompt.completed", "prompt.failed", "prompt.cancelled"})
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
            if isinstance(skill.get("detail"), str):
                item["detail"] = skill["detail"]
            skills.setdefault(key, item)
    result = {
        "attachmentBytes": limit("attachmentBytes", _MAX_TEXT),
        "imageBytes": limit("imageBytes", _MAX_IMAGE),
        "skills": list(skills.values()),
    }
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


class _TurnOptions:
    """Keep IDs and byte limits from one idle snapshot, independent of the mutable view."""

    def __init__(self, composer, references):
        self.references = references
        self.skills = {item["id"] for item in composer["skills"]}
        self.text_limit = composer["attachmentBytes"]
        self.image_limit = composer["imageBytes"]
        self.choices = {
            key: {item["id"] for item in composer.get(field, [])}
            for key, field in _DIRECTIONS.items()
        }

    def select(self, context):
        fields = context.keys() - _TURN_FIELDS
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
        files = context["attachments"]
        if not isinstance(files, list) or len(files) > (0 if outgoing else 8):
            raise ValueError("Invalid attachments for this turn")
        image_limit = 0 if fields else self.image_limit
        result["attachments"] = []
        for file in files:
            item = _attachment(file, self.text_limit, image_limit)
            if item["encoding"] == "base64":
                image_limit = 0
            result["attachments"].append(item)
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


def desktop_endpoint():
    home = os.environ.get("CUEMESH_HOME")
    if not home:
        user = os.environ.get("USERPROFILE") or os.environ.get("HOME") or tempfile.gettempdir()
        home = Path(user) / ".dcc-buddy" / "cuemesh"
    descriptor = Path(home) / "run" / "assistant-v1.json"
    with descriptor.open("rb") as source:
        raw = source.read(4097)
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
        self._reset_connection(None)

    def _post(self, operation, payload, timeout=10):
        if self._instance["pid"] != os.getpid():
            raise RuntimeError("The originating host process changed")
        headers = {"Content-Type": "application/json"}
        if self._grant is not None:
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

    def _connect(self):
        now = monotonic()
        if now < self._next_connect:
            raise RuntimeError("Waiting to reconnect to Desktop")
        self._next_connect = now + 2
        if self._requested:
            raise RuntimeError("Open the Assistant again to request a new grant")
        self._requested = True
        try:
            negotiated = self._post("bootstrap", {}, timeout=60)
            grant = negotiated.get("grant")
        except (_DesktopRejected, OSError, http.client.HTTPException):
            self._requested = False
            raise
        if not isinstance(grant, str) or not re.fullmatch(r"[a-f0-9]{64}", grant):
            raise RuntimeError("Desktop did not issue a valid Assistant grant")
        self._grant = grant
        feature = negotiated.get("handoffVersion")
        self._handoff_version = 1 if type(feature) is int and feature == 1 else None

    def _reset_connection(self, port):
        self._port = port
        self._grant = None
        self._session_id = None
        self._requested = False
        self._handoff_version = None
        self._options = None
        self._next_connect = 0
        self._run_key = None
        self._event_cursor = -1
        self._partial_reply = ""
        self._idle_cursors = {}
        self._active_run = None
        self._refresh_run = None
        self._cursor_trusted = False
        self._session_current = False

    def _remember_idle_cursor(self, snapshot):
        after = snapshot.get("after")
        if not self._session_id or type(after) is not int or after < -1:
            return
        self._idle_cursors[self._session_id] = after
        self._cursor_trusted = True
        if len(self._idle_cursors) > 8:
            self._idle_cursors.pop(next(iter(self._idle_cursors)))

    def _begin_run(self, run_key):
        if run_key == self._run_key:
            return
        self._run_key = run_key
        self._event_cursor = self._idle_cursors.get(self._session_id, -1)
        self._cursor_trusted = self._session_id in self._idle_cursors
        self._partial_reply = ""

    def _consume_events(self, run_key, session_id):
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
            if kind == "prompt.delta":
                if type(seq) is int and seq <= cursor:
                    continue
                if owner != run_key:
                    if type(seq) is int:
                        refresh = True
                    continue
                delta = data.get("delta")
                if not isinstance(delta, str):
                    refresh = True
                    continue
                if type(seq) is int:
                    trusted_page = True
                elif not self._cursor_trusted:
                    continue
                accepted.append(delta)
            elif kind in _TERMINAL_EVENTS:
                refresh = True
        if refresh:
            return False, True
        for delta in accepted:
            self._partial_reply = (self._partial_reply + delta)[-_MAX_REPLY:]
        if trusted_page:
            self._cursor_trusted = True
        self._event_cursor = after
        return bool(accepted), False

    def _snapshot(self):
        selection = {"sessionId": self._session_id}
        if self._handoff_version == 1:
            selection["handoffVersion"] = 1
        snapshot = self._post("getSnapshot", selection)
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
        view.update(
            connected=True,
            instanceId=self._instance["instanceId"],
            canCreate=True,
            canSend=current and not active,
            canCancel=active and status != "cancel_requested",
        )
        if isinstance(snapshot.get("composer"), dict):
            view["composer"] = _composer(
                snapshot["composer"],
                self._instance,
                selected if current else None,
                self._handoff_version,
            )
            if view["canSend"]:
                self._options = _TurnOptions(view["composer"], sessions - {selected})
        if active and current:
            run_key = latest["runKey"]
            self._active_run = {
                "sessionId": selected,
                "runKey": run_key,
                "status": status,
            }
            self._begin_run(run_key)
            view["pending"] = self._pending_turn(latest["runKey"], view["messages"])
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
            self._event_cursor = -1
            self._partial_reply = ""
            if current:
                self._remember_idle_cursor(snapshot)
        return view

    def _pending_turn(self, run_key, messages):
        self._cursor_trusted = True
        changed, refresh = self._consume_events(run_key, self._session_id)
        if refresh:
            self._active_run = None
            self._refresh_run = {
                "sessionId": self._session_id,
                "runKey": run_key,
                "status": "running",
            }
        user = next((message for message in reversed(messages) if message["role"] == "user"), {})
        return {
            "key": run_key,
            "text": self._partial_reply,
            "input": user.get("content", ""),
            "userMessageId": user.get("id"),
        }

    def _progress(self, intent):
        if set(intent) != {"type", "sessionId", "runKey"}:
            return None
        session_id, run_key = intent["sessionId"], intent["runKey"]
        if (
            not _nonblank(session_id)
            or not _nonblank(run_key)
            or len(session_id) > _MAX_FIELD
            or len(run_key) > _MAX_FIELD
            or session_id != self._session_id
            or not self._session_current
            or self._port is None
            or self._grant is None
        ):
            return None
        try:
            port = desktop_endpoint()
        except (FileNotFoundError, ValueError):
            self._reset_connection(None)
            return None
        if port != self._port:
            self._reset_connection(port)
            return None
        refresh_run = self._refresh_run
        if (
            refresh_run
            and refresh_run.get("sessionId") == session_id
            and refresh_run.get("runKey") == run_key
        ):
            self._refresh_run = None
            return {
                "instanceId": self._instance["instanceId"],
                "sessionId": session_id,
                "runKey": run_key,
                "refresh": True,
            }
        active = self._active_run
        if (
            not active
            or active.get("sessionId") != session_id
            or active.get("runKey") != run_key
            or active.get("status") not in _ACTIVE_STATUSES
        ):
            return None
        changed, refresh = self._consume_events(run_key, session_id)
        if refresh:
            self._active_run = None
            self._refresh_run = None
            return {
                "instanceId": self._instance["instanceId"],
                "sessionId": session_id,
                "runKey": run_key,
                "refresh": True,
            }
        result = {
            "instanceId": self._instance["instanceId"],
            "sessionId": session_id,
            "runKey": run_key,
        }
        if changed:
            result["text"] = self._partial_reply
        return result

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
        if "context" in intent:
            context = intent["context"]
            if not isinstance(context, dict):
                raise ValueError("Invalid turn context")
            if _DIRECTIONS.keys() & context.keys() and self._handoff_version != 1:
                raise RuntimeError("This connection does not support cross-instance references")
            if self._options is None:
                raise RuntimeError("No current composer selections are available")
            payload["context"] = self._options.select(context)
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
            if error.status == 401:
                self._reset_connection(self._port)
            raise

    def _dispatch(self, intent):
        action = intent["type"]
        if action == "progress":
            return self._progress(intent)
        if action == "read":
            self._options = None
        if action == "read" or self._grant is not None:
            try:
                port = desktop_endpoint()
            except FileNotFoundError:
                self._reset_connection(None)
                if action == "read":
                    _start_packaged_service()
                raise
            if port != self._port:
                self._reset_connection(port)
        if action == "read":
            try:
                if self._grant is None:
                    self._connect()
                return self._snapshot()
            except ConnectionRefusedError:
                _start_packaged_service()
                raise
        if self._grant is None:
            raise RuntimeError("The Assistant is disconnected")
        if action in ("send", "cancel") and (
            not self._session_id or intent.get("sessionId") != self._session_id
        ):
            raise RuntimeError("The selected Assistant conversation changed")
        if action == "send":
            result = self._send(intent)
            self._active_run = None
            self._refresh_run = None
            return result
        payload = {key: value for key, value in intent.items() if key != "type"}
        response = self._post(_ACTIONS[action], payload)
        self._options = None
        if action == "cancel":
            self._active_run = None
            self._refresh_run = None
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
            self._event_cursor = -1
            self._partial_reply = ""

    def close(self):
        if self._grant is None:
            return
        try:
            self._post("revoke", {}, timeout=2)
        except (OSError, RuntimeError, ValueError):
            pass
        finally:
            self._grant = None
            self._handoff_version = None
            self._options = None
            self._session_id = None
            self._active_run = None
            self._refresh_run = None
            self._session_current = False
