"""Narrow native bridge from the reviewed bundle to one bound transport."""

import json
import logging
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from time import monotonic
from typing import NamedTuple
from uuid import uuid4

from . import desktop, run_input
from .context import SUPPORTED_HOSTS, UnconfirmedHandoff, canonical_id

_FIELDS = {
    "read": (),
    "postRunInput": (),
    "workbenchInput": (),
    "progress": ("sessionId", "runKey"),
    "dictation": ("action", "sessionId", "recordingId"),
    "chooseWorkspace": ("sessionId",),
    "selectModel": ("sessionId", "modelId", "expectedModelId"),
    "clearWorkspace": ("sessionId", "workspaceId"),
    "openSession": ("sessionId",),
    "createSession": ("agentId",),
    "send": ("sessionId", "text"),
    "cancel": ("sessionId", "runKey"),
}
_LOG = logging.getLogger(__name__)
_MAX_OUTSTANDING = 4
_BASE64_CHARS = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
_COLLECT_TIMEOUT = 65.0
_SUPERSEDED_READ_AGE = 3.0
_DICTATION_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_DICTATION_STATES = "(?:starting|listening|finishing|ended|cancelled|error)"

_BOOTSTRAP = r"""
(async () => {
  const entry = ENTRY;
  if (window.location.href !== entry) return;
  if (!window.auroraviewAssetBaseUrl && document.readyState === 'loading') return;
  const api = window.auroraview;
  if (!api) return;
  const nonce = NONCE;
  const root = document.getElementById('root');
  if (!root) return;
  const mountKey = Symbol.for('dcc-mcp.dcc-buddy.mounting');
  if (window[mountKey]) return;
  window[mountKey] = true;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const invoke = async intent => {
    if (window.location.href !== entry) throw new Error('Assistant document changed');
    let ticket = await api.call('assistant.submit', {intent, nonce});
    // A sparse offline poll can be older than the host's identity cache.
    // The first rejected read starts a fresh nonblocking registration check.
    // Recheck only an unadmitted read. Never replay a write or a lost reply.
    if (!ticket && intent.type === 'read') {
      await sleep(180);
      if (window.location.href !== entry) throw new Error('Assistant document changed');
      ticket = await api.call('assistant.submit', {intent, nonce});
    }
    if (!ticket) throw new Error('Assistant session is unavailable');
    const clock = () => typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? performance.now() : Date.now();
    const deadline = clock() + 65000;
    const backoff = [8, 16, 32, 64, 96, 250];
    for (let attempt = 0; clock() < deadline; attempt++) {
      if (window.location.href !== entry) throw new Error('Assistant document changed');
      const reply = await api.call('assistant.collect', {ticket, nonce});
      if (reply.status === 'ok') return reply.value;
      if (intent.type === 'postRunInput' && reply.status === 'rejected')
        throw Object.assign(new Error('Run input rejected'), {status: reply.code});
      if (reply.status === 'unconfirmed')
        throw new Error('Handoff posted but not confirmed; check the receipt');
      if (reply.status !== 'pending') throw new Error('Assistant request failed');
      const delay = Math.min(backoff[Math.min(attempt, backoff.length - 1)],
                             Math.max(0, deadline - clock()));
      await sleep(delay);
    }
    throw new Error('Assistant request timed out');
  };
  const progress = async (sessionId, runKey, attempt) => {
    if (typeof sessionId !== 'string' || typeof runKey !== 'string') return null;
    const intent = attempt === undefined
      ? {type: 'progress', sessionId, runKey}
      : {type: 'progress', sessionId, runKey, attempt};
    try {
      const value = await invoke(intent);
      if (!value || window.location.href !== entry) return null;
      if (value.instanceId !== INSTANCE || value.sessionId !== sessionId
          || value.runKey !== runKey
          || (attempt !== undefined && value.attempt !== attempt)) return null;
      return value;
    } catch (error) {
      return null;
    }
  };
  const chooseWorkspace = sessionId => invoke({type: 'chooseWorkspace', sessionId});
  const clearWorkspace = (sessionId, workspaceId) =>
    invoke({type: 'clearWorkspace', sessionId, workspaceId});
  const linkActions = WORKBENCH_LINK_ACTIONS;
  let linkScope = null;
  let linkPending = false;
  const panelFrame = port => {
    if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
    const expected = new URL('http://127.0.0.1:' + port).origin;
    const frames = Array.from(root.querySelectorAll('iframe')).filter(frame => {
      if (!frame.isConnected || !frame.contentWindow || frame.hasAttribute('srcdoc')) return false;
      try {
        const src = new URL(frame.src);
        return src.protocol === 'http:' && !src.username && !src.password
          && src.origin === expected;
      } catch (_) { return false; }
    });
    return frames.length === 1 ? frames[0] : null;
  };
  const currentFrame = scope => scope && scope === linkScope && scope.frame
    && scope.frame === panelFrame(scope.port) && scope.frame.contentWindow === scope.source
    && scope.frame.src === scope.src;
  const workbenchInput = async request => {
    if (window.top !== window || !request || typeof request !== 'object' || Array.isArray(request))
      throw new Error('Workbench input is unavailable');
    const wire = {...request};
    const keys = ['version', 'port', 'webSha256', 'frameId', 'action'];
    const link = linkActions.includes(wire.action);
    if (['start', 'read', 'finish', 'cancel'].includes(wire.action)) keys.push('recordingId');
    else if (link && wire.action === 'revealFile') keys.push('path');
    else if (link && wire.action === 'selectObject') keys.push('scene', 'object');
    else if (wire.action !== 'pickFolder' && wire.action !== 'capabilities')
      throw new Error('Invalid workbench action');
    if (wire.action === 'start') keys.push('language');
    if (Object.keys(wire).length !== keys.length ||
        !keys.every(key => Object.prototype.hasOwnProperty.call(wire, key)
          && typeof wire[key] === (key === 'port' || key === 'version' ? 'number' : 'string')))
      throw new Error('Invalid workbench fields');
    // The reviewed child owns the trusted click/keyboard event. The parent verifies
    // its MessagePort. Sample browser activation here before the first await.
    if (wire.action === 'pickFolder' || wire.action === 'start' || link) {
      const frame = document.activeElement;
      if (document.visibilityState !== 'visible' || !document.hasFocus()
          || navigator.userActivation?.isActive !== true || frame?.tagName !== 'IFRAME'
          || new URL(frame.src).origin !== new URL('http://127.0.0.1:' + wire.port).origin)
        throw new Error('Workbench input requires a focused user action');
      if (link && (!currentFrame(linkScope) || linkScope.frame !== frame
          || wire.frameId !== linkScope.frameId || wire.port !== linkScope.port
          || wire.webSha256 !== linkScope.webSha256 || !linkScope.actions.includes(wire.action)))
        throw new Error('Workbench link is unavailable');
    }
    const negotiate = wire.action === 'capabilities' && linkActions.length > 0;
    if (negotiate) {
      const frame = panelFrame(wire.port);
      linkScope = {...wire, frame, source:frame?.contentWindow, src:frame?.src, actions:[]};
    }
    const scope = linkScope;
    if (linkPending && !negotiate) throw new Error('Workbench link in progress');
    if (link) linkPending = true;
    try {
      const value = await invoke({type: 'workbenchInput', request: wire});
      if (window.location.href !== entry) throw new Error('Assistant document changed');
      if (negotiate && value.links) {
        if (!currentFrame(scope)) throw new Error('Workbench frame changed');
        scope.actions = value.links.slice();
      }
      if (link) {
        if (!currentFrame(scope) || value?.action !== wire.action || Object.keys(value).length !== 2
            || (wire.action === 'revealFile' ? value.revealed !== true
                                            : value.selected !== wire.object))
          throw new Error('Unconfirmed workbench link');
      }
      return value;
    } finally {
      if (link) linkPending = false;
    }
  };
  const dictation = async intent => {
    if (!intent || typeof intent !== 'object' || Array.isArray(intent)
        || intent.type !== 'dictation') return null;
    const action = intent.action;
    if (action !== 'start' && action !== 'read' && action !== 'finish'
        && action !== 'cancel') return null;
    if (typeof intent.sessionId !== 'string' || !intent.sessionId) return null;
    if (typeof intent.recordingId !== 'string'
        || !/DICTATION_UUID_RE/.test(intent.recordingId)) return null;
    const sent = {type: 'dictation', action, sessionId: intent.sessionId,
                  recordingId: intent.recordingId};
    if (action === 'start') {
      if (intent.language !== 'zh-CN' && intent.language !== 'en-US') return null;
      sent.language = intent.language;
    } else if ('language' in intent) {
      return null;
    }
    try {
      const value = await invoke(sent);
      if (!value || window.location.href !== entry
          || value.instanceId !== INSTANCE
          || value.sessionId !== sent.sessionId
          || value.recordingId !== sent.recordingId
          || !/DICTATION_STATE_RE/.test(value.state)
          || typeof value.text !== 'string' || typeof value.partial !== 'string'
          || value.text.length > 8192 || value.partial.length > 8192) return null;
      const result = {recordingId: sent.recordingId, state: value.state,
                      text: value.text, partial: value.partial};
      if ('error' in value) {
        if (typeof value.error !== 'string' || !value.error
            || value.error.length > 64 || /[\\/\r\n]/.test(value.error)
            || (value.state !== 'error' && value.state !== 'cancelled')) return null;
        result.error = value.error;
      }
      return result;
    } catch (error) {
      return null;
    }
  };
  try {
    const bundle = import(new URL('./host.js', ASSET_BASE).href);
    const packaged = window.auroraviewAssetBaseUrl;
    const load = packaged ? Promise.race([bundle, sleep(15000).then(() => {
      throw new Error('Assistant asset load timed out');
    })]) : bundle;
    const {mountHostAssistant} = await load;
    if (packaged) root.textContent = '助手 · 正在连接 Desktop';
    const handshake = api.call('assistant.ready', {nonce});
    const connected = await (packaged ? Promise.race([handshake, sleep(10000).then(() => false)])
      : handshake);
    if (window.location.href !== entry || !connected) {
      throw new Error('The native Assistant is not ready');
    }
    const unmount = mountHostAssistant(root, INSTANCE, {
      read: () => invoke({type: 'read'}),
      readProgress: progress,
      progressAttempts: true,
      chooseWorkspace,
      clearWorkspace,
      selectModel: (sessionId, modelId, expectedModelId) =>
        invoke({type: 'selectModel', sessionId, modelId, expectedModelId}),
      dictation,
      WORKBENCH_INPUT_METHOD
      postRunInput: request => invoke({type: 'postRunInput', request}),
      dispatch: intent => {
        // Snapshot the discriminator once. A getter or toJSON must not turn a
        // generic dispatch (including the retryable read) into a privileged input.
        const wire = {...intent};
        if (typeof wire.type !== 'string' || 'toJSON' in wire
            || wire.type === 'postRunInput' || wire.type === 'workbenchInput')
          throw new Error('Use the dedicated input operation');
        return invoke(wire);
      },
    }, {surface: HOST_SURFACE, linked: LINKED_PANEL});
    window.addEventListener('pagehide', unmount, {once: true});
  } catch (error) {
    delete window[mountKey];
    if (window.auroraviewAssetBaseUrl) root.textContent = '助手界面加载失败，请重新打开面板。';
    console.warn('DCC Assistant could not mount the native connection', error.name);
  }
})().catch(() => {});
"""


def _send_fits(intent):
    """Count inline images without serializing another 16 MiB on the UI thread."""
    context = intent["context"]
    files = context.get("attachments", [])
    if not isinstance(files, list) or len(files) > desktop.MAX_ATTACHMENTS:
        return False
    remaining = desktop.MAX_COMPOSER_REQUEST
    metadata = []
    for file in files:
        if not isinstance(file, dict):
            return False
        if file.get("encoding") == "base64":
            data = file.get("data")
            if not isinstance(data, str) or not 0 < len(data) <= remaining:
                return False
            # Each Base64 character costs exactly one unescaped JSON byte.
            # The worker validates padding, decoded sizes and current quotas.
            if data.encode("ascii").translate(None, _BASE64_CHARS):
                return False
            remaining -= len(data)
            file = {**file, "data": ""}
        metadata.append(file)
    if files:
        intent = {**intent, "context": {**context, "attachments": metadata}}
    return len(desktop.encode_composer_request(intent)) <= remaining


class _Lease(NamedTuple):
    created: float
    read_only: bool
    input_action: str


class _WorkbenchReceipt(NamedTuple):
    document: object
    generation: object
    value: dict


class WebBridge:
    """Keep bounded transport work off the host UI thread and release it on close."""

    def __init__(self, view, url, instance_id, transport, read_context, host_surface, linked=False):
        self._view = view
        self._url = url
        self._instance_id = canonical_id(instance_id)
        if (
            not self._instance_id
            or host_surface not in SUPPORTED_HOSTS
            or not callable(read_context)
        ):
            raise ValueError("Expected a registered host and a current context reader")
        self._transport = transport
        self._input_protocol = (
            desktop.workbench_input_protocol()
            if callable(getattr(transport, "workbench_input_generation", None))
            and callable(getattr(transport, "stop_workbench_input", None))
            else None
        )
        self._read_context = read_context
        self._host_surface = host_surface
        self._linked_panel = linked is True
        self._requests = {}
        self._leases = {}
        self._input_document = None
        self._input_frame = None
        self._lock = threading.Lock()
        self._closed = False
        self._ready = False
        self._nonce = secrets.token_hex(32)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dcc-buddy")

    def install(self):
        self._view.bind_call("assistant.ready", self.ready)
        self._view.bind_call("assistant.submit", self.submit)
        self._view.bind_call("assistant.collect", self.collect)
        view = self._view
        view.loadStarted.connect(lambda: self._reset() if view is self._view else None)
        self.bootstrap()

    @property
    def document_ready(self):
        """The current document answered its challenge and owns polling."""
        return self._ready and not self._closed

    def bootstrap(self):
        if not self._closed and not self._ready and self._can_challenge():
            self._view.eval_js(self.bootstrap_script())

    def bootstrap_script(self, packaged_document=False):
        """Compose the startup script for the native host's fenced document."""
        links = (
            self._input_protocol.supported_links(self._host_surface) if self._input_protocol else ()
        )
        return (
            _BOOTSTRAP.replace(
                "ENTRY", "window.location.href" if packaged_document else json.dumps(self._url)
            )
            .replace(
                "ASSET_BASE",
                "window.auroraviewAssetBaseUrl" if packaged_document else "document.baseURI",
            )
            .replace("INSTANCE", json.dumps(self._instance_id))
            .replace("NONCE", json.dumps(self._nonce))
            .replace("HOST_SURFACE", json.dumps(self._host_surface))
            .replace("LINKED_PANEL", json.dumps(self._linked_panel))
            .replace("WORKBENCH_LINK_ACTIONS", json.dumps(links))
            .replace("WORKBENCH_INPUT_METHOD", "workbenchInput," if self._input_protocol else "")
            .replace("DICTATION_UUID_RE", "^" + _DICTATION_UUID + "$")
            .replace("DICTATION_STATE_RE", "^" + _DICTATION_STATES + "$")
        )

    def _reset(self):
        with self._lock:
            self._discard_document()

    def _discard_document(self):
        self._ready = False
        self._nonce = secrets.token_hex(32)
        self._discard_requests()

    def _discard_requests(self):
        for request in self._requests.values():
            request.cancel()
        self._requests.clear()
        self._leases.clear()
        self._retire_workbench()

    def _retire_workbench(self):
        if self._input_document is not None:
            self._input_document = None
            self._input_frame = None
            if not self._closed:
                self._worker.submit(self._transport.stop_workbench_input)

    def _call_registered(self, ticket, intent):
        # A dequeued future may already be running when cancel() is called.
        # Check only host-published state here. Never query the DCC from this worker.
        with self._lock:
            if ticket not in self._requests:
                raise RuntimeError("Assistant request expired")
        return self._transport.call(intent)

    def _call_workbench(self, ticket, intent, document, generation):
        # A link must not start after its caller's collection window has ended.
        with self._lock:
            lease = self._leases.get(ticket)
            if (
                lease is None
                or self._input_document is not document
                or self._transport.workbench_input_generation() is not generation
                or (
                    lease.input_action in self._input_protocol.LINK_ACTIONS
                    and monotonic() - lease.created >= _COLLECT_TIMEOUT
                )
            ):
                raise RuntimeError("Workbench input expired")
        result = self._transport.call(intent)
        receipt = self._input_protocol.receipt(intent["request"], result)
        if intent["request"]["action"] == "capabilities" and self._input_protocol.supported_links(
            self._host_surface
        ):
            with self._lock:
                if self._input_document is document:
                    document = object()
                    self._input_document = document
                    self._input_frame = intent["request"]["frameId"]
        return _WorkbenchReceipt(
            document,
            self._transport.workbench_input_generation(receipt=True),
            receipt,
        )

    def replace_document(self, view, url):
        """Rotate document authority while retaining the host-owned transport and worker.

        Only the native owner can call this method. Complete outstanding writes before
        moving. Reads may be refreshed by the replacement document after its handshake.
        """
        if view is None or not isinstance(url, str) or not url:
            raise ValueError("A replacement view and its exact entry URL are required")
        with self._lock:
            if self._closed or not self._check_registration():
                raise RuntimeError("The current host registration is unavailable")
            if any(not lease.read_only for lease in self._leases.values()):
                raise RuntimeError("Finish pending Assistant actions before changing views")
            self._discard_document()
            self._view = view
            self._url = url

    def _check_registration(self):
        """Observe identity under the bridge lock on the host thread only."""
        context = self._read_context()
        host = getattr(context, "dcc", None)
        instance = getattr(context, "instance_id", None)
        if host == self._host_surface and instance == self._instance_id:
            return True
        if self._host_surface == "maya" and host in (None, "maya") and instance in (None, ""):
            # Maya can briefly return no identity while refreshing its cache.
            # Keep admitted requests, but do not admit new work or disclose results.
            self._retire_workbench()
            return None
        # A confirmed switch invalidates every ticket, even if the same UUID returns.
        self._discard_requests()
        return False

    def ready(self, nonce):
        with self._lock:
            if (
                self._closed
                or not self._can_challenge()
                or not self._matches_nonce(nonce)
                or not self._check_registration()
            ):
                return False
            self._ready = True
        _LOG.debug("Verified the Assistant document for the current host registration.")
        return True

    def _can_challenge(self):
        # Some Qt builds omit the URL of custom-protocol pages. The native
        # script issues the nonce only inside the exact reviewed document.
        return not self._view.is_loading and self._view.current_url in ("", self._url)

    def _matches_nonce(self, nonce):
        return (
            isinstance(nonce, str)
            and nonce.isascii()
            and len(nonce) == len(self._nonce)
            and secrets.compare_digest(nonce, self._nonce)
        )

    def _authorized_view(self, nonce):
        return (
            not self._closed
            and self._ready
            and self._can_challenge()
            and self._matches_nonce(nonce)
        )

    def _recover_capacity(self, operation):
        """A paused WebView can lose collect callbacks while workers finish.

        Only release a completed ticket. A newer full read can supersede
        an abandoned read, never a mutation. Mutations retain their full
        collection window and are never sent a second time.
        """
        if len(self._requests) < _MAX_OUTSTANDING:
            return
        now = monotonic()
        for ticket, lease in list(self._leases.items()):
            age = now - lease.created
            expired = age >= _COLLECT_TIMEOUT
            superseded = lease.read_only and operation == "read" and age >= _SUPERSEDED_READ_AGE
            if (expired or superseded) and self._requests[ticket].done():
                del self._requests[ticket]
                del self._leases[ticket]

    def _input_generation(self, payload):
        # A queued gesture must not wait out an active recording or another link.
        action = payload["action"]
        links = self._input_protocol.LINK_ACTIONS
        if action != "capabilities":
            for ticket, lease in self._leases.items():
                if lease.input_action and (action in links or lease.input_action in links):
                    if not self._requests[ticket].done():
                        return None
        if action in links:
            if action not in self._input_protocol.supported_links(self._host_surface):
                return None
            return self._transport.workbench_input_generation(link=payload)
        return self._transport.workbench_input_generation()

    def submit(self, intent, nonce):
        if type(intent) is not dict:
            return None
        operation = intent.get("type")
        if type(operation) is not str or operation not in _FIELDS:
            return None
        fields = _FIELDS[operation]
        accepted = {"type", *fields}
        if operation == "workbenchInput":
            if self._input_protocol is None:
                return None
            accepted.add("request")
            try:
                payload = self._input_protocol.checked_payload(intent.get("request"))
            except ValueError:
                return None
            intent = {**intent, "request": payload}
        if operation == "postRunInput":
            accepted.add("request")
            try:
                payload = run_input.checked_payload(intent.get("request"))
            except ValueError:
                return None
            # Detach nested fields before queuing work on the transport thread.
            intent = {**intent, "request": {**intent["request"], **payload}}
        if operation == "send" and "context" in intent:
            if type(intent["context"]) is not dict:
                return None
            accepted.add("context")
        if operation == "send" and "mode" in intent:
            if type(intent["mode"]) is not str or intent["mode"] not in ("simple", "coding"):
                return None
            accepted.add("mode")
        if operation == "progress" and "attempt" in intent:
            if type(intent["attempt"]) is not int or intent["attempt"] < 0:
                return None
            accepted.add("attempt")
        if operation == "dictation":
            action = intent.get("action")
            if type(action) is not str or action not in ("start", "read", "finish", "cancel"):
                return None
            if action == "start":
                accepted.add("language")
                language = intent.get("language")
                if type(language) is not str or language not in ("zh-CN", "en-US"):
                    return None
            recording = intent.get("recordingId")
            if (
                type(recording) is not str
                or len(recording) != 36
                or re.fullmatch(_DICTATION_UUID, recording) is None
            ):
                return None
        if intent.keys() != accepted:
            return None
        if any(not isinstance(intent[key], str) or not intent[key] for key in fields):
            return None
        if any(
            len(intent[key]) > (32768 if operation == "send" and key == "text" else 256)
            for key in fields
        ):
            return None
        if operation == "send" and "context" in intent:
            try:
                if not _send_fits(intent):
                    return None
                # Keep the queued selection independent of the caller. Immutable
                # strings (including large images) are shared by deepcopy.
                intent = deepcopy(intent)
            except (TypeError, ValueError, OverflowError, RecursionError):
                return None
        with self._lock:
            if not self._authorized_view(nonce):
                return None
            if not self._check_registration():
                return None
            self._recover_capacity(operation)
            if len(self._requests) >= _MAX_OUTSTANDING:
                return None
            ticket = uuid4().hex
            input_action = ""
            if operation == "workbenchInput":
                input_action = intent["request"]["action"]
                generation = self._input_generation(intent["request"])
                if generation is None:
                    return None
                # Retire queued links as soon as a replacement frame handshakes.
                frame_id = intent["request"]["frameId"]
                pending_same_frame_start = (
                    input_action == "capabilities"
                    and frame_id == self._input_frame
                    and any(lease.input_action == "start" for lease in self._leases.values())
                )
                if self._input_document is None or (
                    input_action == "capabilities"
                    and self._input_protocol.supported_links(self._host_surface)
                    and not pending_same_frame_start
                ):
                    self._input_document = object()
                    if input_action in ("capabilities", "start"):
                        self._input_frame = frame_id
                elif input_action == "start":
                    self._input_frame = frame_id
                request = self._worker.submit(
                    self._call_workbench, ticket, intent, self._input_document, generation
                )
            else:
                request = self._worker.submit(self._call_registered, ticket, dict(intent))
            self._requests[ticket] = request
            self._leases[ticket] = _Lease(
                monotonic(), operation in ("read", "progress"), input_action
            )
            return ticket

    def collect(self, ticket, nonce):
        if not isinstance(ticket, str):
            return {"status": "failed"}
        with self._lock:
            if not self._authorized_view(nonce):
                return {"status": "failed"}
            request = self._requests.get(ticket)
            if request is None:
                return {"status": "failed"}
            registration = self._check_registration()
            if not request.done():
                return {"status": "pending"}
            if registration is False:
                return {"status": "failed"}
            if (
                registration is None
                and monotonic() - self._leases[ticket].created < _COLLECT_TIMEOUT
            ):
                return {"status": "pending"}
            del self._requests[ticket]
            del self._leases[ticket]
            if registration is None:
                return {"status": "failed"}
            try:
                value = request.result()
                if isinstance(value, _WorkbenchReceipt):
                    current = self._transport.workbench_input_generation(receipt=True)
                    if (
                        value.document is not self._input_document
                        or current is None
                        or value.generation is not current
                    ):
                        return {"status": "failed"}
                    value = value.value
                return {"status": "ok", "value": value}
            except run_input.Rejected as error:
                return {"status": "rejected", "code": error.status}
            except UnconfirmedHandoff:
                # A posted handoff without a typed receipt is a distinct,
                # sanitized outcome: do not retry automatically and do not
                # leak the broker payload. The UI tells the user to check the
                # receipt before deciding whether to resend.
                return {"status": "unconfirmed"}
            except Exception:
                pass
        return {"status": "failed"}

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            cancel_startup = getattr(self._transport, "cancel_startup", None)
            if callable(cancel_startup):
                cancel_startup()
            self._discard_requests()
            self._worker.submit(self._transport.close)
        self._worker.shutdown(wait=False)
