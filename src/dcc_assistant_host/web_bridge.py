"""Narrow native bridge from the reviewed bundle to one bound transport."""

import json
import logging
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from uuid import uuid4

from .context import SUPPORTED_HOSTS, UnconfirmedHandoff, canonical_id

_FIELDS = {
    "read": (),
    "progress": ("sessionId", "runKey"),
    "openSession": ("sessionId",),
    "createSession": ("agentId",),
    "send": ("sessionId", "text"),
    "cancel": ("sessionId", "runKey"),
}
_LOG = logging.getLogger(__name__)
_MAX_OUTSTANDING = 4
_COLLECT_TIMEOUT = 65.0
_SUPERSEDED_READ_AGE = 3.0

_BOOTSTRAP = """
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
    const ticket = await api.call('assistant.submit', {intent, nonce});
    if (!ticket) throw new Error('Assistant session is unavailable');
    const clock = () => typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? performance.now() : Date.now();
    const deadline = clock() + 65000;
    const backoff = [8, 16, 32, 64, 96, 250];
    for (let attempt = 0; clock() < deadline; attempt++) {
      if (window.location.href !== entry) throw new Error('Assistant document changed');
      const reply = await api.call('assistant.collect', {ticket, nonce});
      if (reply.status === 'ok') return reply.value;
      if (reply.status === 'unconfirmed')
        throw new Error('Handoff posted but not confirmed; check the receipt');
      if (reply.status !== 'pending') throw new Error('Assistant request failed');
      const delay = Math.min(backoff[Math.min(attempt, backoff.length - 1)],
                             Math.max(0, deadline - clock()));
      await sleep(delay);
    }
    throw new Error('Assistant request timed out');
  };
  const progress = async (sessionId, runKey) => {
    if (typeof sessionId !== 'string' || typeof runKey !== 'string') return null;
    try {
      const value = await invoke({type: 'progress', sessionId, runKey});
      if (!value || window.location.href !== entry) return null;
      if (value.instanceId !== INSTANCE || value.sessionId !== sessionId
          || value.runKey !== runKey) return null;
      return value;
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
      dispatch: intent => invoke(intent),
    }, {surface: HOST_SURFACE});
    window.addEventListener('pagehide', unmount, {once: true});
  } catch (error) {
    delete window[mountKey];
    if (window.auroraviewAssetBaseUrl) root.textContent = '助手界面加载失败，请重新打开面板。';
    console.warn('DCC Assistant could not mount the native connection', error.name);
  }
})().catch(() => {});
"""


class WebBridge:
    """Keep bounded transport work off the host UI thread and release it on close."""

    def __init__(self, view, url, instance_id, transport, read_context, host_surface):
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
        self._read_context = read_context
        self._host_surface = host_surface
        self._requests = {}
        self._leases = {}
        self._lock = threading.Lock()
        self._closed = False
        self._ready = False
        self._nonce = secrets.token_hex(32)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dcc-buddy")

    def install(self):
        self._view.bind_call("assistant.ready", self.ready)
        self._view.bind_call("assistant.submit", self.submit)
        self._view.bind_call("assistant.collect", self.collect)
        self._view.loadStarted.connect(self._reset)
        self.bootstrap()

    def bootstrap(self):
        if not self._closed and not self._ready and self._can_challenge():
            self._view.eval_js(self.bootstrap_script())

    def bootstrap_script(self, packaged_document=False):
        """Compose the startup script for the native host's fenced document."""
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
        )

    def _reset(self):
        with self._lock:
            self._ready = False
            self._nonce = secrets.token_hex(32)
            for request in self._requests.values():
                request.cancel()
            self._requests.clear()
            self._leases.clear()

    def _same_registration(self):
        context = self._read_context()
        return context.dcc == self._host_surface and context.instance_id == self._instance_id

    def ready(self, nonce):
        with self._lock:
            if (
                self._closed
                or not self._can_challenge()
                or not self._matches_nonce(nonce)
                or not self._same_registration()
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
        for ticket, (created, read_only) in list(self._leases.items()):
            age = now - created
            expired = age >= _COLLECT_TIMEOUT
            superseded = read_only and operation == "read" and age >= _SUPERSEDED_READ_AGE
            if (expired or superseded) and self._requests[ticket].done():
                del self._requests[ticket]
                del self._leases[ticket]

    def submit(self, intent, nonce):
        if not isinstance(intent, dict):
            return None
        operation = intent.get("type")
        if not isinstance(operation, str) or operation not in _FIELDS:
            return None
        fields = _FIELDS[operation]
        accepted = {"type", *fields}
        if operation == "send" and "context" in intent:
            context = intent["context"]
            if not isinstance(context, dict) or len(json.dumps(context)) > 1600 * 1024:
                return None
            accepted.add("context")
        if intent.keys() != accepted:
            return None
        if any(not isinstance(intent[key], str) or not intent[key] for key in fields):
            return None
        if any(
            len(intent[key]) > (32768 if operation == "send" and key == "text" else 256)
            for key in fields
        ):
            return None
        with self._lock:
            if not self._authorized_view(nonce):
                return None
            if not self._same_registration():
                return None
            self._recover_capacity(operation)
            if len(self._requests) >= _MAX_OUTSTANDING:
                return None
            ticket = uuid4().hex
            self._requests[ticket] = self._worker.submit(self._transport.call, dict(intent))
            self._leases[ticket] = (monotonic(), operation in ("read", "progress"))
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
            if not request.done():
                return {"status": "pending"}
            del self._requests[ticket]
            del self._leases[ticket]
        if self._same_registration():
            try:
                return {"status": "ok", "value": request.result()}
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
            for request in self._requests.values():
                request.cancel()
            self._requests.clear()
            self._leases.clear()
            self._worker.submit(self._transport.close)
        self._worker.shutdown(wait=False)
