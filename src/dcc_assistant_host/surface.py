"""Mount the reviewed frontend and attach its native session when the host is registered."""

import logging
from contextvars import ContextVar
from time import monotonic

from . import bundle
from .desktop import DesktopSession
from .web_bridge import WebBridge

# Maya and the other Qt hosts own the child factory. Scope startup supervision
# to the constructor, including navigation events delivered inside view.show().
_linked_mount = ContextVar("dcc_buddy_linked_mount", default=None)
_PREPARE_SECONDS = 30
_OPEN_SECONDS = 10
_CONNECT_SECONDS = 15


def assistant_entry_url():
    """Match the fixed origin returned by Core's get_auroraview_entry_url on all hosts."""
    return "https://auroraview.localhost/index.html"


def create_child_view(create_frontend, parent, entry, **options):
    """Pass the verified entry to the host adapter before the widget is shown.

    The adapters create Core's QtWebView directly. No create_webview window API
    or generic command bindings are installed on this child.
    """
    return create_frontend(
        parent=parent,
        frontend=entry,
        embed_mode="child",
        debug=False,
        context_menu=False,
        allow_file_protocol=False,
        allow_new_window=False,
        capture_file_drop=False,
        **options,
    )


class LinkedSurface:
    """Own the wait and the eventual child for one explicitly shown native panel."""

    def __init__(self, parent, timer_type, read_context, mount, status, notify=None):
        self._parent = parent
        self._read_context = read_context
        self._mount = mount
        self._status = status
        self._notify = notify
        self._first_ready = None
        self._child = None
        self._page = self._pending = None
        self._deadline = None
        self._connecting = False
        self._closed = self._shown = self._polling = False
        self._timer = timer_type(parent)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._poll)
        parent.destroyed.connect(self._destroyed)

    def on_first_ready(self, callback):
        """Register a single host layout check before showing this panel.

        Run on the existing UI timer after the startup row is removed. A
        document reload or reconnect must not resize an artist's layout.
        """
        if not callable(callback):
            raise TypeError("Expected a callable layout observer")
        if self._closed or self._shown or self._first_ready is not None:
            raise RuntimeError("Register one layout observer before showing the panel")
        self._first_ready = callback

    def host_shown(self):
        if not self._closed and not self._shown:
            self._shown = True
            self.retry()

    @property
    def loading(self):
        return self._deadline is not None

    def retry(self):
        if self._closed or not self._shown or self._child is not None or self.loading:
            return
        self._connecting = False
        self._deadline = monotonic() + _PREPARE_SECONDS
        self._status("preparing")
        # Never construct a native child inside its parent's showEvent.
        self._timer.start(0)

    def _poll(self):
        # Native construction and show() can pump events, including close and other ticks.
        if not self.loading or self._polling:
            return
        self._polling = True
        try:
            self._advance()
        except Exception as exc:
            self._stop("failed", exc)
        finally:
            self._polling = False

    def _advance(self):
        if self._child is not None:
            self._check_child()
            return
        if monotonic() >= self._deadline:
            self._stop("timeout")
            return
        if self._pending is None and not self._parent.isVisible():
            self._timer.start(250)
            return
        if self._page is None:
            from .desktop_ui import LinkedPage

            source = self._read_context()
            if not self.loading:
                return
            self._page = LinkedPage(source)
        if self._pending is None:
            self._pending = self._page.submit()
            if self._notify is not None and not self._pending.done():
                self._pending.add_done_callback(self._notify(self._timer))
        if not self._pending.done():
            self._progress()
            self._timer.start(100)
            return
        try:
            entry = self._pending.result()
        except bundle.NotReady:
            self._stop("verify")
            return
        self._pending = None
        if entry is None:
            self._progress("manual" if self._page.start_manually else "waiting")
            self._timer.start(150)
            return
        self._timer.stop()
        page = self._page
        self._deadline = monotonic() + _OPEN_SECONDS
        self._status("opening")
        token = _linked_mount.set(self._document_changed)
        try:
            child = self._mount(entry)
        finally:
            _linked_mount.reset(token)
        if self._page is not page:
            child.close()
            return
        self._child = child
        child.host_shown()
        if self.loading:
            self._timer.start(32)

    def _progress(self, fallback="preparing"):
        stage = getattr(self._page, "stage", None)
        self._status(stage if isinstance(stage, str) else fallback)

    def _document_changed(self, child):
        # After success there is no idle polling. A real navigation, lost
        # view or renderer exit re-arms supervision for this generation only.
        if child is self._child and not self._closed and not self.loading:
            self._connecting = False
            self._deadline = monotonic() + _OPEN_SECONDS
            self._timer.start(0)

    def _check_child(self):
        state = self._child.startup_state
        if state == "ready":
            self._timer.stop()
            self._deadline = None
            self._status(None)
            callback, self._first_ready = self._first_ready, None
            if not self._closed and callback is not None:
                try:
                    callback()
                except Exception:
                    # A host may already have disposed its layout. A layout
                    # failure must never take down a connected document.
                    logging.getLogger(__name__).warning("Initial panel layout check failed")
            return
        if state == "failed":
            self._stop("view_failed")
            return
        now = monotonic()
        if now >= self._deadline:
            self._stop("connect_timeout" if self._connecting else "view_timeout")
            return
        if state == "connecting":
            if not self._connecting:
                self._connecting = True
                self._deadline = now + _CONNECT_SECONDS
            self._status("connecting")
        else:
            stage = getattr(self._page, "stage", None)
            self._status(stage if stage in ("starting", "manual") else "opening")
        self._timer.start(50)

    def _cancel_work(self):
        if self._page is not None:
            self._page.cancel()
        if self._pending is not None:
            self._pending.cancel()
        self._page = self._pending = self._deadline = None

    def _stop(self, reason, error=None):
        if self.loading:
            self._timer.stop()
            self._cancel_work()
            self._release_child()
            if not self._closed:
                self._status(reason, error)

    def cancel(self):
        self._stop("cancelled")

    def _destroyed(self, *_):
        # Qt owns the timer and child. Never touch their native handles during destruction.
        self._closed = True
        self._first_ready = None
        self._cancel_work()
        self._child = None

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._first_ready = None
        self._timer.stop()
        self._cancel_work()
        self._release_child()

    def _release_child(self):
        child, self._child = self._child, None
        if child is not None:
            try:
                child.close()
            except (RuntimeError, OSError):
                pass  # Do not lose the retry action if the native view is gone.


class AssistantSurface:
    def __init__(self, view, timer_type, read_context):
        self._view = view
        self._read_context = read_context
        self._bridge = None
        self._closed = False
        self._page_loaded = False
        self._navigation_observed = False
        self._host_shown = False
        self._document_changed = _linked_mount.get()
        self._linked = self._document_changed is not None
        self._failed = self._attaching = False
        self._close_pending = False
        self._waiting_for_context = False
        view.destroyed.connect(self._detach)
        view.loadStarted.connect(self._start_navigation)
        view.loadFinished.connect(self._finish_navigation)
        if self._linked:
            terminated = getattr(view, "renderProcessTerminated", None)
            if terminated is not None:
                terminated.connect(self._fail)
        self._timer = timer_type(view)
        self._timer.timeout.connect(self._attach)
        if not self._linked:
            self._timer.start(500)

    @property
    def startup_state(self):
        if self._closed or self._failed or getattr(self._view, "is_alive", True) is False:
            return "failed"
        if self._navigation_observed and not self._page_loaded:
            return "opening"
        if self._bridge is not None and self._bridge.document_ready is True:
            return "ready"
        if self._page_loaded or self._bridge is not None or self._waiting_for_context:
            return "connecting"
        return "opening"

    def _fail(self, *_):
        # The owner's timer performs teardown outside the native event stack.
        if not self._closed:
            self._failed = True
            self._timer.stop()
            if self._linked:
                self._document_changed(self)

    def _start_navigation(self):
        if self._closed or self._failed:
            return
        if not self._linked or self._host_shown:
            self._timer.start(500)
        self._navigation_observed = True
        self._page_loaded = False
        if self._linked:
            self._document_changed(self)

    def _finish_navigation(self, success):
        if self._closed or self._failed:
            return
        self._navigation_observed = True
        try:
            self._page_loaded = success and self._view.current_url in ("", assistant_entry_url())
        except RuntimeError:
            if not self._linked:
                raise
            self._page_loaded = False
        if self._linked and not self._page_loaded:
            self._fail()
        elif self._page_loaded and (not self._linked or self._host_shown):
            self._timer.start(1)

    def host_shown(self):
        """Called by the dock owner only after the native show stack has unwound."""
        self._host_shown = True
        if not self._closed and not self._failed:
            self._timer.start(1)

    def _can_attach(self):
        if self._navigation_observed:
            return self._page_loaded
        # Maya 2022's child WebView can omit both navigation events. Only
        # challenge a visible initial document after show() has returned.
        # JS still checks the exact asset URL before using the one-time nonce.
        return (
            self._host_shown
            and self._view.isVisible()
            and not self._view.is_loading
            and self._view.current_url in ("", assistant_entry_url())
        )

    def _attach(self):
        # Qt can run timers reentrantly while creating the native WebView.
        # Wait for the initial document before binding or evaluating JS.
        if self._closed or self._failed or self._attaching:
            return
        if self._linked and not self._host_shown:
            return
        self._attaching = True
        try:
            if self._linked and getattr(self._view, "is_alive", True) is False:
                self._fail()
                return
            self._attach_document()
        except Exception:
            if not self._linked:
                raise
            self._fail()
        finally:
            self._attaching = False
            if self._close_pending:
                self.close()

    def _attach_document(self):
        # Broker recovery belongs to the verified document. Stop polling Qt
        # view properties after its handshake, including when the tab is hidden.
        if self._bridge is not None and self._bridge.document_ready is True:
            self._timer.stop()
            return
        # The fast tick is one-shot. In particular, never spin on an unregistered
        # editor or a WebView that did not finish its initial navigation.
        self._timer.start(500)
        if not self._can_attach():
            return
        if self._bridge is not None:
            self._bridge.bootstrap()
            return
        source = self._read_context()
        self._waiting_for_context = source.instance_id is None
        if self._closed or self._close_pending or self._waiting_for_context:
            return
        session = DesktopSession(source.instance_id, dcc_type=source.dcc)
        if self._linked:
            # The panel alone owns the initial wake. Older transports expose
            # cancel_startup(), which disables only their launch/wait branch.
            suppress = getattr(session, "suppress_auto_launch", None)
            if callable(suppress):
                suppress()
            else:
                session.cancel_startup()
        self._bridge = WebBridge(
            self._view,
            assistant_entry_url(),
            source.instance_id,
            session,
            read_context=self._read_context,
            host_surface=source.dcc,
            linked=self._linked,
        )
        self._bridge.install()

    def close(self):
        if self._closed:
            return
        if self._linked and self._attaching:
            # eval_js can pump a nested close. Wait until the native call
            # releases the view and any bridge locks before tearing it down.
            self._close_pending = True
            return
        self._timer.stop()
        try:
            self._detach()
        finally:
            try:
                self._view.close()
            finally:
                if self._linked:
                    # AuroraView close() alone allows the failed view to be reused.
                    self._view.deleteLater()

    def _detach(self, *_):
        self._closed = True
        if self._document_changed is not None:
            changed, self._document_changed = self._document_changed, None
            changed(self)
        if self._bridge is not None:
            self._bridge.close()
            self._bridge = None
